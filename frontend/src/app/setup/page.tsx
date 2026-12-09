"use client";

import { Suspense, useEffect, useMemo, useState, type FormEvent } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { motion } from "framer-motion";
import {
  ArrowRight,
  KeyRound,
  LogIn,
  Plus,
  RefreshCw,
  ServerCog,
  ShieldCheck,
  Trash2,
} from "lucide-react";

import { BrandLogo } from "@/components/brand/brand-logo";
import { Button, buttonVariants } from "@/components/primitives/button";
import { Input, Label } from "@/components/primitives/input";
import { SectionLabel } from "@/components/primitives/section-label";
import { Select } from "@/components/primitives/select";
import { ApiError } from "@/lib/api";
import { emailError } from "@/lib/login-email";
import { EmailHint } from "@/components/primitives/email-hint";
import { explainError } from "@/lib/error-codes";
import { fadeIn, fadeInUp, staggerTight } from "@/lib/motion";
import { flowIdOf, stashSetupCode } from "@/lib/setup-code-handoff";
import {
  useClaimSetup,
  useReissueSetupCode,
  useSetupStatus,
  useVerifySetupToken,
} from "@/lib/use-api";
import type {
  SetupCode,
  SetupStatusResponse,
  SysAdminSetupResponse,
  VerifySetupTokenResponse,
} from "@/types/api";

const DEFAULT_TZ = "Asia/Colombo";

// Fallback list for browsers without Intl.supportedValuesOf (pre-2022 builds).
// The runtime check below prefers the full IANA set when available.
const FALLBACK_TZ = [
  "UTC",
  "Asia/Colombo",
  "Asia/Kolkata",
  "Asia/Dhaka",
  "Asia/Karachi",
  "Asia/Dubai",
  "Asia/Singapore",
  "Asia/Tokyo",
  "Europe/London",
  "Europe/Berlin",
  "America/New_York",
  "America/Los_Angeles",
];

function listTimezones(): string[] {
  const intl = Intl as unknown as { supportedValuesOf?: (k: string) => string[] };
  if (typeof intl.supportedValuesOf === "function") {
    try {
      return intl.supportedValuesOf("timeZone");
    } catch {
      // fall through to fallback
    }
  }
  return FALLBACK_TZ;
}

// First-run setup (plan §3.8, D29). The page is public: the setup token is
// the only credential, kept in memory and sent with each call. It names the
// sys-admin; it never signs anyone in. The sys-admin chooses a password with
// the setup code the claim returns, and signs in through Kratos like
// everyone else. Their first sign-in completes setup.
//
//   unclaimed → token → configure → code     (the claim)
//   claimed   → sign in, or token → new code (a lost code or a wrong email)
//   ready     → /login
export default function SetupPage() {
  return (
    <Suspense fallback={null}>
      <SetupWizard />
    </Suspense>
  );
}

type Stage =
  | { kind: "token" }
  | { kind: "configure"; token: string }
  // The token, if this tab has verified it: the re-issue form starts with it.
  | { kind: "claimed"; token?: string }
  | { kind: "issued"; result: SysAdminSetupResponse; token: string };

// Readiness is polled until Kratos and the OIDC client answer: on a fresh
// deploy the wizard can be open before the stack has finished starting.
const READINESS_POLL_MS = 2_000;

function isReady(status: SetupStatusResponse | undefined): boolean {
  return status?.kratosReady !== false && status?.oidcClientReady !== false;
}

function SetupWizard() {
  const router = useRouter();
  const [polling, setPolling] = useState(false);
  const status = useSetupStatus({ pollMs: polling ? READINESS_POLL_MS : false });
  const [stage, setStage] = useState<Stage>({ kind: "token" });
  const state = status.data?.state;
  const ready = isReady(status.data);

  useEffect(() => setPolling(state !== "ready" && !ready), [state, ready]);

  // Completed setup: sign in. Claimed: the sys-admin exists, so the wizard
  // offers signing in, or a new code; a tab that lost a claim to another
  // lands here too. A code just issued stays on screen whatever the status
  // says.
  useEffect(() => {
    if (stage.kind === "issued") return;
    if (state === "ready") router.replace("/login");
    else if (state === "claimed" && stage.kind !== "claimed") {
      setStage({ kind: "claimed", token: stage.kind === "configure" ? stage.token : undefined });
    }
  }, [state, stage, router]);

  const copy = STAGE_COPY[stage.kind];

  return (
    <main className="relative min-h-screen overflow-hidden">
      <Ambient />
      <BrandStrip />

      <div className="mx-auto grid min-h-screen max-w-6xl items-center gap-12 px-6 py-24 sm:px-8 lg:grid-cols-[1.1fr_0.9fr]">
        <motion.div
          initial="hidden"
          animate="visible"
          variants={staggerTight}
          className="flex flex-col gap-7"
        >
          <motion.div variants={fadeInUp}>
            <SectionLabel pulse>{copy.label}</SectionLabel>
          </motion.div>

          <motion.h1 variants={fadeInUp} className="text-page-heading">
            {copy.heading}
          </motion.h1>

          <motion.p
            variants={fadeInUp}
            className="max-w-lg text-clinical-value text-[var(--muted-foreground)]"
          >
            {copy.lead}
          </motion.p>

          {stage.kind !== "issued" && !ready && <WaitingForServices status={status.data} />}

          {stage.kind === "token" && (
            <TokenStage
              onVerified={(token, state) =>
                // Claimed already (the status query is stale or failed):
                // sign in, or a new code, rather than the claim form.
                setStage(
                  state === "claimed" ? { kind: "claimed", token } : { kind: "configure", token },
                )
              }
            />
          )}
          {stage.kind === "configure" && (
            <ConfigureStage
              token={stage.token}
              ready={ready}
              onClaimed={(result) => setStage({ kind: "issued", result, token: stage.token })}
              onTokenRejected={() => setStage({ kind: "token" })}
            />
          )}
          {stage.kind === "claimed" && (
            <ClaimedStage
              knownToken={stage.token}
              onIssued={(result, token) => setStage({ kind: "issued", result, token })}
            />
          )}
          {stage.kind === "issued" && (
            <IssuedStage
              result={stage.result}
              token={stage.token}
              onReissued={(result) => setStage({ ...stage, result })}
            />
          )}

          {(stage.kind === "token" || stage.kind === "claimed") && (
            <motion.p variants={fadeIn} className="text-xs text-[var(--muted-foreground)]">
              Stuck? Run{" "}
              <code className="rounded bg-[var(--muted)] px-1 py-0.5 font-mono text-xs">
                docker compose logs api | grep -A3 &quot;setup token&quot;
              </code>{" "}
              for the latest token banner.
            </motion.p>
          )}
        </motion.div>

        <div className="hidden lg:flex lg:items-center lg:justify-center">
          <SetupHeroGraphic stage={stage.kind} />
        </div>
      </div>
    </main>
  );
}

const STAGE_COPY: Record<Stage["kind"], { label: string; heading: string; lead: string }> = {
  token: {
    label: "Step 1 of 3 · Setup token",
    heading: "Welcome to HapuTele.",
    lead: "Paste the one-time setup token printed when the api container started. Find it in the container logs or at /data/setup-token inside the api container.",
  },
  configure: {
    label: "Step 2 of 3 · Configure",
    heading: "Configure your clinic.",
    lead: "The sys-admin's sign-in email, the institute identity and timezone defaults. You can change all of it later. You'll add your team's accounts after you sign in.",
  },
  issued: {
    label: "Step 3 of 3 · Your password",
    heading: "Choose your password.",
    lead: "Use this setup code to choose the password you'll sign in with. Your first sign-in finishes setup.",
  },
  claimed: {
    label: "Almost done · Sign in",
    heading: "Sign in to finish setup.",
    lead: "The sys-admin is named. Setup finishes when they first sign in. If the setup code was lost, or the email was wrong, get a new code with the setup token.",
  },
};

// ── Waiting for Kratos and Hydra ──────────────────────────────────────

function WaitingForServices({ status }: { status: SetupStatusResponse | undefined }) {
  const waitingFor = [
    status?.kratosReady === false && "the identity service (Kratos)",
    status?.oidcClientReady === false && "the sign-in client (Hydra)",
  ].filter(Boolean);
  return (
    <motion.div
      variants={fadeIn}
      role="status"
      className="flex max-w-lg items-start gap-3 rounded-xl border border-amber-200 bg-amber-50 px-4 py-3 text-sm text-amber-800"
    >
      <RefreshCw className="mt-0.5 size-4 shrink-0 animate-spin" aria-hidden />
      <p>
        Waiting for {waitingFor.join(" and ")} to start. This page carries on by itself once{" "}
        {waitingFor.length > 1 ? "they're" : "it's"} ready.
      </p>
    </motion.div>
  );
}

// ── Step 1 — token entry ──────────────────────────────────────────────

function TokenStage({
  onVerified,
}: {
  onVerified: (token: string, state: VerifySetupTokenResponse["state"]) => void;
}) {
  const verify = useVerifySetupToken();
  const [token, setToken] = useState("");
  const [error, setError] = useState<string | null>(null);

  const onSubmit = async (e: FormEvent) => {
    e.preventDefault();
    setError(null);
    const trimmed = token.trim();
    if (!trimmed) {
      setError("Paste the setup token to continue.");
      return;
    }
    try {
      const result = await verify.mutateAsync({ token: trimmed });
      onVerified(trimmed, result.state);
    } catch (err) {
      setError(
        err instanceof ApiError
          ? explainError(err.error)
          : "Couldn't reach the server. Try again in a moment.",
      );
    }
  };

  return (
    <motion.form
      variants={fadeInUp}
      onSubmit={onSubmit}
      className="flex w-full max-w-md flex-col gap-4"
    >
      <TokenField value={token} onChange={setToken} autoFocus />
      {error && <ErrorPill>{error}</ErrorPill>}
      <Button type="submit" size="lg" disabled={verify.isPending} className="w-full sm:w-auto">
        <KeyRound className="h-4 w-4" />
        {verify.isPending ? "Verifying…" : "Verify token"}
        <ArrowRight className="h-4 w-4 transition-transform group-hover:translate-x-1" />
      </Button>
    </motion.form>
  );
}

function TokenField({
  value,
  onChange,
  autoFocus,
}: {
  value: string;
  onChange: (value: string) => void;
  autoFocus?: boolean;
}) {
  return (
    <div className="flex flex-col gap-2">
      <Label htmlFor="setup-token">Setup token</Label>
      <Input
        id="setup-token"
        value={value}
        onChange={(e) => onChange(e.target.value)}
        autoComplete="off"
        autoFocus={autoFocus}
        spellCheck={false}
        placeholder="e.g. FoQBaDPMaTOrnwh3h-zdjpAsEi6lkcDiV2ADnyUJRSQ"
        required
      />
    </div>
  );
}

// ── Step 2 — configure ─────────────────────────────────────────────────

// Backend error codes are field-specific on the wire. This map routes each
// code to the input that owns it; the rest go to `_form`.
const BACKEND_ERROR_TO_FIELD: Record<string, string> = {
  email_taken: "email",
  setup_email_taken: "email",
  setup_email_required: "email",
  email_invalid: "email",
  email_too_long: "email",
  email_required: "email",
  setup_address_required: "addressLines",
  setup_institute_name_required: "instituteName",
  setup_institute_phone_required: "contactPhone",
};

function ConfigureStage({
  token,
  ready,
  onClaimed,
  onTokenRejected,
}: {
  token: string;
  ready: boolean;
  onClaimed: (result: SysAdminSetupResponse) => void;
  onTokenRejected: () => void;
}) {
  const claim = useClaimSetup();
  const timezones = useMemo(listTimezones, []);

  const [email, setEmail] = useState("");
  const [instituteName, setInstituteName] = useState("");
  const [addressLines, setAddressLines] = useState<string[]>([""]);
  const [contactPhone, setContactPhone] = useState("");
  const [contactEmail, setContactEmail] = useState("");
  const [appTimezone, setAppTimezone] = useState(DEFAULT_TZ);
  const [exportTimezone, setExportTimezone] = useState(DEFAULT_TZ);
  const [masterConsentVersion, setMasterConsentVersion] = useState("v1");
  // Per-field errors. `_form` is reserved for non-field-specific messages.
  // Cleared on every onSubmit so a resubmit walks the rules from a clean slate.
  const [errors, setErrors] = useState<Record<string, string>>({});

  const onSubmit = async (e: FormEvent) => {
    e.preventDefault();

    // Validation gate: walk every field, collect every error, apply them
    // in one pass. If anything is wrong, no API call fires.
    const next: Record<string, string> = {};

    // The server derives the sys-admin's username from this (D23).
    const emailErr = emailError(email);
    if (emailErr) next.email = emailErr;

    if (!instituteName.trim()) next.instituteName = "Institute name is required.";

    const lines = addressLines.map((s) => s.trim()).filter(Boolean);
    if (lines.length === 0) next.addressLines = "Provide at least one address line.";

    if (!contactPhone.trim()) next.contactPhone = "Contact phone is required.";
    if (!contactEmail.trim()) next.contactEmail = "Contact email is required.";

    setErrors(next);
    if (Object.keys(next).length > 0) return;

    try {
      const result = await claim.mutateAsync({
        token,
        // The server trims and lowercases the email.
        sysAdmin: { email: email.trim() },
        instituteIdentity: {
          name: instituteName.trim(),
          addressLines: lines,
          contactPhone: contactPhone.trim(),
          contactEmail: contactEmail.trim(),
        },
        appTimezone: appTimezone.trim(),
        exportTimezone: exportTimezone.trim(),
        masterConsentVersion: masterConsentVersion.trim(),
      });
      onClaimed(result);
    } catch (err) {
      if (err instanceof ApiError) {
        if (err.error === "setup_token_invalid") {
          // The server restarted and rotated the token, or it was
          // mistyped into another tab. Start again from the token.
          setErrors({ _form: explainError(err.error) });
          setTimeout(onTokenRejected, 1200);
          return;
        }
        const field = BACKEND_ERROR_TO_FIELD[err.error] ?? "_form";
        setErrors({ [field]: explainError(err.error) });
      } else {
        setErrors({ _form: "Couldn't reach the server. Try again in a moment." });
      }
    }
  };

  return (
    <motion.form
      variants={fadeInUp}
      onSubmit={onSubmit}
      className="flex w-full max-w-2xl flex-col gap-6"
    >
      <FieldGroup title="Sys-admin">
        <Field
          label="Sign-in email"
          htmlFor="sa-email"
          hint="The sys-admin signs in with this. You'll choose the password next, with a setup code."
          error={errors.email}
        >
          <Input
            id="sa-email"
            type="email"
            value={email}
            onChange={(e) => setEmail(e.target.value)}
            placeholder="e.g. it@clinic.lk"
            autoComplete="off"
          />
          <EmailHint email={email} />
        </Field>
      </FieldGroup>

      <FieldGroup title="Institute identity">
        <Field label="Institute name" htmlFor="i-name" error={errors.instituteName}>
          <Input
            id="i-name"
            value={instituteName}
            onChange={(e) => setInstituteName(e.target.value)}
            placeholder="e.g. HapuTele Demo Clinic"
          />
        </Field>
        <div className="flex flex-col gap-2">
          <Label>Address lines</Label>
          {addressLines.map((line, idx) => (
            <div key={idx} className="flex items-center gap-2">
              <Input
                value={line}
                onChange={(e) => {
                  const next = [...addressLines];
                  next[idx] = e.target.value;
                  setAddressLines(next);
                }}
                placeholder="Address line"
              />
              {addressLines.length > 1 && (
                <Button
                  variant="ghost"
                  size="icon"
                  type="button"
                  onClick={() => setAddressLines(addressLines.filter((_, i) => i !== idx))}
                  aria-label={`Remove address line ${idx + 1}`}
                >
                  <Trash2 className="h-4 w-4" />
                </Button>
              )}
            </div>
          ))}
          <Button
            variant="ghost"
            size="sm"
            type="button"
            onClick={() => setAddressLines([...addressLines, ""])}
            className="self-start"
          >
            <Plus className="h-4 w-4" />
            Add line
          </Button>
          {errors.addressLines && <ErrorPill>{errors.addressLines}</ErrorPill>}
        </div>
        <Field label="Contact phone" htmlFor="i-phone" error={errors.contactPhone}>
          <Input
            id="i-phone"
            value={contactPhone}
            onChange={(e) => setContactPhone(e.target.value)}
            placeholder="+94 11 555 0100"
          />
        </Field>
        <Field label="Contact email" htmlFor="i-email" error={errors.contactEmail}>
          <Input
            id="i-email"
            type="email"
            value={contactEmail}
            onChange={(e) => setContactEmail(e.target.value)}
            placeholder="ops@example.com"
          />
        </Field>
      </FieldGroup>

      <FieldGroup title="Defaults">
        <Field
          label="App timezone"
          htmlFor="tz-app"
          hint="IANA zone for clinic-facing dates (calendar, PDFs)."
        >
          <Select
            id="tz-app"
            value={appTimezone}
            onChange={(e) => setAppTimezone(e.target.value)}
            required
          >
            <TimezoneOptions zones={timezones} current={appTimezone} />
          </Select>
        </Field>
        <Field
          label="Export timezone"
          htmlFor="tz-export"
          hint="IANA zone for medication-pickup and prescription-zip windows."
        >
          <Select
            id="tz-export"
            value={exportTimezone}
            onChange={(e) => setExportTimezone(e.target.value)}
            required
          >
            <TimezoneOptions zones={timezones} current={exportTimezone} />
          </Select>
        </Field>
        <Field
          label="Master consent version"
          htmlFor="mcv"
          hint="Stamped on every patient consent record for audit. Bump when you revise the consent text."
        >
          <Input
            id="mcv"
            value={masterConsentVersion}
            onChange={(e) => setMasterConsentVersion(e.target.value)}
            placeholder="v1"
            required
          />
        </Field>
      </FieldGroup>

      {errors._form && <ErrorPill>{errors._form}</ErrorPill>}

      <Button
        type="submit"
        size="lg"
        disabled={claim.isPending || !ready}
        className="w-full sm:w-auto"
      >
        <ServerCog className="h-4 w-4" />
        {claim.isPending ? "Setting up…" : "Set up the system"}
        <ArrowRight className="h-4 w-4 transition-transform group-hover:translate-x-1" />
      </Button>
    </motion.form>
  );
}

// ── Step 3 — the sys-admin's setup code ──────────────────────────────

const EXPIRY = new Intl.DateTimeFormat(undefined, { dateStyle: "medium", timeStyle: "short" });

function IssuedStage({
  result,
  token,
  onReissued,
}: {
  result: SysAdminSetupResponse;
  token: string;
  onReissued: (result: SysAdminSetupResponse) => void;
}) {
  const setup = result.setup ?? null;
  if (!setup?.code || !setup.link) {
    return <NoCodeYet email={result.email} token={token} onReissued={onReissued} />;
  }
  return <SysAdminCode setup={setup} email={result.email} />;
}

/** The sys-admin's own code: shown once, and handed to /recovery in this
 *  tab so it's filled in there. Never emailed (D25). */
function SysAdminCode({ setup, email }: { setup: SetupCode; email: string }) {
  const flowId = setup.link ? flowIdOf(setup.link) : null;
  useEffect(() => {
    if (flowId && setup.code) stashSetupCode(flowId, setup.code);
  }, [flowId, setup.code]);

  return (
    <motion.div variants={fadeInUp} className="flex w-full max-w-md flex-col gap-5">
      <div className="flex flex-col gap-3 rounded-2xl border border-[var(--border)] bg-[var(--muted)]/30 p-5">
        <div className="flex items-center gap-2 text-sm font-medium">
          <KeyRound className="size-4 text-[var(--accent)]" aria-hidden />
          Setup code for {email}
        </div>
        <output
          className="font-mono text-3xl font-semibold tracking-[0.3em] text-[var(--foreground)]"
          aria-label="Setup code"
        >
          {setup.code}
        </output>
        <p className="text-xs text-[var(--muted-foreground)]">
          It&rsquo;s filled in for you on the next page, works once, and expires{" "}
          {EXPIRY.format(new Date(setup.expiresAt))}.{" "}
          <span className="font-medium text-[var(--foreground)]">
            It won&rsquo;t be shown again.
          </span>{" "}
          Lost it? Come back here with the setup token for a new one.
        </p>
      </div>
      <Link
        href={setup.link ?? "/recovery"}
        className={buttonVariants({ size: "lg", className: "w-full sm:w-fit" })}
      >
        Choose your password <ArrowRight className="h-4 w-4" />
      </Link>
    </motion.div>
  );
}

/** The claim committed, but Kratos couldn't issue the code: the system is
 *  set up, and a re-issue with the token in memory finishes the job. */
function NoCodeYet({
  email,
  token,
  onReissued,
}: {
  email: string;
  token: string;
  onReissued: (result: SysAdminSetupResponse) => void;
}) {
  const reissue = useReissueSetupCode();
  const [error, setError] = useState<string | null>(null);
  return (
    <motion.div variants={fadeInUp} className="flex w-full max-w-md flex-col gap-4">
      <ErrorPill>
        The system is set up for {email}, but a setup code couldn&rsquo;t be issued just now.
      </ErrorPill>
      {error && <ErrorPill>{error}</ErrorPill>}
      <Button
        size="lg"
        className="w-full sm:w-fit"
        disabled={reissue.isPending}
        onClick={async () => {
          setError(null);
          try {
            onReissued(await reissue.mutateAsync({ token }));
          } catch (err) {
            setError(
              err instanceof ApiError
                ? explainError(err.error)
                : "Couldn't reach the server. Try again in a moment.",
            );
          }
        }}
      >
        <RefreshCw className="h-4 w-4" />
        {reissue.isPending ? "Issuing…" : "Issue the setup code"}
      </Button>
    </motion.div>
  );
}

// ── Claimed: sign in, or a new code ──────────────────────────────────

function ClaimedStage({
  knownToken,
  onIssued,
}: {
  knownToken?: string;
  onIssued: (result: SysAdminSetupResponse, token: string) => void;
}) {
  const reissue = useReissueSetupCode();
  const [open, setOpen] = useState(false);
  const [token, setToken] = useState(knownToken ?? "");
  const [email, setEmail] = useState("");
  const [errors, setErrors] = useState<Record<string, string>>({});

  const onSubmit = async (e: FormEvent) => {
    e.preventDefault();
    const next: Record<string, string> = {};
    const trimmedToken = token.trim();
    if (!trimmedToken) next.token = "Paste the setup token to continue.";
    const emailErr = email.trim() ? emailError(email) : null;
    if (emailErr) next.email = emailErr;
    setErrors(next);
    if (Object.keys(next).length > 0) return;
    try {
      const result = await reissue.mutateAsync({
        token: trimmedToken,
        email: email.trim() || undefined,
      });
      onIssued(result, trimmedToken);
    } catch (err) {
      if (err instanceof ApiError) {
        const field =
          err.error === "setup_token_invalid"
            ? "token"
            : (BACKEND_ERROR_TO_FIELD[err.error] ?? "_form");
        setErrors({ [field]: explainError(err.error) });
      } else {
        setErrors({ _form: "Couldn't reach the server. Try again in a moment." });
      }
    }
  };

  return (
    <motion.div variants={fadeInUp} className="flex w-full max-w-md flex-col gap-6">
      <Link href="/login" className={buttonVariants({ size: "lg", className: "w-full sm:w-fit" })}>
        <LogIn className="h-4 w-4" />
        Sign in
      </Link>

      {!open ? (
        <button
          type="button"
          onClick={() => setOpen(true)}
          className="self-start text-sm font-medium text-[var(--accent)] underline-offset-4 hover:underline"
        >
          Lost the setup code, or the email was wrong?
        </button>
      ) : (
        <form
          onSubmit={onSubmit}
          className="flex flex-col gap-4 rounded-2xl border border-[var(--border)] bg-[var(--muted)]/30 p-5"
        >
          <p className="text-sm text-[var(--muted-foreground)]">
            A new code replaces the earlier ones. A password chosen with one of them stops working
            too.
          </p>
          <TokenField value={token} onChange={setToken} autoFocus />
          {errors.token && <ErrorPill>{errors.token}</ErrorPill>}
          <Field
            label="Corrected sign-in email (optional)"
            htmlFor="reissue-email"
            hint="Leave empty to keep the email given at setup."
            error={errors.email}
          >
            <Input
              id="reissue-email"
              type="email"
              value={email}
              onChange={(e) => setEmail(e.target.value)}
              autoComplete="off"
            />
          </Field>
          {errors._form && <ErrorPill>{errors._form}</ErrorPill>}
          <Button type="submit" disabled={reissue.isPending} className="w-full sm:w-fit">
            <RefreshCw className="h-4 w-4" />
            {reissue.isPending ? "Issuing…" : "Get a new setup code"}
          </Button>
        </form>
      )}
    </motion.div>
  );
}

// ── Bits ───────────────────────────────────────────────────────────────

function Field({
  label,
  htmlFor,
  hint,
  error,
  children,
}: {
  label: string;
  htmlFor: string;
  hint?: string;
  error?: string;
  children: React.ReactNode;
}) {
  return (
    <div className="flex flex-col gap-2">
      <Label htmlFor={htmlFor}>{label}</Label>
      {children}
      {hint && <span className="text-xs text-[var(--muted-foreground)]">{hint}</span>}
      {error && <ErrorPill>{error}</ErrorPill>}
    </div>
  );
}

// If the operator-configured default isn't in the browser's IANA list (rare —
// some Linux containers ship a tighter tzdata), inject it so the controlled
// `value` always matches an option and React doesn't warn.
function TimezoneOptions({ zones, current }: { zones: string[]; current: string }) {
  const list = zones.includes(current) ? zones : [current, ...zones];
  return (
    <>
      {list.map((tz) => (
        <option key={tz} value={tz}>
          {tz}
        </option>
      ))}
    </>
  );
}

function FieldGroup({ title, children }: { title: string; children: React.ReactNode }) {
  return (
    <fieldset className="flex flex-col gap-4 rounded-2xl border border-[var(--border)] bg-[var(--muted)]/30 p-5">
      <legend className="px-2 text-section-heading text-[var(--muted-foreground)]">{title}</legend>
      {children}
    </fieldset>
  );
}

function ErrorPill({ children }: { children: React.ReactNode }) {
  return (
    <motion.div
      role="alert"
      initial={{ opacity: 0, y: -4 }}
      animate={{ opacity: 1, y: 0 }}
      className="rounded-xl border border-rose-200 bg-rose-50 px-4 py-3 text-sm text-rose-700"
    >
      {children}
    </motion.div>
  );
}

function Ambient() {
  return (
    <div className="pointer-events-none absolute inset-0 -z-10">
      <div className="absolute -left-32 top-0 h-[520px] w-[520px] rounded-full bg-[var(--accent)]/[0.04] blur-[150px]" />
      <div className="absolute -right-32 bottom-0 h-[520px] w-[520px] rounded-full bg-[var(--accent-secondary)]/[0.05] blur-[150px]" />
    </div>
  );
}

function BrandStrip() {
  return (
    <div className="absolute inset-x-0 top-0 z-10 px-6 py-6 sm:px-8">
      <div className="mx-auto flex max-w-6xl items-center justify-between">
        <BrandLogo />
        <span className="hidden text-xs text-[var(--muted-foreground)] sm:block">
          First-run setup
        </span>
      </div>
    </div>
  );
}

const HERO: Record<Stage["kind"], { icon: typeof KeyRound; title: string; detail: string }> = {
  token: {
    icon: KeyRound,
    title: "Bring the token",
    detail: "Printed in the api container logs. It works until the sys-admin first signs in.",
  },
  configure: {
    icon: ServerCog,
    title: "Name the sys-admin",
    detail: "One transaction. Nobody is signed in until they choose a password.",
  },
  issued: {
    icon: ShieldCheck,
    title: "Your password, your sign-in",
    detail: "The app never sees it: Kratos keeps it.",
  },
  claimed: {
    icon: LogIn,
    title: "One sign-in to go",
    detail: "The sys-admin's first sign-in finishes setup.",
  },
};

function SetupHeroGraphic({ stage }: { stage: Stage["kind"] }) {
  const { icon: Icon, title, detail } = HERO[stage];
  return (
    <div className="relative aspect-square w-full max-w-md">
      <div className="absolute inset-0 rounded-[2rem] bg-gradient-to-br from-[var(--accent)]/10 via-[var(--accent-secondary)]/5 to-transparent blur-2xl" />
      <div className="relative flex h-full w-full items-center justify-center rounded-[2rem] border border-[var(--border)] bg-[var(--card)]/80 p-12 shadow-sm backdrop-blur">
        <motion.div
          key={stage}
          initial={{ opacity: 0, scale: 0.9 }}
          animate={{ opacity: 1, scale: 1 }}
          transition={{ duration: 0.4, ease: "easeOut" }}
          className="flex flex-col items-center gap-6 text-center"
        >
          <div className="rounded-2xl bg-gradient-to-br from-[var(--accent)] to-[var(--accent-secondary)] p-5 shadow-accent">
            <Icon className="h-10 w-10 text-white" />
          </div>
          <div>
            <p className="text-section-heading">{title}</p>
            <p className="mt-2 text-sm text-[var(--muted-foreground)]">{detail}</p>
          </div>
        </motion.div>
      </div>
    </div>
  );
}
