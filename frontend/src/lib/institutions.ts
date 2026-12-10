// Institutions (#261, docs/ory-auth-migration.md §9.4): organisations whose
// staff may sign in with their own institution account. The server is
// authoritative (backend/app/services/institutions.py); this module mirrors
// just enough of it for the forms to show what will happen before saving.

import type { ApiError } from "@/lib/api";
import { explainError } from "@/lib/error-codes";
import type {
  Institution,
  InstitutionReadiness,
  InstitutionSignInState,
  KratosProviderStatus,
} from "@/types/api";

/** What the server stores for a typed domain, near enough: trimmed,
 *  lowercased, without a leading "@". */
export function normalizeDomain(value: string): string {
  return value.trim().toLowerCase().replace(/^@/, "");
}

/** The institution a new account with this email joins unless its creator
 *  picks another: the one whose domains include the email's. Exact domains
 *  only, as on the server. */
export function institutionForEmail(
  institutions: readonly Institution[] | undefined,
  email: string,
): Institution | null {
  const at = email.lastIndexOf("@");
  if (!institutions || at < 0) return null;
  const domain = normalizeDomain(email.slice(at + 1));
  return institutions.find((i) => i.emailDomains.includes(domain)) ?? null;
}

export const PROVIDER_STATUS_LABEL: Record<KratosProviderStatus, string> = {
  configured: "Set up on the server",
  not_configured: "Not on the server yet",
  unknown: "Couldn't check",
};

// A person's institution sign-in (#273), as their panel shows it.
export const SIGN_IN_STATE_LABEL: Record<InstitutionSignInState, string> = {
  linked: "Linked",
  not_linked: "Not linked yet",
  needs_reset: "Needs a reset",
  unknown: "Couldn't check",
  not_set_up: "Not set up yet",
};

/** How many of an institution's people have linked their institution
 *  account (#273), in short sentences, for the sys-admin about to require
 *  it: "12 of 15 linked. 3 will need to link before they can sign in." */
export function readinessText(r: InstitutionReadiness, name: string): string[] {
  // Those who can't sign in either way (disabled, or not set up yet) don't
  // hold up the requirement, but are mentioned.
  const notCounted =
    r.notCounted > 0
      ? `Not counted: ${r.notCounted} who ${r.notCounted === 1 ? "hasn't" : "haven't"} set up their account yet or ${r.notCounted === 1 ? "is" : "are"} disabled.`
      : null;
  if (r.people === 0)
    return notCounted
      ? [`Nobody at ${name} can sign in yet.`, notCounted]
      : [`Nobody belongs to ${name} yet.`];
  const lines = [`${r.linked} of ${r.people} linked.`];
  if (r.linked === r.people) lines.push(`Everyone can sign in with ${name}.`);
  if (r.notLinked > 0) lines.push(`${r.notLinked} will need to link before they can sign in.`);
  if (r.needsReset > 0)
    lines.push(
      `${r.needsReset} ${r.needsReset === 1 ? "needs" : "need"} their institution sign-in reset before they can sign in.`,
    );
  if (r.unknown > 0) lines.push(`Couldn't check ${r.unknown} right now.`);
  if (r.checked < r.people) lines.push(`Only the first ${r.checked} were checked.`);
  if (notCounted) lines.push(notCounted);
  return lines;
}

/** An institution error in words, naming the domain, provider or other
 *  institution the server's answer names. */
export function institutionErrorText(error: ApiError): string {
  const detail = error.detail ?? {};
  const text = (key: string) => (typeof detail[key] === "string" ? (detail[key] as string) : null);
  const domain = text("domain");
  const provider = text("provider");
  const other = text("institution");
  switch (error.error) {
    case "institution_domain_taken":
      if (domain && other) return `${domain} already belongs to ${other}.`;
      break;
    case "institution_provider_taken":
      if (provider && other) return `The sign-in provider ${provider} already belongs to ${other}.`;
      break;
    case "institution_domain_invalid":
      if (domain) return `“${domain}” isn’t an email domain. Use one like clinic.lk.`;
      break;
    case "institution_provider_invalid":
      if (provider)
        return `“${provider}” isn’t a provider ID. Use lowercase letters and numbers, with hyphens between them, as in the server’s settings.`;
      break;
    case "institution_in_use": {
      const accounts = typeof detail.accounts === "number" ? detail.accounts : null;
      if (accounts)
        return `${accounts === 1 ? "1 account still belongs" : `${accounts} accounts still belong`} to this institution, so it can’t be deleted. Move ${accounts === 1 ? "it" : "them"} to another institution, or to none, first.`;
      break;
    }
  }
  return explainError(error.error);
}
