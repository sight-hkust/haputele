"use client";

// Signing in with an institution (docs/ory-auth-migration.md §9.3, §9.4, #262).
// Kratos's login flow lists one `oidc` button per configured provider; the
// login page doesn't show them. It shows the institution the typed email
// belongs to instead ("Continue with Dev Clinic"), found by the API from the
// email's domain, and a list of institutions to choose from when the email
// finds none. Choosing one submits the flow with `method=oidc` and the
// institution's provider, through the same SDK call as the password, so Kratos's
// 422 sends the browser on to the institution's sign-in page.

import { useCallback, useEffect, useId, useState } from "react";
import type { UiContainer } from "@ory/client-fetch";
import { motion } from "framer-motion";
import { Building2, ChevronRight, Loader2 } from "lucide-react";

import { OrDivider } from "@/components/ory/flow-form";
import { Button } from "@/components/primitives/button";
import { Input, Label } from "@/components/primitives/input";
import { explainError } from "@/lib/error-codes";
import { fadeIn } from "@/lib/motion";
import { useSsoDiscovery, useSsoInstitutions } from "@/lib/use-api";

/** The providers a login flow offers: its `oidc` buttons' values. None while SSO is off. */
export function oidcProviders(ui: UiContainer): ReadonlySet<string> {
  const providers = new Set<string>();
  for (const node of ui.nodes) {
    const attrs = node.attributes as { name?: unknown; value?: unknown };
    if (node.group === "oidc" && attrs.name === "provider" && typeof attrs.value === "string") {
      providers.add(attrs.value);
    }
  }
  return providers;
}

/** Near enough to an email to ask about its domain; the API checks it properly. */
export function looksLikeEmail(value: string): boolean {
  return /^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(value.trim());
}

// A pause in typing this long counts as done; leaving the field does at once.
const SETTLE_MS = 500;

/**
 * The email typed into a login form (FlowForm's `identifier`), settled: after a
 * pause in typing, or as soon as the field loses focus. Pass `onFieldChange`
 * to FlowForm.
 */
export function useSettledEmail(initial: string) {
  const [typed, setTyped] = useState(initial);
  const [settled, setSettled] = useState(initial);
  useEffect(() => {
    const timer = setTimeout(() => setSettled(typed), SETTLE_MS);
    return () => clearTimeout(timer);
  }, [typed]);
  const onFieldChange = useCallback((name: string, value: string, done: boolean) => {
    if (name !== "identifier") return;
    setTyped(value);
    if (done) setSettled(value);
  }, []);
  return { email: settled.trim(), onFieldChange };
}

// After the callback refused a password because the institution requires its
// own sign-in (/login?error=sso_required&institution=<slug>), the next login
// form offers that institution at once, before any email is typed. Held across
// the trip through the API and Hydra; good for one form, for a few minutes.
const REMEMBERED_KEY = "haputele.sign-in-institution";
const REMEMBER_MS = 10 * 60_000;

export function rememberInstitution(slug: string): void {
  try {
    sessionStorage.setItem(REMEMBERED_KEY, JSON.stringify({ slug, at: Date.now() }));
  } catch {
    // Storage blocked: the email still finds the institution.
  }
}

function rememberedInstitution(): string | null {
  try {
    const parsed: unknown = JSON.parse(sessionStorage.getItem(REMEMBERED_KEY) ?? "null");
    if (typeof parsed !== "object" || parsed === null) return null;
    const { slug, at } = parsed as { slug?: unknown; at?: unknown };
    if (typeof slug !== "string" || typeof at !== "number") return null;
    return Date.now() - at < REMEMBER_MS ? slug : null;
  } catch {
    return null;
  }
}

/**
 * The institution `rememberInstitution` left, read once and then forgotten in
 * storage. Call it where it outlives the form's remounts (KratosLogin), so a
 * wrong password doesn't lose it.
 */
export function useRememberedInstitution(): string | null {
  const [slug] = useState(rememberedInstitution);
  useEffect(() => {
    try {
      sessionStorage.removeItem(REMEMBERED_KEY);
    } catch {
      // Storage blocked: nothing was remembered.
    }
  }, []);
  return slug;
}

/**
 * Under the login form: "Continue with <institution>" once the email's domain
 * finds one, or a quiet link to a searchable list of institutions. Renders
 * nothing useful unless the flow offers providers, so render it only then.
 */
export function InstitutionSignIn({
  providers,
  email,
  preselect,
  pending,
  onContinue,
}: {
  /** The providers this login flow offers (`oidcProviders`). */
  providers: ReadonlySet<string>;
  /** The settled email (`useSettledEmail`). */
  email: string;
  /** An institution's slug to offer before any email finds one. */
  preselect: string | null;
  /** The provider being submitted, if any. */
  pending: string | null;
  /**
   * Submit the flow with this provider. `loginHint` is the email, when it was
   * the email that found the institution: the institution's sign-in page can
   * fill it in.
   */
  onContinue: (providerId: string, loginHint?: string) => void;
}) {
  const [listOpen, setListOpen] = useState(false);
  const typedEmail = looksLikeEmail(email) ? email : null;
  const discovery = useSsoDiscovery(typedEmail);
  const list = useSsoInstitutions({ enabled: listOpen || preselect !== null });

  const found = discovery.data;
  const discovered =
    typedEmail && found?.institution && found.providerId && providers.has(found.providerId)
      ? { name: found.institution.name, providerId: found.providerId, loginHint: typedEmail }
      : null;
  const preselected = preselect
    ? list.data?.find((i) => i.slug === preselect && providers.has(i.providerId))
    : undefined;
  const chosen = discovered ?? (preselected ? { ...preselected, loginHint: undefined } : null);

  if (chosen) {
    return (
      <motion.div
        key={chosen.providerId}
        initial="hidden"
        animate="visible"
        variants={fadeIn}
        className="flex flex-col gap-4"
      >
        <OrDivider />
        <Button
          variant="secondary"
          size="lg"
          disabled={pending !== null}
          onClick={() => onContinue(chosen.providerId, chosen.loginHint)}
          className="w-full sm:w-fit"
        >
          {pending === chosen.providerId ? (
            <Loader2 className="h-4 w-4 animate-spin" aria-hidden />
          ) : (
            <Building2 className="h-4 w-4" aria-hidden />
          )}
          Continue with {chosen.name}
        </Button>
      </motion.div>
    );
  }

  if (!listOpen) {
    return (
      <button
        type="button"
        aria-expanded={false}
        onClick={() => setListOpen(true)}
        className="self-start text-sm font-medium text-[var(--muted-foreground)] underline decoration-[var(--border)] underline-offset-4 transition-colors hover:text-[var(--foreground)] hover:decoration-[var(--accent)]"
      >
        Sign in with your institution
      </button>
    );
  }

  return (
    <InstitutionList
      institutions={list.data?.filter((i) => providers.has(i.providerId))}
      failed={list.isError}
      pending={pending}
      onClose={() => setListOpen(false)}
      onChoose={(providerId) => onContinue(providerId)}
    />
  );
}

function InstitutionList({
  institutions,
  failed,
  pending,
  onClose,
  onChoose,
}: {
  /** Undefined while loading. */
  institutions: { name: string; slug: string; providerId: string }[] | undefined;
  failed: boolean;
  pending: string | null;
  onClose: () => void;
  onChoose: (providerId: string) => void;
}) {
  const headingId = useId();
  const searchId = useId();
  const [query, setQuery] = useState("");
  const needle = query.trim().toLowerCase();
  const matches = institutions?.filter((i) => i.name.toLowerCase().includes(needle)) ?? [];

  return (
    <motion.section
      initial="hidden"
      animate="visible"
      variants={fadeIn}
      aria-labelledby={headingId}
      className="flex flex-col gap-3 rounded-xl border border-[var(--border)] p-4"
    >
      <div className="flex items-baseline justify-between gap-3">
        <h2 id={headingId} className="text-sm font-medium text-[var(--foreground)]">
          Sign in with your institution
        </h2>
        <button
          type="button"
          onClick={onClose}
          className="text-sm text-[var(--muted-foreground)] underline decoration-[var(--border)] underline-offset-4 transition-colors hover:text-[var(--foreground)]"
        >
          Close
        </button>
      </div>
      <div className="flex flex-col gap-2">
        <Label htmlFor={searchId}>Institution name</Label>
        <Input
          id={searchId}
          type="search"
          value={query}
          onChange={(event) => setQuery(event.target.value)}
          placeholder="Start typing to search"
          // The person just asked for this list.
          autoFocus
        />
      </div>
      {failed ? (
        <p className="text-sm text-rose-700">{explainError("sso_institutions_unavailable")}</p>
      ) : institutions === undefined ? (
        <p role="status" className="text-sm text-[var(--muted-foreground)]">
          Loading…
        </p>
      ) : matches.length === 0 ? (
        <p role="status" className="text-sm text-[var(--muted-foreground)]">
          {institutions.length === 0
            ? "No institution offers sign-in here yet. Sign in with your email and password."
            : "No institution matches that name."}
        </p>
      ) : (
        <ul aria-labelledby={headingId} className="-mx-2 flex max-h-64 flex-col overflow-y-auto">
          {matches.map((institution) => (
            <li key={institution.slug}>
              <button
                type="button"
                disabled={pending !== null}
                onClick={() => onChoose(institution.providerId)}
                className="group flex w-full items-center gap-3 rounded-lg px-2 py-2.5 text-left text-clinical-value text-[var(--foreground)] transition-colors hover:bg-[var(--muted)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--ring)] disabled:opacity-50"
              >
                {pending === institution.providerId ? (
                  <Loader2
                    className="h-4 w-4 shrink-0 animate-spin text-[var(--muted-foreground)]"
                    aria-hidden
                  />
                ) : (
                  <Building2
                    className="h-4 w-4 shrink-0 text-[var(--muted-foreground)]"
                    aria-hidden
                  />
                )}
                <span className="flex-1">{institution.name}</span>
                <ChevronRight
                  className="h-4 w-4 shrink-0 text-[var(--muted-foreground)] transition-transform group-hover:translate-x-0.5"
                  aria-hidden
                />
              </button>
            </li>
          ))}
        </ul>
      )}
    </motion.section>
  );
}
