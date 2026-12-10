"use client";

import { Suspense, useCallback, useEffect, useRef, useState } from "react";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import type { SettingsFlow, UiText, UpdateSettingsFlowBody } from "@ory/client-fetch";
import { ArrowRight, LogOut, RotateCw } from "lucide-react";

import { FlowForm, FlowMessages, type FlowFormValues } from "@/components/ory/flow-form";
import { IdentityLoading, IdentityScreen, QuietLink } from "@/components/ory/identity-screen";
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
} from "@/lib/ory";

// Kratos's settings page (kratos.yml `flows.settings.ui_url`): "Account
// security". With profile and link methods disabled, the only thing it changes
// is the password. Kratos also sends "Link <institution>" buttons once an SSO
// provider is configured (§9); they're hidden until linking is built here
// (#263), since this page reads every success as a password change. Two ways in:
//   - /settings?flow=… : Kratos sent the browser here, usually straight after a
//     setup or recovery code. Fetch the flow by id.
//   - /settings        : the topbar link. Create a flow with an AJAX call rather
//     than a navigation: settings needs a session, so the "valid session
//     detected" trap of §3.6 can't happen, and a signed-out visitor gets a 401
//     here and a "Sign in" button rather than a bare redirect.
// Kratos enforces privileged_session_max_age (5 minutes): a password change on
// an older session gets 403 session_refresh_required, with Kratos's refresh
// login to follow. /login renders it ("Confirm it's you") and Kratos comes back
// here afterwards.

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
    }
  | { kind: "signed-out" }
  | { kind: "refresh-required" }
  | { kind: "unreachable" };

// Kratos's "you recovered your account, change your password now" message.
const RECOVERED = 1060001;

// Shown above a fresh flow when the old one couldn't be used (copy in error-codes.ts).
const FLOW_EXPIRED: UiText = {
  id: 4050001,
  type: "info",
  text: "The settings flow expired, please try again.",
};

export default function SettingsPage() {
  return (
    <Suspense fallback={<IdentityLoading />}>
      <Settings />
    </Suspense>
  );
}

function Settings() {
  const router = useRouter();
  const flowId = useSearchParams().get("flow");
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
    (flow: SettingsFlow, notice?: UiText) => {
      held.current = flow.id;
      setState((prev) => ({
        kind: "flow",
        flow,
        notice,
        version: prev.kind === "flow" ? prev.version + 1 : 0,
        viaCode:
          (prev.kind === "flow" && prev.viaCode) ||
          !!flow.ui.messages?.some((message) => message.id === RECOVERED),
      }));
      if (new URLSearchParams(window.location.search).get("flow") !== flow.id) {
        router.replace(`/settings?flow=${encodeURIComponent(flow.id)}`);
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
        if (!cancelled) show(flow);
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
    try {
      const flow = await kratos.updateSettingsFlow({
        flow: submitFlowId(state.flow),
        updateSettingsFlowBody: values as unknown as UpdateSettingsFlowBody,
      });
      // Settings reached from a sign-in (recovery started on Hydra's login page)
      // carry return_to; Kratos then says where to continue. Without one it only
      // points back at this page, so stay and show the result.
      const next = flow.continue_with?.find((item) => item.action === "redirect_browser_to");
      if (flow.state === "success" && flow.return_to && next && "redirect_browser_to" in next) {
        return followKratosRedirect(next.redirect_browser_to);
      }
      show(flow);
    } catch (err) {
      const { status, body } = await kratosFailure(err);
      const id = kratosErrorId(body);
      if (status === 400 && isKratosFlow(body)) return show(body as SettingsFlow);
      if (status === 403 && id === "session_refresh_required") {
        // Kratos's refresh login, rendered by /login, which comes back here.
        // Not for someone who came with a code: they have no password to
        // confirm, so they start over with a new code instead.
        const refresh = kratosRedirect(body);
        if (refresh && !state.viaCode) return followKratosRedirect(refresh);
        return setState({ kind: "refresh-required" });
      }
      if (status === 401) return setState({ kind: "signed-out" });
      if (status === 422 && kratosRedirect(body))
        return followKratosRedirect(kratosRedirect(body) as string);
      // 403 CSRF, 404 or 410: the flow can't be used any more. Nothing was saved.
      if (status === 403 || status === 404 || status === 410)
        return restart(status === 410 ? FLOW_EXPIRED : undefined);
      setSubmitError(status === 0 ? explainError("network_error") : explainError("request_failed"));
    }
  };

  if (state.kind === "loading") return <IdentityLoading />;
  if (state.kind === "signed-out") return <SignedOut />;
  if (state.kind === "refresh-required") return <RefreshRequired />;
  if (state.kind === "unreachable") return <Unreachable />;

  const { flow } = state;
  const email = (flow.identity.traits as { email?: string } | null)?.email;
  const saved = flow.state === "success";
  return (
    <IdentityScreen
      eyebrow="Account security"
      title={saved ? "Password saved" : "Change your password"}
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
        <FlowForm
          key={`${flow.id}-${state.version}`}
          ui={flow.ui}
          onSubmit={submit}
          renderOidc={() => null}
        />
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
// saved, for someone who came here with a setup code (anyone else confirms
// their password on /login instead). They have no password to sign in with:
// they start over with a code, which needs this session gone first (Kratos
// won't start a recovery while one is alive).
function RefreshRequired() {
  const [error, setError] = useState<string | null>(null);
  const [leaving, setLeaving] = useState(false);
  return (
    <IdentityScreen
      eyebrow="Account security"
      title="Confirm it's you"
      description={`${kratosErrorText("session_refresh_required", "")} Your password wasn't changed. Sign in again and come back, or start over with a new code.`}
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
