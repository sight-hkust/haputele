// Institutions (#261, docs/ory-auth-migration.md §9.4): organisations whose
// staff may sign in with their own institution account. The server is
// authoritative (backend/app/services/institutions.py); this module mirrors
// just enough of it for the forms to show what will happen before saving.

import type { ApiError } from "@/lib/api";
import { explainError } from "@/lib/error-codes";
import type { Institution, KratosProviderStatus } from "@/types/api";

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
