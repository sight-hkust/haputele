"use client";

// Linking an institution account from Account security (docs/ory-auth-migration.md
// §9.3, #263). Kratos's settings flow lists an `oidc` button for every provider
// it has: `link=<id>`, or `unlink=<id>` once linked. Account security offers only
// the account's own institution's, named as the app names the institution, and
// submits the flow with `method=oidc` itself. Linking leaves for the institution's
// sign-in page and comes back to /settings; unlinking answers at once.

import { useId } from "react";
import type { UiContainer } from "@ory/client-fetch";
import { ArrowRight, Building2, Loader2 } from "lucide-react";

import { Button } from "@/components/primitives/button";
import type { KratosSessionInstitution } from "@/types/api";

/** One of the flow's `oidc` buttons: link a provider, or unlink it. */
export type InstitutionNode = { action: "link" | "unlink"; provider: string };

/** The flow's link and unlink buttons for the institution's providers, in its order. */
export function institutionNodes(ui: UiContainer, providerIds: string[]): InstitutionNode[] {
  const found: InstitutionNode[] = [];
  for (const node of ui.nodes) {
    const attrs = node.attributes as { name?: unknown; value?: unknown };
    if (node.group !== "oidc" || typeof attrs.value !== "string") continue;
    if (attrs.name !== "link" && attrs.name !== "unlink") continue;
    if (providerIds.includes(attrs.value))
      found.push({ action: attrs.name, provider: attrs.value });
  }
  return found.sort((a, b) => providerIds.indexOf(a.provider) - providerIds.indexOf(b.provider));
}

/** Whether the flow offers any provider at all: without, SSO is off here. */
export function hasOidcNodes(ui: UiContainer): boolean {
  return ui.nodes.some((node) => node.group === "oidc");
}

/**
 * What a link or unlink that just succeeded (`oidcDone`, which the page works
 * out) did: the institution's buttons then offer to undo it.
 */
export function institutionResult(
  oidcDone: boolean,
  nodes: InstitutionNode[],
): "linked" | "unlinked" | null {
  if (!oidcDone || nodes.length === 0) return null;
  if (nodes.some((node) => node.action === "unlink")) return "linked";
  return "unlinked";
}

/**
 * The account's institution, linked or not, on Account security. Shown only when
 * the settings flow offers one of its providers.
 */
export function InstitutionLink({
  institution,
  nodes,
  signedIn,
  pending,
  onSubmit,
  onContinue,
  leaving,
}: {
  institution: KratosSessionInstitution;
  /** `institutionNodes` for it: not empty. */
  nodes: InstitutionNode[];
  /** This browser has the person's app session: no need to sign in now. */
  signedIn: boolean;
  /** The flow submission running, if any (`<action>:<provider>` for one of these). */
  pending: string | null;
  onSubmit: (node: InstitutionNode) => void;
  /** Sign in with the institution: there's no app session yet. */
  onContinue: () => void;
  /** `onContinue` is on its way. */
  leaving: boolean;
}) {
  const headingId = useId();
  const { name, ssoRequired } = institution;
  const unlinks = nodes.filter((node) => node.action === "unlink");
  const linked = unlinks.length > 0;
  const link = linked ? undefined : nodes.find((node) => node.action === "link");
  const busy = pending !== null || leaving;

  let copy: string;
  if (!linked) {
    copy = ssoRequired
      ? `${name} asks you to sign in with your ${name} account. Link it here first.`
      : `Link your ${name} account to sign in with it instead of your password.`;
  } else if (!signedIn) {
    copy = `Your ${name} account is linked. Sign in with it now.`;
  } else {
    copy = ssoRequired
      ? `Sign in with “Continue with ${name}”. If your ${name} account changes, ask your administrator.`
      : `You can sign in with “Continue with ${name}”.`;
  }

  return (
    <section aria-labelledby={headingId} className="flex flex-col gap-3">
      <div className="flex items-center gap-2">
        <Building2 className="h-4 w-4 shrink-0 text-[var(--muted-foreground)]" aria-hidden />
        <h2 id={headingId} className="text-sm font-medium text-[var(--foreground)]">
          {name}
        </h2>
        {linked && (
          <span className="inline-flex items-center gap-1.5 rounded-full border border-emerald-200 bg-emerald-50 px-2.5 py-0.5 text-xs font-medium text-emerald-700">
            <span className="h-1.5 w-1.5 rounded-full bg-emerald-500" aria-hidden />
            Linked
          </span>
        )}
      </div>
      <p className="text-sm text-[var(--muted-foreground)]">{copy}</p>
      {(link || !signedIn || (linked && !ssoRequired)) && (
        <div className="flex flex-col gap-3 sm:flex-row sm:items-center">
          {link && (
            <Button
              type="button"
              variant={ssoRequired ? "primary" : "secondary"}
              size={ssoRequired ? "lg" : "md"}
              disabled={busy}
              onClick={() => onSubmit(link)}
              className="w-full sm:w-auto"
            >
              {pending === nodeKey(link) && (
                <Loader2 className="h-4 w-4 animate-spin" aria-hidden />
              )}
              Link {name}
            </Button>
          )}
          {linked && !signedIn && (
            <Button
              type="button"
              size="lg"
              disabled={busy}
              onClick={onContinue}
              className="w-full sm:w-auto"
            >
              {leaving && <Loader2 className="h-4 w-4 animate-spin" aria-hidden />}
              Continue with {name}
              {!leaving && <ArrowRight className="h-4 w-4" aria-hidden />}
            </Button>
          )}
          {/* Not where the institution requires its sign-in: an admin resets it there. */}
          {!ssoRequired &&
            unlinks.map((node) => (
              <Button
                key={nodeKey(node)}
                type="button"
                variant="secondary"
                size="md"
                disabled={busy}
                onClick={() => onSubmit(node)}
                className="w-full sm:w-auto"
              >
                {pending === nodeKey(node) && (
                  <Loader2 className="h-4 w-4 animate-spin" aria-hidden />
                )}
                Unlink {name}
              </Button>
            ))}
        </div>
      )}
    </section>
  );
}

/** How `pending` names a node's submission. */
export function nodeKey(node: InstitutionNode): string {
  return `${node.action}:${node.provider}`;
}
