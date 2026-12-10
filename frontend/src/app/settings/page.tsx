"use client";

import { Suspense, useCallback, useEffect, useRef, useState } from "react";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import type { SettingsFlow, UiText, UpdateSettingsFlowBody } from "@ory/client-fetch";
import { ArrowRight, LogOut, RotateCw } from "lucide-react";

import { FlowForm, FlowMessages, Notice, type FlowFormValues } from "@/components/ory/flow-form";
import { IdentityLoading, IdentityScreen, QuietLink } from "@/components/ory/identity-screen";
import {
  InstitutionLink,
  type InstitutionNode,
  cameToLink,
  hasOidcNodes,
  institutionNodes,
  institutionResult,
  nodeKey,
  safeNextPath,
} from "@/components/ory/institution-link";
import { rememberInstitution } from "@/components/ory/institution-sign-in";
import { Button, buttonVariants } from "@/components/primitives/button";
import { ErrorBanner } from "@/components/primitives/error-banner";
import { ApiError } from "@/lib/api";
import { ROLE_HOMES, endAppSession, useAuth } from "@/lib/auth";
import { explainError } from "@/lib/error-codes";
import {
  followKratosRedirect,
  isKratosFlow,
  kratos,
  kratosErrorId,
  kratosErrorText,
  kratosFailure,
  kratosRedirect,
  endKratosSession,
  submitFlowId,
  submitFailureMessage,
} from "@/lib/ory";
import { useKratosSessionInstitution } from "@/lib/use-api";

// Kratos's settings page (kratos.yml `flows.settings.ui_url`): "Account
// security". It changes the password, and links or unlinks the account's
// institution account (§9.3, #263): Kratos's flow offers every SSO provider it
// has, and the page offers only the institution's, which the API names from
// this browser's Kratos session (GET /auth/kratos/institution). Kratos says
// "saved" for all three, so the page remembers which it submitted. Ways in:
//   - /settings?flow=… : Kratos sent the browser here, usually straight after a
//     setup or recovery code, or back from linking at the institution. Fetch
//     the flow by id.
//   - /settings        : the topbar link. Create a flow with an AJAX call rather
//     than a navigation: settings needs a session, so the "valid session
//     detected" trap of §3.6 can't happen, and a signed-out visitor gets a 401
//     here and a "Sign in" button rather than a bare redirect.
//   - /settings?link=<slug>&next=… : back from the Kratos sign-in /login's "Link
//     your account" starts after the callback's `sso_link_needed`. As /settings,
//     and the link starts at once; `next` is kept with the flow (`leaveWith`)
//     for "Continue with <name>". If Kratos offers none of the institution's
//     providers, the page says nothing can be linked right now.
// Kratos enforces privileged_session_max_age (5 minutes): a password change, a
// link or an unlink on an older session gets 403 session_refresh_required, with
// Kratos's refresh login to follow. /login renders it ("Confirm it's you") and
// Kratos comes back here afterwards.

type State =
  | { kind: "loading" }
  | {
      kind: "flow";
      flow: SettingsFlow;
      version: number;
      notice?: UiText;
      // Reached with a setup or recovery code (Kratos's 1060001 on the flow).
      // The browser may still hold someone else's app session (shared clinic
      // computers), so don't offer "Back to your dashboard": it would be theirs.
      viaCode: boolean;
      // What this page last submitted, once Kratos answered with this flow.
      submitted?: Submitted;
    }
  | { kind: "signed-out" }
  | { kind: "refresh-required" }
  | { kind: "unreachable" };

// Kratos's "you recovered your account, change your password now" message.
const RECOVERED = 1060001;
// Kratos's "Your changes have been saved!", on any successful flow. The copy
// says the password was saved, so a link or unlink gets its own message.
const SAVED = 1050001;
// What `pending` holds while the password form submits; `<action>:<provider>`
// while a link or unlink does.
const PASSWORD = "method:password";

// Shown above a fresh flow when the old one couldn't be used (copy in error-codes.ts).
const FLOW_EXPIRED: UiText = {
  id: 4050001,
  type: "info",
  text: "The settings flow expired, please try again.",
};

// What the page submitted: the password, or a link or an unlink. Kept when it
// leaves for Kratos's refresh login or an institution's sign-in page: Kratos
// finishes it there and comes back to the flow, already a success, without
// always saying which it was (a link's return is marked `active: "oidc"`, an
// unlink finished after a refresh may not be, and neither says which way).
// With it, where "Continue with <name>" goes once linked: the page the refused
// sign-in was for (`?next=` from /login's "Link your account"). Both belong to
// the flow, so they're only read back on that flow: never someone else's.
type Submitted = "password" | "link" | "unlink";
const SUBMITTED: readonly unknown[] = ["password", "link", "unlink"];
const LEFT_WITH = "haputele.settings.leftWith";
type Left = { submitted?: Submitted; next: string | null };

function leaveWith(flowId: string, submitted: Submitted, next: string | null) {
  try {
    sessionStorage.setItem(LEFT_WITH, JSON.stringify({ flowId, submitted, next }));
  } catch {
    // No storage: the page falls back on Kratos's `active`, and `next` is lost.
  }
}

/** What the page left `flowId` with, once; anything else is forgotten. */
function cameBackTo(flowId: string): Left {
  try {
    const raw = sessionStorage.getItem(LEFT_WITH);
    sessionStorage.removeItem(LEFT_WITH);
    const left = raw
      ? (JSON.parse(raw) as { flowId?: unknown; submitted?: unknown; next?: unknown })
      : null;
    if (left?.flowId !== flowId) return { next: null };
    return {
      submitted: SUBMITTED.includes(left.submitted) ? (left.submitted as Submitted) : undefined,
      next: typeof left.next === "string" ? safeNextPath(left.next) : null,
    };
  } catch {
    return { next: null };
  }
}

export default function SettingsPage() {
  return (
    <Suspense fallback={<IdentityLoading />}>
      <Settings />
    </Suspense>
  );
}

function Settings() {
  const router = useRouter();
  const search = useSearchParams();
  const flowId = search.get("flow");
  // Back from /login's "Link your account" (`?link=`): link at once. Read on
  // the first render: showing the flow rewrites the URL.
  const [cameForLink] = useState(() => cameToLink(search));
  // Where "Continue with <name>" goes: `?next=` on arrival, or what the page
  // left this flow with (`leaveWith`) when it comes back to it.
  const [arrivalNext] = useState(() => (cameForLink ? safeNextPath(search.get("next")) : null));
  const next = useRef(arrivalNext);
  const [state, setState] = useState<State>({ kind: "loading" });
  const [submitError, setSubmitError] = useState<string | null>(null);
  // The id of the flow on screen, so writing it into the URL doesn't refetch it.
  const held = useRef<string | null>(null);
  const { session } = useAuth();

  // A code signs its owner in to Kratos, but this browser may still hold
  // someone else's app session (shared clinic computers). End it, so nothing
  // here (the logo, a bookmark) opens their dashboard; signing in afterwards
  // gets the code owner's own.
  const viaCode = state.kind === "flow" && state.viaCode;
  useEffect(() => {
    if (viaCode && session) void endAppSession();
  }, [viaCode, session]);

  const show = useCallback(
    (flow: SettingsFlow, notice?: UiText, submitted?: Submitted) => {
      // An unlink's answer looks like a saved password (state success, no
      // `active`) [verified-live on v26.2.0], so a reload of it would say
      // "Password saved". Its URL names the fresh flow Kratos points the form
      // at instead: a reload shows the form.
      const urlId =
        submitted && submitted !== "password" && flow.state === "success"
          ? submitFlowId(flow)
          : flow.id;
      held.current = urlId;
      setState((prev) => ({
        kind: "flow",
        flow,
        notice,
        submitted,
        version: prev.kind === "flow" ? prev.version + 1 : 0,
        viaCode:
          (prev.kind === "flow" && prev.viaCode) ||
          !!flow.ui.messages?.some((message) => message.id === RECOVERED),
      }));
      if (new URLSearchParams(window.location.search).get("flow") !== urlId) {
        router.replace(`/settings?flow=${encodeURIComponent(urlId)}`);
      }
    },
    [router],
  );

  /** A new flow for this session; `notice` explains why the old one went. */
  const restart = useCallback(
    async (notice?: UiText) => {
      try {
        show(await kratos.createBrowserSettingsFlow(), notice);
      } catch (err) {
        const { status } = await kratosFailure(err);
        setState({ kind: status === 401 ? "signed-out" : "unreachable" });
      }
    },
    [show],
  );

  useEffect(() => {
    if (flowId && flowId === held.current) return;
    held.current = null;
    setState({ kind: "loading" });
    let cancelled = false;
    (async () => {
      if (!flowId) {
        await restart();
        return;
      }
      try {
        const flow = await kratos.getSettingsFlow({ id: flowId });
        if (!cancelled) {
          const left = cameBackTo(flow.id);
          if (left.next) next.current = left.next;
          show(flow, undefined, flow.state === "success" ? left.submitted : undefined);
        }
      } catch (err) {
        const { status } = await kratosFailure(err);
        if (cancelled) return;
        // 401: no session in this browser (or not the one the flow belongs to).
        if (status === 401) setState({ kind: "signed-out" });
        // 403 (another identity's flow), 404, 410 (expired): start a fresh one.
        else if (status === 403 || status === 404 || status === 410)
          await restart(status === 410 ? FLOW_EXPIRED : undefined);
        else setState({ kind: "unreachable" });
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [flowId, restart, show]);

  const submit = async (values: FlowFormValues) => {
    if (state.kind !== "flow") return;
    setSubmitError(null);
    const how: Submitted =
      values.method !== "oidc" ? "password" : "link" in values ? "link" : "unlink";
    const posted = submitFlowId(state.flow);
    try {
      const flow = await kratos.updateSettingsFlow({
        flow: posted,
        updateSettingsFlowBody: values as unknown as UpdateSettingsFlowBody,
      });
      // Settings reached from a sign-in (recovery started on Hydra's login page)
      // carry return_to; Kratos then says where to continue. Without one it only
      // points back at this page, so stay and show the result.
      const onward = flow.continue_with?.find((item) => item.action === "redirect_browser_to");
      if (flow.state === "success" && flow.return_to && onward && "redirect_browser_to" in onward) {
        return followKratosRedirect(onward.redirect_browser_to);
      }
      show(flow, undefined, how);
    } catch (err) {
      const { status, body } = await kratosFailure(err);
      const id = kratosErrorId(body);
      if (status === 400 && isKratosFlow(body)) return show(body as SettingsFlow, undefined, how);
      if (status === 403 && id === "session_refresh_required") {
        // Kratos's refresh login, rendered by /login, which comes back here.
        // Not for someone who came with a code: they have no password to
        // confirm, so they start over with a new code instead.
        // Kratos then finishes this submission itself [verified-live].
        const refresh = kratosRedirect(body);
        if (refresh && !state.viaCode) {
          leaveWith(posted, how, next.current);
          return followKratosRedirect(refresh);
        }
        return setState({ kind: "refresh-required" });
      }
      if (status === 401) return setState({ kind: "signed-out" });
      // A link: on to the institution's sign-in page, back to this flow.
      if (status === 422 && kratosRedirect(body)) {
        leaveWith(posted, how, next.current);
        return followKratosRedirect(kratosRedirect(body) as string);
      }
      // 403 CSRF, 404 or 410: the flow can't be used any more. Nothing was saved.
      if (status === 403 || status === 404 || status === 410)
        return restart(status === 410 ? FLOW_EXPIRED : undefined);
      setSubmitError(submitFailureMessage(status));
    }
  };

  // One submission of the flow at a time, whichever way: the password, or a
  // link or unlink. A second click while one runs is ignored. The ref holds it
  // between a click and the re-render that disables the other way.
  const [pending, setPending] = useState<string | null>(null);
  const pendingRef = useRef<string | null>(null);
  const once = async (what: string, values: FlowFormValues) => {
    if (pendingRef.current !== null) return;
    pendingRef.current = what;
    setPending(what);
    try {
      await submit(values);
    } finally {
      pendingRef.current = null;
      setPending(null);
    }
  };

  // The account's institution, asked for only once the flow offers a provider
  // at all, or the person came to link: with SSO off, as in production until
  // an institution is onboarded, the page asks nothing more than before.
  const flowShown = state.kind === "flow" ? state.flow : null;
  const institution = useKratosSessionInstitution(
    flowShown && (cameForLink || hasOidcNodes(flowShown.ui)) ? flowShown.identity.id : null,
  );
  const ours = institution.data ?? null;
  const dashboard = useDashboard(viaCode);
  const [leaving, setLeaving] = useState(false);

  // No Kratos session after all (ended in another tab, say): signed out.
  const institutionStatus = institution.error?.status;
  useEffect(() => {
    if (institutionStatus === 401) setState({ kind: "signed-out" });
  }, [institutionStatus]);

  // No csrf_token: the SDK sends none for this method, and Kratos goes by the
  // session cookie [verified-live on v26.2.0].
  const linkOrUnlink = (node: InstitutionNode) =>
    once(nodeKey(node), { method: "oidc", [node.action]: node.provider });

  // Came to link (`?link=`): once the institution's link is offered, start it,
  // which goes on to the institution's sign-in page. Once per visit, and not
  // when it's linked already.
  const linkOnArrival = useRef(cameForLink);
  const arrivalLink =
    linkOnArrival.current && flowShown && flowShown.state !== "success" && ours
      ? institutionNodes(flowShown.ui, ours.providerIds)
      : null;
  useEffect(() => {
    if (!arrivalLink || arrivalLink.length === 0) return;
    linkOnArrival.current = false;
    const link = arrivalLink.find((node) => node.action === "link");
    if (link && !arrivalLink.some((node) => node.action === "unlink")) void linkOrUnlink(link);
  });

  if (state.kind === "loading") return <IdentityLoading />;
  if (state.kind === "signed-out") return <SignedOut />;
  if (state.kind === "refresh-required") return <RefreshRequired />;
  if (state.kind === "unreachable") return <Unreachable />;

  const { flow } = state;
  const email = (flow.identity.traits as { email?: string } | null)?.email;
  const nodes = ours ? institutionNodes(flow.ui, ours.providerIds) : [];
  const offered = ours !== null && nodes.length > 0;
  // Came to link, or must sign in with the institution, and Kratos offers none
  // of its providers (not loaded, or none set): nothing to link with here.
  const cantLink = ours !== null && !offered && (cameForLink || ours.ssoRequired);
  // A link or unlink succeeded, not a password: what this page submitted (or
  // left with, `leaveWith`), else Kratos's `active: "oidc"`. Kratos sets that on
  // a link's return but not on an unlink's answer, and the message is the same
  // 1050001 [verified-live on v26.2.0].
  const done =
    flow.state !== "success"
      ? null
      : (state.submitted ?? (flow.active === "oidc" ? "oidc" : "password"));
  const oidcDone = done !== null && done !== "password";
  const result = offered && oidcDone ? institutionResult(done, nodes) : null;
  const saved = done === "password";
  const messages = oidcDone ? flow.ui.messages?.filter((m) => m.id !== SAVED) : flow.ui.messages;

  // No app session here (a code, or a sign-in sent to link first): sign in with
  // the institution now. A fresh sign-in, not this Kratos session's password
  // one, so the login form offers the institution and asks for no password.
  const continueWithInstitution = async () => {
    if (!ours) return;
    setLeaving(true);
    // If it can't be ended, the login form asks this session's password and
    // still offers the institution.
    await endKratosSession().catch(() => {});
    rememberInstitution(ours.slug);
    const onward = next.current;
    window.location.assign(onward ? `/login?next=${encodeURIComponent(onward)}` : "/login");
  };

  return (
    <IdentityScreen
      eyebrow="Account security"
      title={
        saved ? "Password saved" : offered || cantLink ? "How you sign in" : "Change your password"
      }
      description={
        email ? (
          <>
            Signed in as <span className="font-medium text-[var(--foreground)]">{email}</span>.
          </>
        ) : undefined
      }
      footer={saved ? undefined : <BackLinks viaCode={state.viaCode} />}
    >
      <FlowMessages messages={state.notice ? [state.notice] : undefined} />
      {submitError && <ErrorBanner>{submitError}</ErrorBanner>}
      {saved ? (
        <>
          <FlowMessages messages={flow.ui.messages} />
          <p className="text-sm text-[var(--muted-foreground)]">
            Other devices signed in to this account have been signed out.
          </p>
          <ContinueLink viaCode={state.viaCode} />
        </>
      ) : (
        <>
          {result && ours && (
            <Notice tone="success">
              {ours.name} {result}.
            </Notice>
          )}
          <FlowMessages messages={messages} />
          {offered && ours && (
            <>
              <InstitutionLink
                institution={ours}
                nodes={nodes}
                signedIn={dashboard !== null}
                pending={pending}
                onSubmit={linkOrUnlink}
                onContinue={continueWithInstitution}
                leaving={leaving}
              />
              <div className="h-px bg-[var(--border)]" aria-hidden />
              <h2 className="text-sm font-medium text-[var(--foreground)]">Change your password</h2>
            </>
          )}
          {cantLink && ours && (
            <>
              <Notice tone="info">
                Your {ours.name} account can&rsquo;t be linked right now. Ask your administrator.
              </Notice>
              <div className="h-px bg-[var(--border)]" aria-hidden />
              <h2 className="text-sm font-medium text-[var(--foreground)]">Change your password</h2>
            </>
          )}
          {institution.isError && institutionStatus !== 401 && (
            <p className="text-sm text-rose-700">{explainError("sso_institution_unavailable")}</p>
          )}
          <FlowForm
            key={`${flow.id}-${state.version}`}
            ui={flow.ui}
            onSubmit={(values) => once(PASSWORD, values)}
            busy={leaving || (pending !== null && pending !== PASSWORD)}
            hideMessages
            renderOidc={() => null}
          />
        </>
      )}
    </IdentityScreen>
  );
}

/** The app session to go back to, unless it may not be this person's. */
function useDashboard(viaCode: boolean): string | null {
  const { session } = useAuth();
  return session && !viaCode ? ROLE_HOMES[session.role] : null;
}

/** Onward from a saved password: back to the dashboard, or sign in with it. */
function ContinueLink({ viaCode }: { viaCode: boolean }) {
  const dashboard = useDashboard(viaCode);
  return (
    <Link
      href={dashboard ?? "/login"}
      className={buttonVariants({ size: "lg", className: "w-full sm:w-fit" })}
    >
      {dashboard ? "Back to your dashboard" : "Continue to sign in"}
      <ArrowRight className="h-4 w-4 transition-transform group-hover:translate-x-1" aria-hidden />
    </Link>
  );
}

function BackLinks({ viaCode = false }: { viaCode?: boolean }) {
  const dashboard = useDashboard(viaCode);
  return dashboard ? (
    <QuietLink href={dashboard}>Back to your dashboard</QuietLink>
  ) : (
    <QuietLink href="/login">Back to sign-in</QuietLink>
  );
}

function SignedOut() {
  return (
    <IdentityScreen
      eyebrow="Account security"
      title="Sign in to change your password"
      description="This page needs you to be signed in. Forgot your password? Reset it with a code instead."
      footer={<QuietLink href="/recovery">Reset your password</QuietLink>}
    >
      <Link href="/login" className={buttonVariants({ size: "lg", className: "w-full sm:w-fit" })}>
        Sign in
        <ArrowRight
          className="h-4 w-4 transition-transform group-hover:translate-x-1"
          aria-hidden
        />
      </Link>
    </IdentityScreen>
  );
}

// The 5-minute privileged window (kratos.yml) closed before the password was
// saved (or the institution linked), for someone who came here with a setup
// code (anyone else confirms their password on /login instead). They have no
// password to sign in with: they start over with a code, which needs this
// session gone first (Kratos won't start a recovery while one is alive).
function RefreshRequired() {
  const [error, setError] = useState<string | null>(null);
  const [leaving, setLeaving] = useState(false);
  return (
    <IdentityScreen
      eyebrow="Account security"
      title="Confirm it's you"
      description={`${kratosErrorText("session_refresh_required", "")} Nothing was changed. Sign in again and come back, or start over with a new code.`}
    >
      {error && <ErrorBanner>{error}</ErrorBanner>}
      <div className="flex flex-col gap-3 sm:flex-row">
        <Link
          href="/login"
          className={buttonVariants({ size: "lg", className: "w-full sm:w-auto" })}
        >
          Sign in again
        </Link>
        <Button
          variant="secondary"
          size="lg"
          disabled={leaving}
          className="w-full sm:w-auto"
          onClick={async () => {
            setLeaving(true);
            setError(null);
            try {
              await endAppSession();
              await endKratosSession();
              window.location.assign("/recovery");
            } catch (err) {
              setError(explainError(err instanceof ApiError ? err.error : "network_error"));
              setLeaving(false);
            }
          }}
        >
          <LogOut className="h-4 w-4" aria-hidden />
          {leaving ? "Signing out…" : "Start over with a code"}
        </Button>
      </div>
    </IdentityScreen>
  );
}

function Unreachable() {
  return (
    <IdentityScreen
      eyebrow="Account security"
      title="Couldn't reach the sign-in service"
      description={explainError("network_error")}
      footer={<BackLinks />}
    >
      <Button size="lg" className="w-full sm:w-fit" onClick={() => window.location.reload()}>
        <RotateCw className="h-4 w-4" aria-hidden />
        Try again
      </Button>
    </IdentityScreen>
  );
}
