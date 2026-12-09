"use client";

import { useState } from "react";
import { CheckCircle2 } from "lucide-react";

import { Button } from "@/components/primitives/button";
import { ErrorBanner } from "@/components/primitives/error-banner";
import { Input, Label } from "@/components/primitives/input";
import { CapsLockHint } from "@/components/primitives/caps-lock-hint";
import { EmailHint } from "@/components/primitives/email-hint";
import { newPasswordError, passwordError } from "@/lib/credentials";
import { emailError } from "@/lib/login-email";
import { useCapsLock } from "@/lib/use-caps-lock";
import { explainError } from "@/lib/error-codes";
import { useResetAccountPassword, useUpdateAccount } from "@/lib/use-api";

// The slice of an account these editable sections need. Both the roster
// entry and the /sysadmin/me payload are structurally compatible.
type ProfileTarget = {
  username: string;
  email?: string | null;
  fullName: string | null;
  contact: string | null;
};

// Editable login email, display name and contact. `onSaved` fires after a
// successful save (used by the self-account view to refresh /sysadmin/me);
// `self` only tweaks the copy.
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
  const [email, setEmail] = useState(account.email ?? "");
  const [fullName, setFullName] = useState(account.fullName ?? "");
  const [contact, setContact] = useState(account.contact ?? "");
  const [emailErr, setEmailErr] = useState<string | null>(null);
  // Compared trimmed and lowercased, as the server stores it, so retyping
  // the same address in capitals isn't an edit.
  const emailChanged = email.trim().toLowerCase() !== (account.email ?? "");
  const dirty =
    emailChanged || fullName !== (account.fullName ?? "") || contact !== (account.contact ?? "");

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
      {update.error ? <ErrorBanner>{explainError(update.error.error)}</ErrorBanner> : null}
      <div>
        <Button onClick={save} disabled={!dirty || update.isPending}>
          {update.isPending ? "Saving…" : "Save changes"}
        </Button>
      </div>
    </Section>
  );
}

// Set/change a password. `self` only tweaks the copy.
export function PasswordSection({ username, self = false }: { username: string; self?: boolean }) {
  const resetPw = useResetAccountPassword();
  const [password, setPassword] = useState("");
  const passwordCaps = useCapsLock();
  const confirmCaps = useCapsLock();
  const [confirm, setConfirm] = useState("");
  const [pwError, setPwError] = useState<string | null>(null);
  const [pwDone, setPwDone] = useState(false);

  const submit = (e: React.FormEvent) => {
    e.preventDefault();
    setPwError(null);
    setPwDone(false);
    // Rejected, never repaired — see lib/credentials.ts.
    const pwErr = newPasswordError(password);
    if (pwErr) return setPwError(pwErr);
    if (password !== confirm) return setPwError("Passwords do not match.");
    resetPw.mutate(
      { username, password },
      {
        onSuccess: () => {
          setPassword("");
          setConfirm("");
          setPwDone(true);
        },
      },
    );
  };

  return (
    <Section title="Password">
      <form onSubmit={submit} className="flex flex-col gap-3">
        <p className="text-sm text-[var(--muted-foreground)]">
          {self
            ? "Change your own password. You'll keep your current session."
            : "Set a new password and share it with them directly — they can sign in with it immediately."}
        </p>
        <Field label="New password" error={passwordError(password) ?? undefined}>
          <Input
            type="password"
            value={password}
            onChange={(e) => setPassword(e.target.value)}
            autoComplete="new-password"
            {...passwordCaps.capsLockProps}
          />
          <CapsLockHint id={passwordCaps.hintId} show={passwordCaps.capsLockOn} />
        </Field>
        <Field label="Confirm password">
          <Input
            type="password"
            value={confirm}
            onChange={(e) => setConfirm(e.target.value)}
            autoComplete="new-password"
            {...confirmCaps.capsLockProps}
          />
          <CapsLockHint id={confirmCaps.hintId} show={confirmCaps.capsLockOn} />
        </Field>
        {pwError ? <ErrorBanner>{pwError}</ErrorBanner> : null}
        {resetPw.error ? <ErrorBanner>{explainError(resetPw.error.error)}</ErrorBanner> : null}
        <div className="flex items-center gap-3">
          <Button type="submit" variant="secondary" disabled={resetPw.isPending || !password}>
            {resetPw.isPending ? "Saving…" : self ? "Change password" : "Set new password"}
          </Button>
          {pwDone ? (
            <span className="inline-flex items-center gap-1.5 text-xs font-medium text-emerald-700">
              <CheckCircle2 className="h-3.5 w-3.5" />
              Updated
            </span>
          ) : null}
        </div>
      </form>
    </Section>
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
