"use client";

import { Suspense, useCallback, useEffect, useRef, useState } from "react";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import type { RecoveryFlow, UpdateRecoveryFlowBody } from "@ory/client-fetch";
import { LogOut, RotateCw } from "lucide-react";

import { FlowForm, type FlowFormValues } from "@/components/ory/flow-form";
import { IdentityLoading, IdentityScreen, QuietLink } from "@/components/ory/identity-screen";
import { Button, buttonVariants } from "@/components/primitives/button";
import { ErrorBanner } from "@/components/primitives/error-banner";
import { ApiError } from "@/lib/api";
import { endAppSession } from "@/lib/auth";
import { explainError } from "@/lib/error-codes";
import {
  endKratosSession,
  followKratosRedirect,
  hasNode,
  isKratosFlow,
  kratos,
  kratosErrorId,
  kratosFailure,
  kratosRedirect,
  kratosReplacementFlowId,
  submitFlowId,
  withValue,
} from "@/lib/ory";
import { stashedSetupCode } from "@/lib/setup-code-handoff";

// Kratos's recovery page (kratos.yml `flows.recovery.ui_url`). Two ways in:
//   - /recovery?flow=… : a setup-code link an admin handed over (§3.3), or a
//     flow Kratos just started. Fetch it by id and post the code. Setup-code
//     flows carry no csrf_token node; the form posts what the flow has.
//   - /recovery        : self-service. Start a browser flow by fetch, then
//     email → code. Fetch, not navigation: if someone's Kratos session is
//     alive here, Kratos answers 400 `session_already_available` instead of
//     bouncing the browser to the home page, and the page can offer to end it.
// A valid code gets a 422 whose redirect_browser_to is the settings flow, where
// the user chooses a password under Kratos's policy.

type Problem = "expired" | "invalid" | "disabled" | "unreachable";

type State =
  | { kind: "loading" }
  | { kind: "flow"; flow: RecoveryFlow; version: number }
  // Someone's Kratos session is alive in this browser (shared clinic computer).
  // Kratos won't start a recovery then.
  | { kind: "signed-in" }
  | { kind: "problem"; problem: Problem };

export default function RecoveryPage() {
  return (
    <Suspense fallback={<IdentityLoading />}>
      <Recovery />
    </Suspense>
  );
}

function Recovery() {
  const router = useRouter();
  const flowId = useSearchParams().get("flow");
  const [state, setState] = useState<State>({ kind: "loading" });
  const [submitError, setSubmitError] = useState<string | null>(null);
  // The id of the flow on screen, so writing it into the URL doesn't refetch it.
  const held = useRef<string | null>(null);

  const show = useCallback(
    (flow: RecoveryFlow) => {
      held.current = flow.id;
      setState((prev) => ({
        kind: "flow",
        flow,
        version: prev.kind === "flow" ? prev.version + 1 : 0,
      }));
      // Kratos sometimes answers a submit with a replacement flow (too many
      // wrong codes, an expired setup code): keep the URL pointing at it.
      if (new URLSearchParams(window.location.search).get("flow") !== flow.id) {
        router.replace(`/recovery?flow=${encodeURIComponent(flow.id)}`);
      }
    },
    [router],
  );

  // A new self-service flow.
  const begin = useCallback(async () => {
    try {
      show(await kratos.createBrowserRecoveryFlow());
    } catch (err) {
      const { status, body } = await kratosFailure(err);
      setState(
        status === 400 && kratosErrorId(body) === "session_already_available"
          ? { kind: "signed-in" }
          : { kind: "problem", problem: "unreachable" },
      );
    }
  }, [show]);

  const load = useCallback(
    async (id: string) => {
      try {
        show(await kratos.getRecoveryFlow({ id }));
      } catch (err) {
        const { status } = await kratosFailure(err);
        // 403: a self-service flow opened in another browser (its CSRF cookie
        // isn't here). Setup-code flows have none, so this is never one of them.
        if (status === 403) return begin();
        setState({
          kind: "problem",
          problem:
            status === 410
              ? "expired"
              : status === 404 || status === 400
                ? "invalid"
                : "unreachable",
        });
      }
    },
    [show, begin],
  );

  useEffect(() => {
    if (flowId && flowId === held.current) return;
    held.current = null;
    setState({ kind: "loading" });
    void (flowId ? load(flowId) : begin());
  }, [flowId, load, begin]);

  const submit = async (values: FlowFormValues) => {
    if (state.kind !== "flow") return;
    setSubmitError(null);
    try {
      show(
        await kratos.updateRecoveryFlow({
          flow: submitFlowId(state.flow),
          updateRecoveryFlowBody: values as unknown as UpdateRecoveryFlowBody,
        }),
      );
    } catch (err) {
      const { status, body } = await kratosFailure(err);
      const redirect = kratosRedirect(body);
      // The right code: Kratos signed the user in and opened the settings flow.
      if (status === 422 && redirect) return followKratosRedirect(redirect);
      if (status === 400 && isKratosFlow(body)) return show(body as RecoveryFlow);
      if (status === 410) {
        const replacement = kratosReplacementFlowId(body);
        if (replacement) return load(replacement);
        return setState({ kind: "problem", problem: "expired" });
      }
      if (status === 403) return begin();
      // A disabled identity can't redeem a code [verified-live].
      if (status === 401) return setState({ kind: "problem", problem: "disabled" });
      setSubmitError(status === 0 ? explainError("network_error") : explainError("request_failed"));
    }
  };

  if (state.kind === "loading") return <IdentityLoading />;
  if (state.kind === "signed-in") {
    return (
      <SignedIn
        onSignedOut={() => {
          setState({ kind: "loading" });
          void begin();
        }}
      />
    );
  }
  if (state.kind === "problem") return <RecoveryProblem problem={state.problem} />;

  const { flow } = state;
  const awaitingCode = flow.state === "sent_email";
  // Only a self-service flow offers "Send a new code": a setup-code flow was
  // issued by an admin for one identity, with no address to resend to.
  const setupCode = awaitingCode && !hasNode(flow.ui, "email");
  // A code handed over in this tab, e.g. by doctor onboarding.
  const stashed = setupCode ? stashedSetupCode(flow.id) : null;
  const copy = setupCode
    ? {
        eyebrow: "Account setup",
        title: "Set up your password",
        description: stashed
          ? "Your setup code is filled in. Continue, and you'll choose your password."
          : "Enter the 6-digit setup code your administrator gave you. Next, you'll choose your password.",
      }
    : awaitingCode
      ? {
          eyebrow: "Password reset",
          title: "Check your email",
          description: "Enter the 6-digit code from the email we sent you.",
        }
      : {
          eyebrow: "Password reset",
          title: "Reset your password",
          description:
            "Enter the email address you sign in with. We'll email you a 6-digit code so you can choose a new password.",
        };

  return (
    <IdentityScreen
      {...copy}
      footer={
        <>
          Remembered it? <QuietLink href="/login">Sign in</QuietLink>
        </>
      }
    >
      {submitError && <ErrorBanner>{submitError}</ErrorBanner>}
      <FlowForm
        key={`${flow.id}-${state.version}`}
        ui={stashed ? withValue(flow.ui, "code", stashed) : flow.ui}
        onSubmit={submit}
      />
    </IdentityScreen>
  );
}

function SignedIn({ onSignedOut }: { onSignedOut: () => void }) {
  const [error, setError] = useState<string | null>(null);
  const [leaving, setLeaving] = useState(false);
  return (
    <IdentityScreen
      eyebrow="Password reset"
      title="Someone is signed in here"
      description={
        <>
          This computer is still signed in to an account. To reset a password, sign out first. To
          change your own password, use <QuietLink href="/settings">Account security</QuietLink>.
        </>
      }
    >
      {error && <ErrorBanner>{error}</ErrorBanner>}
      <Button
        size="lg"
        disabled={leaving}
        onClick={async () => {
          setLeaving(true);
          setError(null);
          try {
            // Both sessions: an app session left behind would still open the
            // other person's dashboard from this computer.
            await endAppSession();
            await endKratosSession();
            onSignedOut();
          } catch (err) {
            setError(explainError(err instanceof ApiError ? err.error : "network_error"));
            setLeaving(false);
          }
        }}
      >
        <LogOut className="h-4 w-4" aria-hidden />
        {leaving ? "Signing out…" : "Sign out and continue"}
      </Button>
    </IdentityScreen>
  );
}

const PROBLEMS: Record<Problem, { title: string; description: string }> = {
  expired: {
    title: "This code has expired",
    description:
      "Setup and recovery codes only work for a limited time. Ask your administrator for a new setup code, or reset your password by email if your account has a working email address.",
  },
  invalid: {
    title: "This link doesn't work",
    description:
      "It may be incomplete or already used. Check you copied the whole link, ask your administrator for a new setup code, or reset your password by email.",
  },
  disabled: {
    title: "This account is disabled",
    description: explainError("account_disabled"),
  },
  unreachable: {
    title: "Couldn't reach the sign-in service",
    description: explainError("network_error"),
  },
};

function RecoveryProblem({ problem }: { problem: Problem }) {
  const { title, description } = PROBLEMS[problem];
  return (
    <IdentityScreen
      eyebrow="Password reset"
      title={title}
      description={description}
      footer={<QuietLink href="/login">Back to sign-in</QuietLink>}
    >
      {problem === "unreachable" ? (
        <Button size="lg" onClick={() => window.location.reload()}>
          <RotateCw className="h-4 w-4" aria-hidden />
          Try again
        </Button>
      ) : problem !== "disabled" ? (
        <Link href="/recovery" className={buttonVariants({ size: "lg" })}>
          Reset by email instead
        </Link>
      ) : null}
    </IdentityScreen>
  );
}
