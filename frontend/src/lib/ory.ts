// Ory Kratos self-service client for the browser (docs/ory-auth-migration.md
// §2.7, §3.6). Kratos owns passwords, recovery and setup codes; these screens
// only render its flows and post what the user typed straight to Kratos. No
// password ever passes through the app's own API.
import {
  Configuration,
  FrontendApi,
  ResponseError,
  type UiContainer,
  type UiText,
} from "@ory/client-fetch";
import { explainError } from "@/lib/error-codes";

/**
 * Kratos's public API, inlined into the client bundle at build time.
 *
 * Production serves it on the app's own origin under /.ory/kratos/public (Caddy,
 * §2.7), so the relative default needs no build arg and the bundle works behind
 * any hostname. Dev runs Kratos cross-origin at http://localhost:4433, whose
 * kratos.yml allows CORS with credentials for http://localhost:3000.
 */
export const KRATOS_PUBLIC_URL = (
  process.env.NEXT_PUBLIC_KRATOS_PUBLIC_URL || "/.ory/kratos/public"
).replace(/\/+$/, "");

export const kratos = new FrontendApi(
  new Configuration({
    basePath: KRATOS_PUBLIC_URL,
    // Kratos's anti-CSRF and session cookies must ride along (cross-origin in dev).
    credentials: "include",
    // Without this Kratos answers browser-flow calls with a 303 to the UI page
    // instead of JSON [verified-live, client-fetch 1.22.66].
    headers: { Accept: "application/json" },
  }),
);

/**
 * Start a Kratos browser flow by navigating to it, never by fetch (§3.6): Kratos
 * sets its anti-CSRF cookie and redirects back to our UI page with `?flow=`.
 * Resolves never; the document is being replaced.
 */
export function startBrowserFlow(flow: "recovery" | "settings"): Promise<never> {
  window.location.assign(`${KRATOS_PUBLIC_URL}/self-service/${flow}/browser`);
  return new Promise<never>(() => {});
}

/** Follow a URL Kratos handed us (`redirect_browser_to`, `continue_with`). */
export function followKratosRedirect(url: string): Promise<never> {
  window.location.assign(url);
  return new Promise<never>(() => {});
}

/**
 * End the Kratos session in this browser, then land on `returnTo`, which must be
 * in Kratos's `selfservice.allowed_return_urls`. Clinic computers are shared: a
 * recovery can't start while someone else's Kratos session is still alive.
 */
export async function signOutOfKratos(returnTo: string): Promise<never> {
  const { logout_url } = await kratos.createBrowserLogoutFlow({ returnTo });
  return followKratosRedirect(logout_url);
}

/** What a failed SDK call told us. */
export type KratosFailure = {
  /** HTTP status, or 0 when Kratos never answered with JSON (network, CORS, proxy page). */
  status: number;
  /** The parsed JSON body: a flow with validation messages, or a generic error. */
  body: unknown;
};

export async function kratosFailure(err: unknown): Promise<KratosFailure> {
  if (err instanceof ResponseError) {
    const body: unknown = await err.response
      .clone()
      .json()
      .catch(() => null);
    return { status: err.response.status, body };
  }
  return { status: 0, body: null };
}

type KratosErrorBody = {
  error?: { id?: string; reason?: string; message?: string };
  redirect_browser_to?: string;
  use_flow_id?: string;
};

function asErrorBody(body: unknown): KratosErrorBody {
  return typeof body === "object" && body !== null ? (body as KratosErrorBody) : {};
}

/** Kratos's machine-readable error id, e.g. `session_refresh_required`. */
export function kratosErrorId(body: unknown): string | undefined {
  return asErrorBody(body).error?.id;
}

/** Where Kratos wants the browser to go next (422 `browser_location_change_required`, 403 refresh). */
export function kratosRedirect(body: unknown): string | undefined {
  return asErrorBody(body).redirect_browser_to;
}

/** A replacement flow Kratos offers when one expired (410 `self_service_flow_expired`). */
export function kratosReplacementFlowId(body: unknown): string | undefined {
  return asErrorBody(body).use_flow_id;
}

/** A 400 from a submit carries the flow back, with its validation messages. */
export function isKratosFlow(body: unknown): body is { id: string; ui: UiContainer } {
  return (
    typeof body === "object" &&
    body !== null &&
    typeof (body as { id?: unknown }).id === "string" &&
    typeof (body as { ui?: unknown }).ui === "object"
  );
}

/**
 * The flow to post to. Kratos names it in `ui.action`, which isn't always the
 * flow's own id: after a successful settings change it already points at a
 * fresh flow [verified-live].
 */
export function submitFlowId(flow: { id: string; ui: UiContainer }): string {
  try {
    return new URL(flow.ui.action, "http://kratos.invalid").searchParams.get("flow") || flow.id;
  } catch {
    return flow.id;
  }
}

/** True when the flow has an input node named `name` (e.g. the resend button `email`). */
export function hasNode(ui: UiContainer, name: string): boolean {
  return ui.nodes.some(
    (node) => (node.attributes as { name?: unknown }).name === name && node.type === "input",
  );
}

/** `ui` with the empty input `name` filled in with `value`. */
export function withValue(ui: UiContainer, name: string, value: string): UiContainer {
  return {
    ...ui,
    nodes: ui.nodes.map((node) => {
      const attrs = node.attributes as { name?: unknown; value?: unknown };
      if (node.type !== "input" || attrs.name !== name || attrs.value) return node;
      return { ...node, attributes: { ...node.attributes, value } } as typeof node;
    }),
  };
}

/**
 * App copy for a Kratos UI text (a message or a label). Copy lives in
 * error-codes.ts under `kratos_<id>`; Kratos's own English is the fallback for
 * an id we haven't mapped. `{name}` placeholders are filled from the message's
 * context (e.g. `{min_length}`); if one can't be, Kratos's text is used whole.
 */
export function kratosText(text: UiText): string {
  const copy = explainError(`kratos_${text.id}`, text.text);
  const context = (text.context ?? {}) as Record<string, unknown>;
  let complete = true;
  const filled = copy.replace(/\{(\w+)\}/g, (_, key: string) => {
    const value = context[key];
    if (value === undefined || value === null) {
      complete = false;
      return "";
    }
    return String(value);
  });
  return complete ? filled : text.text;
}

/** App copy for a Kratos error id (`security_csrf_violation`…), with a fallback. */
export function kratosErrorText(id: string | undefined, fallback: string): string {
  return id ? explainError(`kratos_${id}`, fallback) : fallback;
}
