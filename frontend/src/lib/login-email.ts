// Login emails (docs/ory-auth-migration.md §3.2). Every account has one, and
// it is what the person signs in with once #224 lands; the username is
// derived from it on the server (D23) and never typed.
//
// The server is authoritative: backend/app/services/credentials.py
// (validate_new_email) lowercases, trims and validates. This module only
// catches the obvious mistakes before a round-trip, and supplies the two
// hints the plan asks every account form to show.

import { explainError } from "@/lib/error-codes";

/**
 * Mirrors the default of PLACEHOLDER_EMAIL_DOMAIN in backend/app/config.py
 * (D24). `.local` can't receive mail, so staff with no mailbox get an address
 * here and are given their sign-in details in person.
 */
export const PLACEHOLDER_EMAIL_DOMAIN = "haputele.local";

/** Mirrors MAX_EMAIL_LEN in backend/app/services/credentials.py. */
export const MAX_EMAIL_LEN = 320;

// Addresses anyone can register. A mistyped or invented one here belongs to a
// stranger, who can then reset the account's password (§3.2, "Risk of
// unverified emails").
const PUBLIC_PROVIDERS = new Set([
  "aol.com",
  "gmail.com",
  "gmx.com",
  "gmx.net",
  "googlemail.com",
  "icloud.com",
  "mac.com",
  "mail.com",
  "me.com",
  "msn.com",
  "proton.me",
  "protonmail.com",
  "yandex.com",
  "ymail.com",
  "zoho.com",
]);
// Regional variants: yahoo.co.uk, hotmail.fr, outlook.in and so on.
const PUBLIC_PROVIDER_FAMILIES = /^(yahoo|hotmail|outlook|live)\.[a-z.]+$/;

function domainOf(email: string): string | null {
  const at = email.lastIndexOf("@");
  return at < 0
    ? null
    : email
        .slice(at + 1)
        .trim()
        .toLowerCase();
}

export function isPlaceholderEmail(email: string): boolean {
  return domainOf(email) === PLACEHOLDER_EMAIL_DOMAIN;
}

export function isPublicProviderEmail(email: string): boolean {
  const domain = domainOf(email);
  return domain !== null && (PUBLIC_PROVIDERS.has(domain) || PUBLIC_PROVIDER_FAMILIES.test(domain));
}

/**
 * Submit-time check for an email being set, or null when it's fine. A shape
 * check only: the server's validator decides, and its `email_invalid` comes
 * back through explainError like any other code.
 */
export function emailError(value: string): string | null {
  const email = value.trim();
  if (!email) return explainError("email_required");
  if (email.length > MAX_EMAIL_LEN) return explainError("email_too_long");
  if (!/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(email)) return explainError("email_invalid");
  return null;
}
