// Passing a setup code from the page that received it to /recovery, in the
// same tab (#220). Doctor onboarding gets the doctor's code back from its
// submit; rather than make them copy it across, it stashes the code here
// under its flow id and /recovery fills it in. sessionStorage is per tab
// and gone when the tab closes; the code works once and expires anyway.
// Never put it in the URL: links end up in history and referrers.

const key = (flowId: string) => `haputele.setup-code.${flowId}`;

export function stashSetupCode(flowId: string, code: string): void {
  try {
    sessionStorage.setItem(key(flowId), code);
  } catch {
    // Storage blocked: the page shows the code to type instead.
  }
}

export function stashedSetupCode(flowId: string): string | null {
  try {
    return sessionStorage.getItem(key(flowId));
  } catch {
    return null;
  }
}

/** The flow id in a setup code's `/recovery?flow=…` link. */
export function flowIdOf(link: string): string | null {
  return new URL(link, "http://local").searchParams.get("flow");
}
