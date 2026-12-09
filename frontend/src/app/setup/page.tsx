"use client";

import { Suspense, useEffect, useMemo, useState, type FormEvent } from "react";
import { useRouter } from "next/navigation";
import { motion } from "framer-motion";
import { ArrowRight, KeyRound, Plus, ServerCog, Trash2 } from "lucide-react";

import { BrandLogo } from "@/components/brand/brand-logo";
import { Button } from "@/components/primitives/button";
import { CapsLockHint } from "@/components/primitives/caps-lock-hint";
import { Input, Label } from "@/components/primitives/input";
import { SectionLabel } from "@/components/primitives/section-label";
import { Select } from "@/components/primitives/select";
import { ApiError } from "@/lib/api";
import { useAuth } from "@/lib/auth";
import { PASSWORD_LENGTH_HINT, newPasswordError, passwordError } from "@/lib/credentials";
import { emailError } from "@/lib/login-email";
import { EmailHint } from "@/components/primitives/email-hint";
import { explainError } from "@/lib/error-codes";
import { useCapsLock } from "@/lib/use-caps-lock";
import { fadeIn, fadeInUp, staggerTight } from "@/lib/motion";
import { useInitializeSystem, useSetupStatus, useVerifySetupToken } from "@/lib/use-api";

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

// The wizard is public (no auth, no Topbar) — it predates the existence of any
// account. SetupRequiredMiddleware lets /setup through pre-init; post-init the
// middleware returns 409 setup_already_completed on /setup/initialize and we
// also poll /setup/status here so a stale tab doesn't pretend the system is
// still uninitialized.
export default function SetupPage() {
  return (
    <Suspense fallback={null}>
      <SetupWizard />
    </Suspense>
  );
}

// Two stages: creating the team's accounts happens on the System page,
// where each gets a setup code (#220); #223 adds a getting-started
// checklist there. "done" holds the wizard while it navigates away.
type Stage = "token" | "configure" | "done";

function SetupWizard() {
  const router = useRouter();
  const status = useSetupStatus();

  const [stage, setStage] = useState<Stage>("token");
  // Setup-session JWT lives in React state — never a cookie. Captured
  // from POST /setup/verify-token's response body in stage 1, sent back
  // as Authorization: Bearer on /setup/initialize in stage 2. A page
  // refresh wipes this and forces the wizard back to stage 1, which is
  // intentional: no stale cookie can desync against an in-flight session.
  const [setupSessionToken, setSetupSessionToken] = useState<string | null>(null);

  // If the system is already initialized, bounce to login — unless this
  // wizard just initialized it and is on its way to the System page, so
  // a status refetch doesn't race that navigation.
  useEffect(() => {
    if (stage === "done") return;
    if (status.data?.initialized) router.replace("/login");
  }, [stage, status.data?.initialized, router]);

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
            <SectionLabel pulse>
              {stage === "token" ? "Step 1 of 2 · Setup token" : "Step 2 of 2 · Configure"}
            </SectionLabel>
          </motion.div>

          <motion.h1 variants={fadeInUp} className="text-page-heading">
            {stage === "token" ? <>Welcome to HapuTele.</> : <>Configure your clinic.</>}
          </motion.h1>

          <motion.p
            variants={fadeInUp}
            className="max-w-lg text-clinical-value text-[var(--muted-foreground)]"
          >
            {stage === "token"
              ? "Paste the one-time setup token printed when the api container started. Find it in the container logs or at /data/setup-token inside the api container."
              : "Your sys-admin account, institute identity, and timezone defaults. You can change all of it later. You'll add your team's accounts next, from the System page."}
          </motion.p>

          {stage === "token" ? (
            <TokenStage
              onVerified={(token) => {
                setSetupSessionToken(token);
                setStage("configure");
              }}
            />
          ) : (
            <ConfigureStage
              setupSessionToken={setupSessionToken ?? ""}
              onSessionExpired={() => {
                setSetupSessionToken(null);
                setStage("token");
              }}
              onInitialized={() => {
                setStage("done");
                router.replace("/sysadmin");
              }}
            />
          )}

          <motion.p variants={fadeIn} className="text-xs text-[var(--muted-foreground)]">
            Stuck? Run{" "}
            <code className="rounded bg-[var(--muted)] px-1 py-0.5 font-mono text-xs">
              docker compose logs api | grep -A1 banner
            </code>{" "}
            for the latest token banner.
          </motion.p>
        </motion.div>

        <div className="hidden lg:flex lg:items-center lg:justify-center">
          <SetupHeroGraphic stage={stage} />
        </div>
      </div>
    </main>
  );
}

// ── Step 1 — token entry ──────────────────────────────────────────────

function TokenStage({ onVerified }: { onVerified: (setupSessionToken: string) => void }) {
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
      onVerified(result.setupSessionToken);
    } catch (err) {
      if (err instanceof ApiError) {
        setError(explainError(err.error));
      } else {
        setError("Couldn't reach the server. Try again in a moment.");
      }
    }
  };

  return (
    <motion.form
      variants={fadeInUp}
      onSubmit={onSubmit}
      className="flex w-full max-w-md flex-col gap-4"
    >
      <div className="flex flex-col gap-2">
        <Label htmlFor="setup-token">Setup token</Label>
        <Input
          id="setup-token"
          value={token}
          onChange={(e) => setToken(e.target.value)}
          autoComplete="off"
          autoFocus
          spellCheck={false}
          placeholder="e.g. FoQBaDPMaTOrnwh3h-zdjpAsEi6lkcDiV2ADnyUJRSQ"
          required
        />
      </div>

      {error && <ErrorPill>{error}</ErrorPill>}

      <Button type="submit" size="lg" disabled={verify.isPending} className="w-full sm:w-auto">
        <KeyRound className="h-4 w-4" />
        {verify.isPending ? "Verifying…" : "Verify token"}
        <ArrowRight className="h-4 w-4 transition-transform group-hover:translate-x-1" />
      </Button>
    </motion.form>
  );
}

// ── Step 2 — configure ─────────────────────────────────────────────────

// Backend error codes are field-specific on the wire; the frontend used to
// render them all in a single bottom-of-form banner, which made the operator
// guess which input was wrong. This map routes each code to the input that
// owns it. Codes not in the map fall through to `_form` (the top-level pill).
const BACKEND_ERROR_TO_FIELD: Record<string, string> = {
  setup_password_too_short: "password",
  password_too_long: "password",
  setup_password_weak: "password",
  email_taken: "email",
  email_invalid: "email",
  email_too_long: "email",
  email_required: "email",
  setup_address_required: "addressLines",
  setup_institute_name_required: "instituteName",
  setup_institute_phone_required: "contactPhone",
};

function ConfigureStage({
  setupSessionToken,
  onSessionExpired,
  onInitialized,
}: {
  setupSessionToken: string;
  onSessionExpired: () => void;
  onInitialized: () => void;
}) {
  const { login } = useAuth();
  const initialize = useInitializeSystem();
  const timezones = useMemo(listTimezones, []);

  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [passwordConfirm, setPasswordConfirm] = useState("");
  const passwordCaps = useCapsLock();
  const passwordConfirmCaps = useCapsLock();
  const [instituteName, setInstituteName] = useState("");
  const [addressLines, setAddressLines] = useState<string[]>([""]);
  const [contactPhone, setContactPhone] = useState("");
  const [contactEmail, setContactEmail] = useState("");
  const [appTimezone, setAppTimezone] = useState(DEFAULT_TZ);
  const [exportTimezone, setExportTimezone] = useState(DEFAULT_TZ);
  const [masterConsentVersion, setMasterConsentVersion] = useState("v1");
  // Per-field errors. `_form` is reserved for non-field-specific messages
  // (network failure, session expired). Cleared on every onSubmit so a
  // resubmit walks the rules from a clean slate.
  const [errors, setErrors] = useState<Record<string, string>>({});

  const onSubmit = async (e: FormEvent) => {
    e.preventDefault();

    // Validation gate: walk every field, collect every error, apply them
    // in one pass. If anything is wrong, no API call fires.
    const next: Record<string, string> = {};

    // The server derives the sys-admin's username from this (D23).
    const emailErr = emailError(email);
    if (emailErr) next.email = emailErr;

    // Credentials are validated, never repaired — see lib/credentials.ts.
    // What the operator types is exactly what gets stored and exactly what
    // they will type at login.
    if (!password) {
      next.password = "Password is required.";
    } else {
      const err = newPasswordError(password);
      if (err) next.password = err;
    }

    if (!passwordConfirm) next.passwordConfirm = "Confirm your password.";
    else if (password && password !== passwordConfirm)
      next.passwordConfirm = "Passwords don't match.";

    if (!instituteName.trim()) next.instituteName = "Institute name is required.";

    const lines = addressLines.map((s) => s.trim()).filter(Boolean);
    if (lines.length === 0) next.addressLines = "Provide at least one address line.";

    if (!contactPhone.trim()) next.contactPhone = "Contact phone is required.";
    if (!contactEmail.trim()) next.contactEmail = "Contact email is required.";

    setErrors(next);
    if (Object.keys(next).length > 0) return;

    try {
      const result = await initialize.mutateAsync({
        body: {
          // The password goes verbatim; the server trims and lowercases the
          // email, which isn't a credential.
          sysAdmin: { email: email.trim(), password },
          instituteIdentity: {
            name: instituteName.trim(),
            addressLines: lines,
            contactPhone: contactPhone.trim(),
            contactEmail: contactEmail.trim(),
          },
          appTimezone: appTimezone.trim(),
          exportTimezone: exportTimezone.trim(),
          masterConsentVersion: masterConsentVersion.trim(),
        },
        setupSessionToken,
      });
      login({ username: result.username, role: result.role, expiresAt: result.expiresAt });
      onInitialized();
    } catch (err) {
      if (err instanceof ApiError) {
        if (err.error === "setup_session_invalid") {
          // The bearer JWT expired or got dropped from React state (e.g.,
          // F5 mid-form). Bounce back to stage 1 so the operator mints a
          // fresh one. The setup flow no longer uses CSRF, so csrf_failed
          // can't happen here.
          setErrors({ _form: explainError(err.error) });
          setTimeout(onSessionExpired, 1200);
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
      {/* Sys-admin account */}
      <FieldGroup title="Sys-admin account">
        <Field label="Email" htmlFor="sa-email" error={errors.email}>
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
        <Field
          label="Password"
          htmlFor="sa-pw"
          hint={`${PASSWORD_LENGTH_HINT}. Avoid words like 'admin'.`}
          error={errors.password ?? passwordError(password) ?? undefined}
        >
          <Input
            id="sa-pw"
            type="password"
            value={password}
            onChange={(e) => setPassword(e.target.value)}
            autoComplete="new-password"
            {...passwordCaps.capsLockProps}
          />
          <CapsLockHint id={passwordCaps.hintId} show={passwordCaps.capsLockOn} />
        </Field>
        <Field label="Confirm password" htmlFor="sa-pw2" error={errors.passwordConfirm}>
          <Input
            id="sa-pw2"
            type="password"
            value={passwordConfirm}
            onChange={(e) => setPasswordConfirm(e.target.value)}
            autoComplete="new-password"
            {...passwordConfirmCaps.capsLockProps}
          />
          <CapsLockHint id={passwordConfirmCaps.hintId} show={passwordConfirmCaps.capsLockOn} />
        </Field>
      </FieldGroup>

      {/* Institute identity */}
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

      {/* Defaults */}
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

      <Button type="submit" size="lg" disabled={initialize.isPending} className="w-full sm:w-auto">
        <ServerCog className="h-4 w-4" />
        {initialize.isPending ? "Initializing…" : "Initialize system"}
        <ArrowRight className="h-4 w-4 transition-transform group-hover:translate-x-1" />
      </Button>
    </motion.form>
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

function SetupHeroGraphic({ stage }: { stage: Stage }) {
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
            {stage === "token" ? (
              <KeyRound className="h-10 w-10 text-white" />
            ) : (
              <ServerCog className="h-10 w-10 text-white" />
            )}
          </div>
          <div>
            <p className="text-section-heading">
              {stage === "token" ? "Bring the token" : "Seal the system"}
            </p>
            <p className="mt-2 text-sm text-[var(--muted-foreground)]">
              {stage === "token"
                ? "Single-use, printed in the api container logs."
                : "One transaction, then the system is live."}
            </p>
          </div>
        </motion.div>
      </div>
    </div>
  );
}
