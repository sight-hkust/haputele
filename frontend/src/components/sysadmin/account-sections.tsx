"use client";

import { useState } from "react";
import Link from "next/link";
import type { UseQueryResult } from "@tanstack/react-query";
import { KeyRound, Link2Off, RefreshCw, ShieldCheck } from "lucide-react";

import { EmailSetupCodeOption, SetupCodeCard } from "@/components/accounts/setup-code";
import { Button } from "@/components/primitives/button";
import { Card } from "@/components/primitives/card";
import { ApiErrorBanner, ErrorBanner } from "@/components/primitives/error-banner";
import { Input, Label } from "@/components/primitives/input";
import { Select } from "@/components/primitives/select";
import { EmailHint } from "@/components/primitives/email-hint";
import { ApiError } from "@/lib/api";
import { emailError } from "@/lib/login-email";
import { explainError } from "@/lib/error-codes";
import { SIGN_IN_STATE_LABEL } from "@/lib/institutions";
import {
  useAccountInstitutionSignIn,
  useDoctorInstitutionSignIn,
  useInstitutions,
  useResetAccountInstitutionSignIn,
  useResetAccountPassword,
  useResetDoctorInstitutionSignIn,
  useResetDoctorPassword,
  useUpdateAccount,
  useUpdateDoctor,
} from "@/lib/use-api";
import type {
  Institution,
  InstitutionRef,
  InstitutionSignIn,
  InstitutionSignInReset,
  InstitutionSignInState,
  SetupCode,
} from "@/types/api";

// The slice of an account these editable sections need. Both the roster
// entry and the /sysadmin/me payload are structurally compatible.
type ProfileTarget = {
  username: string;
  email?: string | null;
  fullName: string | null;
  contact: string | null;
  institution?: InstitutionRef | null;
};

// Editable login email, display name, contact and institution. `onSaved`
// fires after a successful save (used by the self-account view to refresh
// /sysadmin/me); `self` tweaks the copy and leaves the institution out.
export function ProfileSection({
  account,
  onSaved,
  self = false,
}: {
  account: ProfileTarget;
  onSaved?: () => void;
  self?: boolean;
}) {
  const update = useUpdateAccount();
  const institutions = useInstitutions({ enabled: !self });
  const [email, setEmail] = useState(account.email ?? "");
  const [fullName, setFullName] = useState(account.fullName ?? "");
  const [contact, setContact] = useState(account.contact ?? "");
  const [institutionId, setInstitutionId] = useState(account.institution?.id ?? "");
  const [emailErr, setEmailErr] = useState<string | null>(null);
  // Compared trimmed and lowercased, as the server stores it, so retyping
  // the same address in capitals isn't an edit.
  const emailChanged = email.trim().toLowerCase() !== (account.email ?? "");
  const institutionChanged = institutionId !== (account.institution?.id ?? "");
  const dirty =
    emailChanged ||
    institutionChanged ||
    fullName !== (account.fullName ?? "") ||
    contact !== (account.contact ?? "");
  // Shown once there are institutions, or the account has one to clear.
  const showInstitution =
    !self && ((institutions.data?.length ?? 0) > 0 || account.institution != null);

  const save = () => {
    setEmailErr(null);
    if (emailChanged) {
      const err = emailError(email);
      if (err) return setEmailErr(err);
    }
    update.mutate(
      {
        username: account.username,
        body: {
          // Only sent when changed: an account with no email yet (a doctor
          // from before migration 0020) can still save its name.
          ...(emailChanged ? { email: email.trim() } : {}),
          ...(institutionChanged ? { institutionId: institutionId || null } : {}),
          fullName: fullName.trim(),
          contact: contact.trim(),
        },
      },
      { onSuccess: onSaved },
    );
  };

  return (
    <Section title="Profile">
      <Field label="Email" error={emailErr ?? undefined}>
        <Input
          type="email"
          value={email}
          onChange={(e) => setEmail(e.target.value)}
          placeholder="name@clinic.lk"
        />
        {emailChanged ? (
          <EmailHint email={email} />
        ) : (
          <Hint>
            {self
              ? "The email you sign in with."
              : "The email they sign in with. If you change it, tell them."}
          </Hint>
        )}
      </Field>
      <Field label="Username">
        <Input value={account.username} disabled />
        <Hint>Set from the email when the account was created, and can&apos;t be changed.</Hint>
      </Field>
      <Field label="Full name">
        <Input
          value={fullName}
          onChange={(e) => setFullName(e.target.value)}
          placeholder="e.g. Alice Adams"
        />
      </Field>
      <Field label="Phone / contact">
        <Input
          value={contact}
          onChange={(e) => setContact(e.target.value)}
          placeholder="e.g. +94 77 123 4567"
        />
      </Field>
      {showInstitution ? (
        <Field label="Institution">
          <InstitutionSelect
            value={institutionId}
            onChange={setInstitutionId}
            current={account.institution}
            institutions={institutions.data}
          />
          <InstitutionChangeHint
            from={account.institution?.id ?? ""}
            to={institutionId}
            institutions={institutions.data}
          >
            Changing the email doesn&apos;t change this.
          </InstitutionChangeHint>
        </Field>
      ) : null}
      {update.error ? <ErrorBanner>{explainError(update.error.error)}</ErrorBanner> : null}
      <div>
        <Button onClick={save} disabled={!dirty || update.isPending}>
          {update.isPending ? "Saving…" : "Save changes"}
        </Button>
      </div>
    </Section>
  );
}

// "None" and every institution. The account's current one stays an option
// until the list loads, so the select never shows the wrong value.
function InstitutionSelect({
  value,
  onChange,
  current,
  institutions,
}: {
  value: string;
  onChange: (id: string) => void;
  current?: InstitutionRef | null;
  institutions?: Institution[];
}) {
  return (
    <Select aria-label="Institution" value={value} onChange={(e) => onChange(e.target.value)}>
      <option value="">None</option>
      {current && !institutions?.some((i) => i.id === current.id) ? (
        <option value={current.id}>{current.name}</option>
      ) : null}
      {institutions?.map((institution) => (
        <option key={institution.id} value={institution.id}>
          {institution.name}
        </option>
      ))}
    </Select>
  );
}

// What saving another institution does (#262), said before it's saved; the
// usual hint otherwise.
function InstitutionChangeHint({
  from,
  to,
  institutions,
  children,
}: {
  from: string;
  to: string;
  institutions?: Institution[];
  children: React.ReactNode;
}) {
  if (from === to) return <Hint>{children}</Hint>;
  const before = institutions?.find((i) => i.id === from);
  const after = institutions?.find((i) => i.id === to);
  return (
    <Hint>
      Saving unlinks their institution sign-in, if they linked one.
      {after?.ssoRequired && !before?.ssoRequired
        ? ` They'll be signed out and must sign in with ${after.name}.`
        : null}
    </Hint>
  );
}

// A doctor's institution (#261), saved on its own: the doctor form is
// shared with adding a doctor and with onboarding, which take the email's
// domain instead. Shown once there are institutions, or the doctor has one
// to clear; the caller leaves it out for a rejected doctor, whose record
// belongs to none.
export function DoctorInstitutionSection({
  doctorId,
  institution,
  card = false,
  onSaved,
}: {
  doctorId: number;
  institution?: InstitutionRef | null;
  // Framed as the doctor page's other sections are.
  card?: boolean;
  onSaved?: () => void;
}) {
  const update = useUpdateDoctor(doctorId);
  const institutions = useInstitutions();
  const [institutionId, setInstitutionId] = useState(institution?.id ?? "");
  const dirty = institutionId !== (institution?.id ?? "");
  if ((institutions.data?.length ?? 0) === 0 && !institution) return null;

  const section = (
    <Section title="Institution">
      <div className="flex flex-col gap-1.5">
        <InstitutionSelect
          value={institutionId}
          onChange={setInstitutionId}
          current={institution}
          institutions={institutions.data}
        />
        <InstitutionChangeHint
          from={institution?.id ?? ""}
          to={institutionId}
          institutions={institutions.data}
        >
          Set from the email&apos;s domain when the doctor was added. Changing the email
          doesn&apos;t change it.
        </InstitutionChangeHint>
      </div>
      {update.error ? <ErrorBanner>{explainError(update.error.error)}</ErrorBanner> : null}
      <div>
        <Button
          onClick={() =>
            update.mutate({ institutionId: institutionId || null }, { onSuccess: onSaved })
          }
          disabled={!dirty || update.isPending}
        >
          {update.isPending ? "Saving…" : "Save institution"}
        </Button>
      </div>
    </Section>
  );
  return card ? (
    <Card variant="elevated" className="p-8">
      {section}
    </Card>
  ) : (
    section
  );
}

// The signed-in sys-admin changes their own password in Kratos's settings
// flow, like everyone else (plan §3.3); the app never sees it.
export function SelfPasswordSection() {
  return (
    <Section title="Password">
      <Hint>
        You change your password on the Account security page. It asks for your current password
        again if you signed in more than a few minutes ago.
      </Hint>
      <div>
        <Link
          href="/settings"
          className="inline-flex h-9 items-center gap-2 rounded-xl border border-[var(--border)] px-4 text-sm font-medium transition-colors hover:bg-[var(--muted)]/60"
        >
          <ShieldCheck className="size-4" aria-hidden />
          Account security
        </Link>
      </div>
    </Section>
  );
}

// Reset an operating account's password (plan §3.3).
export function PasswordSection({
  username,
  role,
  email,
}: {
  username: string;
  role: string;
  email?: string | null;
}) {
  const reset = useResetAccountPassword();
  return (
    <Section title="Password">
      <ResetPasswordFlow
        accountRole={role}
        email={email}
        onReset={(emailSetupCode) => reset.mutateAsync({ username, emailSetupCode })}
      />
    </Section>
  );
}

// Reset a doctor's password: the same flow on the doctor's endpoint.
export function DoctorPasswordSection({
  doctorId,
  email,
}: {
  doctorId: number;
  email?: string | null;
}) {
  const reset = useResetDoctorPassword();
  return (
    <Section title="Password">
      <ResetPasswordFlow
        accountRole="doctor"
        email={email}
        onReset={(emailSetupCode) => reset.mutateAsync({ id: doctorId, emailSetupCode })}
      />
    </Section>
  );
}

// An operating account's institution sign-in, on the account panel.
export function AccountInstitutionSignInSection({
  username,
  institution,
}: {
  username: string;
  institution: InstitutionRef;
}) {
  const reset = useResetAccountInstitutionSignIn();
  const signIn = useAccountInstitutionSignIn(username);
  return (
    <InstitutionSignInSection
      institution={institution}
      signIn={signIn}
      onReset={() => reset.mutateAsync({ username })}
    />
  );
}

// A doctor's: the same, on the doctor's endpoints.
export function DoctorInstitutionSignInSection({
  doctorId,
  institution,
}: {
  doctorId: number;
  institution: InstitutionRef;
}) {
  const reset = useResetDoctorInstitutionSignIn();
  const signIn = useDoctorInstitutionSignIn(doctorId);
  return (
    <InstitutionSignInSection
      institution={institution}
      signIn={signIn}
      onReset={() => reset.mutateAsync({ id: doctorId })}
    />
  );
}

/**
 * The person's institution sign-in: whether they've linked their institution
 * account (#273), and "Reset institution sign-in" (#262), which removes the
 * institution accounts linked to their sign-in, so the next one they link
 * becomes theirs, and signs them out everywhere, since a session may have come
 * through a link that wasn't theirs. For when the link changed, or isn't
 * theirs, and their institution refuses them ("Your institution sign-in has
 * changed").
 */
export function InstitutionSignInSection({
  institution,
  signIn,
  onReset,
}: {
  institution: InstitutionRef;
  signIn: UseQueryResult<InstitutionSignIn, ApiError>;
  onReset: () => Promise<InstitutionSignInReset>;
}) {
  const [confirming, setConfirming] = useState(false);
  const [pending, setPending] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [done, setDone] = useState<InstitutionSignInReset | null>(null);

  const run = async () => {
    setPending(true);
    setError(null);
    try {
      setDone(await onReset());
      setConfirming(false);
    } catch (err) {
      setError(
        err instanceof ApiError
          ? explainError(err.error)
          : "Couldn't reach the server. Try again in a moment.",
      );
    } finally {
      setPending(false);
    }
  };

  return (
    <Section title="Institution sign-in">
      <SignInStateLine institution={institution} signIn={signIn} />
      {done ? (
        <div className="flex flex-col gap-3">
          <p role="status" className="text-sm text-[var(--foreground)]">
            {done.removedProviders.length > 0
              ? `Reset. Their ${institution.name} sign-in is unlinked and they're signed out. The next one they link becomes theirs.`
              : "Reset. Nothing was linked, and they're signed out."}
          </p>
          <div>
            <Button variant="ghost" size="sm" onClick={() => setDone(null)}>
              Done
            </Button>
          </div>
        </div>
      ) : !confirming ? (
        <div className="flex flex-col gap-3">
          <Hint>
            If their {institution.name} sign-in changed, or isn&rsquo;t theirs, reset it.
            They&rsquo;re signed out everywhere, and the next {institution.name} account they link
            becomes theirs.
          </Hint>
          <div>
            <Button variant="secondary" onClick={() => setConfirming(true)}>
              <Link2Off className="size-4" aria-hidden />
              Reset institution sign-in
            </Button>
          </div>
        </div>
      ) : (
        <div className="flex flex-col gap-3 rounded-xl border border-rose-200 bg-rose-50/50 p-4">
          <p className="text-sm font-medium text-rose-900">
            Unlink their {institution.name} sign-in and sign them out everywhere? Their password
            doesn&rsquo;t change. If the link wasn&rsquo;t theirs, reset their password too.
          </p>
          {error ? <ErrorBanner>{error}</ErrorBanner> : null}
          <div className="flex gap-2">
            <Button variant="destructive" size="sm" onClick={run} disabled={pending}>
              {pending ? "Resetting…" : "Reset institution sign-in"}
            </Button>
            <Button
              variant="ghost"
              size="sm"
              onClick={() => {
                setConfirming(false);
                setError(null);
              }}
              disabled={pending}
            >
              Cancel
            </Button>
          </div>
        </div>
      )}
    </Section>
  );
}

// What each state means for the person, and what to do about it.
const SIGN_IN_STATE_HINT: Record<InstitutionSignInState, (name: string) => string> = {
  linked: (name) => `They can sign in with their ${name} account.`,
  not_linked: (name) =>
    `Ask them to sign in and link their ${name} account on the Account security page.`,
  needs_reset: (name) =>
    `Their ${name} sign-in has changed, so it won't work. Reset it, then ask them to link their ${name} account again.`,
  unknown: (name) => `Couldn't check their ${name} sign-in right now.`,
  not_set_up: (name) =>
    `They haven't set up their account yet. Once they have, they can link their ${name} account on the Account security page.`,
};

const SIGN_IN_STATE_TONE: Record<InstitutionSignInState, string> = {
  linked: "border-emerald-200 bg-emerald-50 text-emerald-700",
  not_linked: "border-amber-200 bg-amber-50 text-amber-800",
  needs_reset: "border-rose-200 bg-rose-50 text-rose-700",
  unknown: "border-[var(--border)] bg-[var(--muted)]/60 text-[var(--muted-foreground)]",
  not_set_up: "border-[var(--border)] bg-[var(--muted)]/60 text-[var(--muted-foreground)]",
};

const SIGN_IN_STATE_DOT: Record<InstitutionSignInState, string> = {
  linked: "bg-emerald-500",
  not_linked: "bg-amber-500",
  needs_reset: "bg-rose-500",
  unknown: "bg-[var(--muted-foreground)]",
  not_set_up: "bg-[var(--muted-foreground)]",
};

// Whether they've linked their institution account (#273), from their sign-in
// as it is now. The server or the network failing reads as "Couldn't check",
// which may pass; a refusal (403, 404) says why instead.
function SignInStateLine({
  institution,
  signIn,
}: {
  institution: InstitutionRef;
  signIn: UseQueryResult<InstitutionSignIn, ApiError>;
}) {
  if (signIn.isPending) {
    return <p className="text-sm text-[var(--muted-foreground)]">Checking…</p>;
  }
  if (signIn.isError && signIn.error.status >= 400 && signIn.error.status < 500) {
    return <ApiErrorBanner error={signIn.error} />;
  }
  const state: InstitutionSignInState | null = signIn.isError
    ? "unknown"
    : (signIn.data?.state ?? null);
  // They belong to no institution now (moved meanwhile): nothing to say.
  if (state === null) return null;
  return (
    <div role="status" className="flex flex-col items-start gap-2">
      <span
        className={`inline-flex items-center gap-1.5 rounded-full border px-3 py-1 text-xs font-medium ${SIGN_IN_STATE_TONE[state]}`}
      >
        <span className={`h-1.5 w-1.5 rounded-full ${SIGN_IN_STATE_DOT[state]}`} aria-hidden />
        {SIGN_IN_STATE_LABEL[state]}
      </span>
      <p className="text-sm text-[var(--foreground)]">
        {SIGN_IN_STATE_HINT[state](institution.name)}
      </p>
      {state === "unknown" ? (
        <Button
          variant="ghost"
          size="sm"
          onClick={() => signIn.refetch()}
          disabled={signIn.isFetching}
        >
          <RefreshCw className="size-4" aria-hidden />
          {signIn.isFetching ? "Checking…" : "Check again"}
        </Button>
      ) : null}
    </div>
  );
}

/** Reset → confirm (and choose how the code goes out) → the setup code.
 *  Nobody types the new password: the person chooses it with the code. */
function ResetPasswordFlow({
  accountRole,
  email,
  onReset,
}: {
  accountRole: string;
  email?: string | null;
  onReset: (emailSetupCode: boolean) => Promise<SetupCode>;
}) {
  const [confirming, setConfirming] = useState(false);
  const [emailIt, setEmailIt] = useState(false);
  const [pending, setPending] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [setup, setSetup] = useState<SetupCode | null>(null);

  const run = async () => {
    setPending(true);
    setError(null);
    try {
      setSetup(await onReset(emailIt));
      setConfirming(false);
    } catch (err) {
      setError(
        err instanceof ApiError
          ? explainError(err.error)
          : "Couldn't reach the server. Try again in a moment.",
      );
    } finally {
      setPending(false);
    }
  };

  if (setup) {
    return (
      <div className="flex flex-col gap-3">
        <SetupCodeCard setup={setup} />
        <div>
          <Button variant="ghost" size="sm" onClick={() => setSetup(null)}>
            Done
          </Button>
        </div>
      </div>
    );
  }

  if (!confirming) {
    return (
      <div className="flex flex-col gap-3">
        <Hint>
          They&rsquo;re signed out everywhere and their current password stops working. They then
          choose a new one with a one-time setup code.
        </Hint>
        <div>
          <Button variant="secondary" onClick={() => setConfirming(true)}>
            <KeyRound className="size-4" aria-hidden />
            Reset password
          </Button>
        </div>
      </div>
    );
  }

  return (
    <div className="flex flex-col gap-3 rounded-xl border border-rose-200 bg-rose-50/50 p-4">
      <p className="text-sm font-medium text-rose-900">
        Reset this password? They&rsquo;re signed out now, and can&rsquo;t sign in until they use
        the setup code.
      </p>
      <EmailSetupCodeOption
        accountRole={accountRole}
        email={email}
        checked={emailIt}
        onChange={setEmailIt}
      />
      {error ? <ErrorBanner>{error}</ErrorBanner> : null}
      <div className="flex gap-2">
        <Button variant="destructive" size="sm" onClick={run} disabled={pending}>
          {pending ? "Resetting…" : "Reset password"}
        </Button>
        <Button
          variant="ghost"
          size="sm"
          onClick={() => {
            setConfirming(false);
            setError(null);
          }}
          disabled={pending}
        >
          Cancel
        </Button>
      </div>
    </div>
  );
}

// ── layout helpers (shared) ────────────────────────────────────────────

export function StatusHeader({
  active,
  label,
  sub,
}: {
  active: boolean;
  label: string;
  sub?: string;
}) {
  return (
    <div className="flex items-center gap-3">
      <span
        className={
          "inline-flex items-center gap-1.5 rounded-full border px-3 py-1 text-xs font-medium " +
          (active
            ? "border-emerald-200 bg-emerald-50 text-emerald-700"
            : "border-rose-200 bg-rose-50 text-rose-700")
        }
      >
        <span
          className={`h-1.5 w-1.5 rounded-full ${active ? "bg-emerald-500" : "bg-rose-500"}`}
          aria-hidden
        />
        {label}
      </span>
      {sub ? <span className="truncate text-sm text-[var(--muted-foreground)]">{sub}</span> : null}
    </div>
  );
}

export function Section({
  title,
  tone = "default",
  children,
}: {
  title: string;
  tone?: "default" | "danger";
  children: React.ReactNode;
}) {
  return (
    <section className="flex flex-col gap-3">
      <h3
        className={
          "text-field-label " +
          (tone === "danger" ? "text-rose-600" : "text-[var(--muted-foreground)]")
        }
      >
        {title}
      </h3>
      {children}
    </section>
  );
}

export function Field({
  label,
  children,
  error,
}: {
  label: string;
  children: React.ReactNode;
  error?: string;
}) {
  return (
    <div className="flex flex-col gap-1.5">
      <Label>{label}</Label>
      {children}
      {error ? <p className="text-xs text-rose-600">{error}</p> : null}
    </div>
  );
}

export function Hint({ children }: { children: React.ReactNode }) {
  return <p className="text-xs text-[var(--muted-foreground)]">{children}</p>;
}
