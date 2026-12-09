"use client";

import { useEffect, useState } from "react";
import { Check, Copy, KeyRound, Mail, RefreshCw } from "lucide-react";

import { Button } from "@/components/primitives/button";
import { ErrorBanner } from "@/components/primitives/error-banner";
import { explainError } from "@/lib/error-codes";
import { isPlaceholderEmail } from "@/lib/login-email";
import { useReissueDoctorInvite } from "@/lib/use-api";
import type { SetupCode } from "@/types/api";

// Setup codes (#220, plan §3.3): nobody types a password into the app any
// more. Creating an account or resetting its password issues a code; the
// person opens its link, enters the code and chooses a password in Kratos.
// The app keeps no copy, so a shown code is shown exactly once.

/** Whether to offer emailing the code. Never for admin accounts, whose
 *  codes are handed over in person (D25), nor for placeholder addresses,
 *  which receive no mail. The server decides in the end (it also needs
 *  email configured) and says what it did in `delivery`. */
export function canEmailSetupCode(role: string, email: string | null | undefined): boolean {
  const address = email?.trim() ?? "";
  return address !== "" && role !== "admin" && role !== "sys-admin" && !isPlaceholderEmail(address);
}

/** "Email the setup code to …" — rendered only when emailing is allowed. */
export function EmailSetupCodeOption({
  accountRole,
  email,
  checked,
  onChange,
}: {
  accountRole: string;
  email: string | null | undefined;
  checked: boolean;
  onChange: (checked: boolean) => void;
}) {
  if (!canEmailSetupCode(accountRole, email)) return null;
  return (
    <label className="flex items-start gap-2.5 text-sm">
      <input
        type="checkbox"
        className="mt-0.5 size-4 accent-[var(--accent)]"
        checked={checked}
        onChange={(e) => onChange(e.target.checked)}
      />
      <span>
        Email the setup code to <span className="font-medium">{email?.trim()}</span>
        <span className="block text-xs text-[var(--muted-foreground)]">
          Otherwise it&rsquo;s shown here once, for you to hand over in person.
        </span>
      </span>
    </label>
  );
}

const EXPIRY = new Intl.DateTimeFormat(undefined, { dateStyle: "medium", timeStyle: "short" });

/** A setup code just issued: the code and its link to hand over, or a note
 *  that it was emailed. */
export function SetupCodeCard({ setup, who }: { setup: SetupCode; who?: string }) {
  const expires = EXPIRY.format(new Date(setup.expiresAt));

  if (setup.delivery === "emailed") {
    return (
      <div className="flex gap-3 rounded-xl border border-emerald-200 bg-emerald-50 p-4 text-sm text-emerald-800">
        <Mail className="mt-0.5 size-4 shrink-0" aria-hidden />
        <p>
          A setup code went to <span className="font-medium">{setup.emailedTo}</span>.{" "}
          {who ? `${who} opens` : "They open"} the link in it and choose a password before {expires}
          .
        </p>
      </div>
    );
  }

  return <ShownCode code={setup.code ?? ""} path={setup.link ?? ""} expires={expires} who={who} />;
}

function ShownCode({
  code,
  path,
  expires,
  who,
}: {
  code: string;
  path: string;
  expires: string;
  who?: string;
}) {
  // The link is relative to the frontend; resolved after mount so the
  // server render and the first client render agree.
  const [origin, setOrigin] = useState("");
  useEffect(() => setOrigin(window.location.origin), []);
  const link = `${origin}${path}`;

  return (
    <div className="flex flex-col gap-4 rounded-xl border border-[var(--border)] bg-[var(--muted)]/40 p-4">
      <div className="flex items-center gap-2 text-sm font-medium">
        <KeyRound className="size-4 text-[var(--accent)]" aria-hidden />
        Setup code{who ? ` for ${who}` : ""}
      </div>
      <div className="flex items-center justify-between gap-3">
        <output
          className="font-mono text-3xl font-semibold tracking-[0.3em] text-[var(--foreground)]"
          aria-label="Setup code"
        >
          {code}
        </output>
        <CopyButton value={code} label="Copy code" />
      </div>
      <div className="flex flex-col gap-1.5">
        <span className="text-xs text-[var(--muted-foreground)]">Setup page</span>
        <div className="flex items-center gap-2">
          <code className="min-w-0 flex-1 truncate rounded-lg border border-[var(--border)] bg-[var(--card)] px-3 py-2 font-mono text-xs">
            {link}
          </code>
          <CopyButton value={link} label="Copy link" />
        </div>
      </div>
      <p className="text-xs text-[var(--muted-foreground)]">
        Hand both over in person. {who ? `${who} opens` : "They open"} the page, enter the code and
        choose a password. The code works once and expires {expires}.{" "}
        <span className="font-medium text-[var(--foreground)]">It won&rsquo;t be shown again.</span>
      </p>
    </div>
  );
}

function CopyButton({ value, label }: { value: string; label: string }) {
  const [copied, setCopied] = useState(false);
  useEffect(() => {
    if (!copied) return;
    const t = window.setTimeout(() => setCopied(false), 2000);
    return () => window.clearTimeout(t);
  }, [copied]);

  return (
    <Button
      type="button"
      variant="secondary"
      size="sm"
      className="shrink-0"
      onClick={() => {
        void navigator.clipboard?.writeText(value).then(() => setCopied(true));
      }}
    >
      {copied ? <Check className="size-4" aria-hidden /> : <Copy className="size-4" aria-hidden />}
      {copied ? "Copied" : label}
    </Button>
  );
}

/** A new setup code for a doctor who hasn't chosen a password yet: emailed
 *  when their address can take it, otherwise shown. Their current
 *  password, if any, keeps working. Kratos can't revoke a code, so an
 *  earlier one also works until it expires. */
export function DoctorSetupReissue({
  doctorId,
  email,
  onIssued,
}: {
  doctorId: number;
  email: string | null | undefined;
  onIssued?: () => void;
}) {
  const reissue = useReissueDoctorInvite();
  const [setup, setSetup] = useState<SetupCode | null>(null);
  const emailIt = canEmailSetupCode("doctor", email);

  return (
    <div className="flex flex-col gap-3">
      <div>
        <Button
          variant="secondary"
          size="sm"
          onClick={() =>
            reissue.mutate(
              { id: doctorId, emailSetupCode: emailIt },
              {
                onSuccess: (s) => {
                  setSetup(s);
                  onIssued?.();
                },
              },
            )
          }
          disabled={reissue.isPending}
        >
          <RefreshCw className={`size-4 ${reissue.isPending ? "animate-spin" : ""}`} aria-hidden />
          {reissue.isPending
            ? "Issuing…"
            : emailIt
              ? "Email a new setup code"
              : "Issue a new setup code"}
        </Button>
      </div>
      {setup ? <SetupCodeCard setup={setup} /> : null}
      {reissue.error ? <ErrorBanner>{explainError(reissue.error.error)}</ErrorBanner> : null}
    </div>
  );
}
