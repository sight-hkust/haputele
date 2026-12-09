import { AlertTriangle, Info } from "lucide-react";
import { cn } from "@/lib/cn";
import {
  PLACEHOLDER_EMAIL_DOMAIN,
  isPlaceholderEmail,
  isPublicProviderEmail,
} from "@/lib/login-email";

/**
 * The hint under a login-email input (docs/ory-auth-migration.md §3.2).
 *
 *  - On a public provider: a warning to check the address, because whoever
 *    owns it can reset the account's password.
 *  - On the placeholder domain: what that means for the person.
 *  - Otherwise: how to give someone with no mailbox an account.
 *
 * `quiet` drops the last one, for forms with many email inputs that state
 * it once instead.
 *
 * role="status" because the text changes as the admin types, and the change
 * is a heads-up, not a failure.
 */
export function EmailHint({
  email,
  quiet = false,
  className,
}: {
  email: string;
  quiet?: boolean;
  className?: string;
}) {
  if (isPublicProviderEmail(email)) {
    return (
      <p
        role="status"
        className={cn("flex items-start gap-1.5 text-xs font-medium text-amber-700", className)}
      >
        <AlertTriangle className="mt-px h-3.5 w-3.5 shrink-0" aria-hidden />
        That&rsquo;s a public email provider. Check the address with them: whoever owns it can reset
        this account&rsquo;s password.
      </p>
    );
  }
  if (quiet && !isPlaceholderEmail(email)) return null;
  return (
    <p
      role="status"
      className={cn("flex items-start gap-1.5 text-xs text-[var(--muted-foreground)]", className)}
    >
      <Info className="mt-px h-3.5 w-3.5 shrink-0" aria-hidden />
      {isPlaceholderEmail(email) ? (
        <>
          Placeholder address: nothing is ever sent here, so give them their sign-in details in
          person.
        </>
      ) : (
        <>
          No mailbox? Use a placeholder such as name@{PLACEHOLDER_EMAIL_DOMAIN}. Nothing is ever
          sent there.
        </>
      )}
    </p>
  );
}
