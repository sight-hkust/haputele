"use client";

import { Suspense, useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { useRouter, useSearchParams } from "next/navigation";
import type {
  LoginFlow,
  UiContainer,
  UiText,
  UpdateLoginFlowBody,
  UpdateLoginFlowWithOidcMethod,
} from "@ory/client-fetch";
import { motion } from "framer-motion";
import { ArrowRight, RotateCw } from "lucide-react";

import { BrandLogo } from "@/components/brand/brand-logo";
import { LoginHeroGraphic } from "@/components/marketing/login-hero-graphic";
import { FlowForm, type FlowFormValues } from "@/components/ory/flow-form";
import { IdentityLoading, QuietLink } from "@/components/ory/identity-screen";
import { type LinkSignIn, linkSignInFor, linkSignInUrl } from "@/components/ory/institution-link";
import {
  InstitutionSignIn,
  oidcProviders,
  rememberInstitution,
  useRememberedInstitution,
  useSettledEmail,
} from "@/components/ory/institution-sign-in";
import { Button, buttonVariants } from "@/components/primitives/button";
import { ErrorBanner } from "@/components/primitives/error-banner";
import { SectionLabel } from "@/components/primitives/section-label";
import { AppVersion } from "@/components/shell/app-version";
import { useAuth } from "@/lib/auth";
import { explainError } from "@/lib/error-codes";
import { fadeIn, fadeInUp, staggerTight } from "@/lib/motion";
import {
  KRATOS_PUBLIC_URL,
  followKratosRedirect,
  isKratosFlow,
  kratos,
  kratosErrorId,
  kratosFailure,
  kratosRedirect,
  kratosReplacementFlowId,
  nodeValue,
  submitFlowId,
  submitFailureMessage,
} from "@/lib/ory";
import { useSetupStatus, useSsoInstitutions } from "@/lib/use-api";

// Sign-in through Ory (docs/ory-auth-migration.md §2.2, §5.3). The app never
// sees a password: Kratos checks it, Hydra hands the app an ID token, and the
// API's callback mints the app session. This page is Hydra's `urls.login` and
// Kratos's login `ui_url`, so it has four modes:
//   - ?login_challenge= : Hydra wants a sign-in. Open Kratos's login flow for
//                         it; Kratos comes back with ?flow=, or, if this
//                         browser already has a Kratos session, straight on
//                         to Hydra without a form.
//   - ?flow=            : render Kratos's flow (email and password) and post it
//                         to Kratos. A 422 says where to go next: Hydra, or an
//                         institution's sign-in page (§9.4: "Continue with
//                         <institution>" once the email finds one).
//   - ?error=           : the callback refused (pending approval, disabled, an
//                         institution that requires its own sign-in…).
//   - otherwise         : start a sign-in at the API, which sends the browser
//                         to Hydra. Always, even with an app session already
//                         here: the callback then mints the cookie for whoever
//                         Kratos says is signed in, so a shared computer never
//                         keeps one person's app session under another's
//                         Kratos session.

/**
 * Where a sign-in starts. A document navigation, never a fetch, and always on
 * the app's own origin: the API's callback is `<origin>/api/auth/callback`
 * (OIDC_REDIRECT_URI), and the `oidc_tx` cookie set here must come back to it.
 * So it goes through the same-origin /api proxy, not NEXT_PUBLIC_API_URL.
 */
const SIGN_IN_URL = "/api/auth/login";

// A sign-in that keeps coming back here (a session cookie the browser won't
// keep, say) would bounce through Hydra and Kratos forever, a round trip every
// second or two. Stop after several quick restarts and ask instead. Not fewer:
// one visit to a page while signed out can start twice (the layout and a 401
// both send the browser here), and signing out starts once more.
const STARTS_KEY = "haputele.sign-in-starts";
const LOOP_WINDOW_MS = 20_000;
const LOOP_LIMIT = 6;

function recentStarts(): number[] {
  try {
    const parsed: unknown = JSON.parse(sessionStorage.getItem(STARTS_KEY) ?? "[]");
    const now = Date.now();
    return Array.isArray(parsed)
      ? parsed.filter((t): t is number => typeof t === "number" && now - t < LOOP_WINDOW_MS)
      : [];
  } catch {
    return [];
  }
}

/** Go to `url` to start signing in. `false` when it looks like a redirect loop. */
function startAt(url: string, { force = false } = {}): boolean {
  const starts = force ? [] : recentStarts();
  if (starts.length >= LOOP_LIMIT) return false;
  try {
    sessionStorage.setItem(STARTS_KEY, JSON.stringify([...starts, Date.now()]));
  } catch {
    // Storage blocked: no loop guard, but signing in still works.
  }
  window.location.replace(url);
  return true;
}

/** Start a sign-in at the API. `false` when it looks like a redirect loop. */
function startSignIn(next: string | null, options: { force?: boolean } = {}): boolean {
  return startAt(next ? `${SIGN_IN_URL}?next=${encodeURIComponent(next)}` : SIGN_IN_URL, options);
}

type Problem = "unreachable" | "looping";

type State =
  | { kind: "loading"; label?: string }
  | { kind: "flow"; flow: LoginFlow; version: number }
  | { kind: "problem"; problem: Problem };

export default function LoginPage() {
  return (
    <Suspense fallback={<IdentityLoading />}>
      <Login />
    </Suspense>
  );
}

function Login() {
  const search = useSearchParams();
  const challenge = search.get("login_challenge");
  const flowId = search.get("flow");
  const error = search.get("error");
  const next = search.get("next");
  const institution = search.get("institution");

  if (challenge) return <OpenKratosLogin challenge={challenge} />;
  if (flowId) return <KratosLogin flowId={flowId} />;
  if (error) return <SignInRefused code={error} next={next} institution={institution} />;
  return <StartSignIn next={next} />;
}

/** Hydra's login challenge: hand it to Kratos, which knows who is signed in. */
function OpenKratosLogin({ challenge }: { challenge: string }) {
  useEffect(() => {
    window.location.replace(
      `${KRATOS_PUBLIC_URL}/self-service/login/browser?login_challenge=${encodeURIComponent(challenge)}`,
    );
  }, [challenge]);
  return <IdentityLoading label="Signing in…" />;
}

function StartSignIn({ next }: { next: string | null }) {
  const router = useRouter();
  const setupStatus = useSetupStatus();
  const [state, setState] = useState<State>({ kind: "loading" });
  // Once per visit: React's dev mode runs effects twice, and each start counts
  // towards the loop guard.
  const started = useRef(false);
  const uninitialized = setupStatus.data?.initialized === false;

  useEffect(() => {
    // Pre-init: nobody can sign in yet. Send every visitor to the wizard.
    if (uninitialized) {
      router.replace("/setup");
      return;
    }
    if (setupStatus.isError) {
      setState({ kind: "problem", problem: "unreachable" });
      return;
    }
    if (setupStatus.data === undefined || started.current) return;
    started.current = true;
    setState({ kind: "loading", label: "Signing in…" });
    if (!startSignIn(next)) setState({ kind: "problem", problem: "looping" });
  }, [uninitialized, setupStatus.isError, setupStatus.data, router, next]);

  if (state.kind === "problem") return <SignInProblem problem={state.problem} next={next} />;
  return <IdentityLoading label={state.kind === "loading" ? state.label : undefined} />;
}

function KratosLogin({ flowId }: { flowId: string }) {
  const router = useRouter();
  const [state, setState] = useState<State>({ kind: "loading" });
  const [submitError, setSubmitError] = useState<string | null>(null);
  // The id of the flow on screen, so writing it into the URL doesn't refetch it.
  const held = useRef<string | null>(null);
  // Read here, once: SignInForm remounts after each wrong password, and the
  // institution should still be offered then.
  const preselect = useRememberedInstitution();
  // What a sign-in to link (`linkSignInUrl`) is for, once its flow is shown.
  const linking = useRef<LinkSignIn | null>(null);

  const show = useCallback(
    (flow: LoginFlow) => {
      held.current = flow.id;
      linking.current = linkSignInFor(flow);
      setState((prev) => ({
        kind: "flow",
        flow,
        version: prev.kind === "flow" ? prev.version + 1 : 0,
      }));
      if (new URLSearchParams(window.location.search).get("flow") !== flow.id) {
        router.replace(`/login?flow=${encodeURIComponent(flow.id)}`);
      }
    },
    [router],
  );

  /**
   * This flow can't be used any more. Start a new sign-in, which gets a new
   * Hydra challenge and a new flow. (The `next` it was started with is lost:
   * the API kept it, not this page.) A sign-in to link starts another of
   * those: a Hydra sign-in would only be refused again (`sso_link_needed`).
   */
  const restart = useCallback(() => {
    const link = linking.current;
    const started = link ? startAt(linkSignInUrl(link.slug, link.next)) : startSignIn(null);
    if (!started) setState({ kind: "problem", problem: "looping" });
  }, []);

  useEffect(() => {
    if (flowId === held.current) return;
    held.current = null;
    setState({ kind: "loading" });
    let cancelled = false;
    (async () => {
      try {
        const flow = await kratos.getLoginFlow({ id: flowId });
        if (!cancelled) show(flow);
      } catch (err) {
        const { status } = await kratosFailure(err);
        if (cancelled) return;
        // 403: opened in another browser (its CSRF cookie isn't here). 404,
        // 410: gone or expired. All of them: a fresh sign-in.
        if (status === 403 || status === 404 || status === 410 || status === 400) restart();
        else setState({ kind: "problem", problem: "unreachable" });
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [flowId, restart, show]);

  // The password form's values, or an institution's sign-in (§9.4).
  const submit = async (values: FlowFormValues | UpdateLoginFlowWithOidcMethod) => {
    if (state.kind !== "flow") return;
    const { flow } = state;
    setSubmitError(null);
    try {
      const result = await kratos.updateLoginFlow({
        flow: submitFlowId(flow),
        updateLoginFlowBody: values as unknown as UpdateLoginFlowBody,
      });
      // 200: signed in to Kratos, but not for a Hydra challenge (those answer
      // 422). A refresh from Account security says where to go back to;
      // anything else continues to the app's own sign-in, which is silent now.
      const onward = result.continue_with?.find((item) => item.action === "redirect_browser_to");
      if (onward && "redirect_browser_to" in onward) {
        return followKratosRedirect(onward.redirect_browser_to);
      }
      if (flow.return_to) return followKratosRedirect(flow.return_to);
      return restart();
    } catch (err) {
      const { status, body } = await kratosFailure(err);
      const redirect = kratosRedirect(body);
      // The right password for a Hydra challenge: on to Hydra, then the app.
      // An institution's sign-in: on to its sign-in page [verified-live, SSO-1a].
      if (status === 422 && redirect) return followKratosRedirect(redirect);
      // A Kratos session appeared meanwhile (another tab signed in): an error,
      // or the flow back with Kratos's 4000001 saying so [verified-live on
      // v26.2.0]. Start over, which that session answers.
      if (
        kratosErrorId(body) === "session_already_available" ||
        (status === 400 && isKratosFlow(body) && sessionAppeared(body as LoginFlow))
      ) {
        return restart();
      }
      // Wrong email or password, or a field missing: the flow, with messages.
      if (status === 400 && isKratosFlow(body)) return show(body as LoginFlow);
      if (status === 410) {
        const replacement = kratosReplacementFlowId(body);
        // A challenge flow restarts at the API, for a new challenge; a refresh
        // can carry on in the replacement Kratos offers.
        if (replacement && !flow.oauth2_login_challenge) {
          return router.replace(`/login?flow=${encodeURIComponent(replacement)}`);
        }
        return restart();
      }
      // 403: Kratos's CSRF check failed (cookies cleared, another tab). 404:
      // the flow is gone. Nothing was checked; start over.
      if (status === 403 || status === 404) return restart();
      // The right password for a disabled identity [verified-live]: say so,
      // as the API's gate would (only the account's owner gets this far).
      if (status === 401) return setSubmitError(explainError("account_disabled"));
      setSubmitError(submitFailureMessage(status));
    }
  };

  // Signing in to link an institution account: "Link your account" after the
  // callback's `sso_link_needed` (#263), a plain Kratos sign-in back to Account
  // security. Only the password: the institution account isn't linked yet.
  const linkFor = state.kind === "flow" ? linkSignInFor(state.flow) : null;
  const linkInstitutions = useSsoInstitutions({ enabled: !!linkFor });
  const linkName = linkFor
    ? linkInstitutions.data?.find((i) => i.slug === linkFor.slug)?.name
    : undefined;

  if (state.kind === "loading") return <IdentityLoading />;
  if (state.kind === "problem") return <SignInProblem problem={state.problem} next={null} />;

  const { flow } = state;
  if (linkFor !== null) {
    return (
      <LoginLayout
        eyebrow="Account security"
        title={linkName ? `Link your ${linkName} account` : "Link your institution account"}
        description={
          linkName
            ? `Enter your password to link ${linkName}.`
            : "Enter your password to link your institution account."
        }
        footer={
          <>
            Forgot your password? <QuietLink href="/recovery">Reset it</QuietLink>
          </>
        }
      >
        {submitError && <ErrorBanner>{submitError}</ErrorBanner>}
        <SignInForm
          key={`${flow.id}-${state.version}`}
          ui={flow.ui}
          onSubmit={submit}
          preselect={null}
          offerInstitutions={false}
        />
      </LoginLayout>
    );
  }
  // A refresh asks the person whose Kratos session this browser holds for their
  // password again; the email is fixed [verified-live]. Two ways here:
  //   - Account security, once the session is older than Kratos's privileged
  //     window (kratos.yml, 5 minutes);
  //   - a sign-in (it carries Hydra's challenge) while this browser has a
  //     Kratos session Hydra doesn't remember: one a setup code or a recovery
  //     started, or someone else's after a sign-out that only ended Kratos's.
  //     A Kratos session Hydra remembers signs in without a form.
  const refresh = flow.refresh === true;
  const signIn = !!flow.oauth2_login_challenge;
  const who = refresh ? hiddenIdentifier(flow) : null;
  return (
    <LoginLayout
      eyebrow={refresh && !signIn ? "Account security" : "Secure portal · ready"}
      title={
        refresh && !signIn
          ? "Confirm it's you"
          : refresh
            ? "Welcome back."
            : "Welcome back to HapuTele."
      }
      description={
        refresh ? (
          <>
            {signIn ? "Enter your password to continue" : "Enter your password again to continue"}
            {who && (
              <>
                {" as "}
                <span className="font-medium text-[var(--foreground)]">{who}</span>
              </>
            )}
            .
          </>
        ) : (
          "Sign in with your email address and password."
        )
      }
      footer={
        <>
          {refresh && (
            <>
              Not you? <NotYou />
              <br />
            </>
          )}
          Forgot your password? <QuietLink href="/recovery">Reset it</QuietLink>
          {!refresh && (
            <>
              <br />
              Need access? Contact your administrator.
            </>
          )}
        </>
      }
    >
      {submitError && <ErrorBanner>{submitError}</ErrorBanner>}
      <SignInForm
        key={`${flow.id}-${state.version}`}
        ui={flow.ui}
        onSubmit={submit}
        preselect={preselect}
      />
    </LoginLayout>
  );
}

/**
 * The flow's form (email and password), and under it the institution to sign in
 * with, if the flow offers any (§9.4). Kratos's own provider buttons aren't
 * shown: the institution the email finds, or one chosen from the list, is.
 */
function SignInForm({
  ui,
  onSubmit,
  preselect,
  offerInstitutions = true,
}: {
  ui: UiContainer;
  onSubmit: (values: FlowFormValues | UpdateLoginFlowWithOidcMethod) => Promise<void>;
  // The institution an "SSO required" refusal left to offer at once.
  preselect: string | null;
  offerInstitutions?: boolean;
}) {
  const providers = useMemo(() => oidcProviders(ui), [ui]);
  const sso = offerInstitutions && providers.size > 0;
  // Kratos fills the email back in after a wrong password, and a refresh fixes it.
  const { email, onFieldChange } = useSettledEmail(nodeValue(ui, "identifier"));
  // One submission of the flow at a time, whichever way: the password, or an
  // institution's provider. A second click while one runs is ignored. The ref
  // holds it between a click and the re-render that disables the other way.
  const [pending, setPending] = useState<string | null>(null);
  const pendingRef = useRef<string | null>(null);
  const once = async (what: string, values: FlowFormValues | UpdateLoginFlowWithOidcMethod) => {
    if (pendingRef.current !== null) return;
    pendingRef.current = what;
    setPending(what);
    try {
      await onSubmit(values);
    } finally {
      pendingRef.current = null;
      setPending(null);
    }
  };

  const continueWith = (provider: string, loginHint?: string) =>
    once(provider, {
      method: "oidc",
      provider,
      csrf_token: nodeValue(ui, "csrf_token"),
      ...(loginHint ? { upstream_parameters: { login_hint: loginHint } } : {}),
    });

  return (
    <>
      <FlowForm
        ui={{ ...ui, messages: signInMessages(ui.messages) }}
        onSubmit={(values) => once(PASSWORD, values)}
        busy={pending !== null && pending !== PASSWORD}
        renderOidc={() => null}
        onFieldChange={sso ? onFieldChange : undefined}
      />
      {sso && (
        <InstitutionSignIn
          providers={providers}
          email={email}
          preselect={preselect}
          pending={pending}
          onContinue={continueWith}
        />
      )}
    </>
  );
}

// What `pending` holds while the password form submits; a provider ID otherwise
// (which has no colon).
const PASSWORD = "method:password";

// Kratos's info message on a refresh flow [verified-live].
const CONFIRM_IT_IS_YOU = 1010003;
// Kratos's generic error, 4000001. After an institution sign-in nobody has
// linked, it says "Registration is not allowed because it was disabled"
// [verified-live, SSO-1a]. Other failures of an institution's sign-in (one
// cancelled at the institution, say) come with the same id and their own
// reason, so only that one is replaced.
const GENERIC_ERROR = 4000001;
const REGISTRATION_DISABLED = /registration is not allowed/i;
// The same id, after a Kratos session appeared under the form: "A valid
// session was detected and thus login is not possible." [verified-live on v26.2.0]
const SESSION_DETECTED = /valid session was detected/i;

function sessionAppeared(flow: LoginFlow): boolean {
  return !!flow.ui.messages?.some((m) => m.id === GENERIC_ERROR && SESSION_DETECTED.test(m.text));
}

function signInMessages(messages: UiText[] | undefined): UiText[] | undefined {
  return messages
    ?.filter((m) => m.id !== CONFIRM_IT_IS_YOU) // repeats the description
    .map((m) =>
      m.id === GENERIC_ERROR && REGISTRATION_DISABLED.test(m.text)
        ? { ...m, text: explainError("sso_not_linked") }
        : m,
    );
}

/** The email a refresh flow is fixed to: a hidden `identifier` node. */
function hiddenIdentifier(flow: LoginFlow): string | null {
  for (const node of flow.ui.nodes) {
    const attrs = node.attributes as { name?: unknown; type?: unknown; value?: unknown };
    if (attrs.name === "identifier" && attrs.type === "hidden" && typeof attrs.value === "string") {
      return attrs.value || null;
    }
  }
  return null;
}

/**
 * Someone else's session holds this browser (a shared clinic computer): sign
 * it out completely, app and Kratos, and come back to a blank sign-in.
 */
function NotYou() {
  const { logout } = useAuth();
  const [leaving, setLeaving] = useState(false);
  return (
    <button
      type="button"
      disabled={leaving}
      onClick={() => {
        setLeaving(true);
        void logout();
      }}
      className="font-medium text-[var(--foreground)] underline decoration-[var(--border)] underline-offset-4 transition-colors hover:decoration-[var(--accent)] disabled:opacity-60"
    >
      {leaving ? "Signing out…" : "Sign in as someone else"}
    </button>
  );
}

// The callback's refusals (routers/auth.py), as /login?error=<code>. Copy comes
// from error-codes.ts unless the sign-in screen needs its own; this adds a
// heading, and says whether trying again can help. The code is from the URL,
// so anything else gets the generic refusal, never some other screen's copy.
type Refusal = { title: string; message?: string; retry?: "Try again" };
const REFUSALS: Record<string, Refusal> = {
  account_pending_approval: { title: "Waiting for approval" },
  account_rejected: { title: "Submission not approved" },
  account_disabled: { title: "Account disabled" },
  // An identity no account names: one a password reset replaced (Hydra may
  // remember it), or one whose account was deleted. Its sessions are ended,
  // so signing in again asks for the current password.
  account_not_found: {
    title: "Sign in again",
    message:
      "That sign-in doesn't belong to a HapuTele account any more, perhaps because your password was reset. Sign in again; if it keeps happening, contact your administrator.",
  },
  sign_in_expired: { title: "Sign-in expired" },
  sign_in_failed: { title: "Sign-in didn't finish" },
  identity_unavailable: { title: "Couldn't reach the sign-in service", retry: "Try again" },
  // Its own screen, SsoRequired.
  sso_required: { title: "Sign in with your institution" },
  // The same, for an account that hasn't linked its institution account yet
  // (#263): its own screen, SsoLinkNeeded.
  sso_link_needed: { title: "Link your institution account to continue" },
  // The identity holds an institution link the app didn't accept as the
  // account's (§9.3): only an admin's reset helps.
  sso_link_unrecognised: { title: "Institution sign-in changed" },
};

function SignInRefused({
  code,
  next,
  institution,
}: {
  code: string;
  next: string | null;
  institution: string | null;
}) {
  const known = Object.hasOwn(REFUSALS, code) ? code : "sign_in_failed";
  if (known === "sso_required") return <SsoRequired slug={institution} next={next} />;
  if (known === "sso_link_needed") return <SsoLinkNeeded slug={institution} next={next} />;
  const refusal = REFUSALS[known];
  return (
    <LoginLayout
      eyebrow="Sign in"
      title={refusal.title}
      description={refusal.message ?? explainError(known)}
      footer={
        <>
          Forgot your password? <QuietLink href="/recovery">Reset it</QuietLink>
        </>
      }
    >
      <SignInButton next={next} label={refusal.retry} />
    </LoginLayout>
  );
}

/**
 * The account's institution requires its own sign-in (§9.3), and this one
 * wasn't: a password, most likely. The callback names the institution by its
 * slug, so the page can name it, and the next login form offers it at once.
 */
function SsoRequired({ slug, next }: { slug: string | null; next: string | null }) {
  const institutions = useSsoInstitutions({ enabled: slug !== null });
  const name = slug ? institutions.data?.find((i) => i.slug === slug)?.name : undefined;
  return (
    <LoginLayout
      eyebrow="Sign in"
      title={REFUSALS.sso_required.title}
      description={
        name
          ? `${name} asks you to sign in with your ${name} account, not your HapuTele password. Sign in again and choose “Continue with ${name}”. If it keeps happening, ask your administrator.`
          : explainError("sso_required")
      }
    >
      <SignInButton next={next} onStart={slug ? () => rememberInstitution(slug) : undefined} />
    </LoginLayout>
  );
}

/**
 * The account's institution requires its own sign-in, and the account has no
 * institution account linked (never, or since an admin reset it or moved it):
 * the password was right, but can't sign in (§9.3, #263). The callback ended
 * this sign-in, so nothing is left on a shared computer; "Link your account"
 * signs in to Kratos again with the password (`linkSignInUrl`), back to
 * Account security to link, and "Continue with <name>" then signs in.
 */
function SsoLinkNeeded({ slug, next }: { slug: string | null; next: string | null }) {
  const institutions = useSsoInstitutions({ enabled: slug !== null });
  const name = slug ? institutions.data?.find((i) => i.slug === slug)?.name : undefined;
  // Built in the browser (this page renders only there): it needs this site's address.
  const [href] = useState(() =>
    typeof window === "undefined" ? undefined : linkSignInUrl(slug, next),
  );
  return (
    <LoginLayout
      eyebrow="Sign in"
      title={name ? `Link your ${name} account to continue` : REFUSALS.sso_link_needed.title}
      description={
        name
          ? `${name} asks you to sign in with your ${name} account, and yours isn't linked to HapuTele yet. To link it, enter your password once more, then sign in at ${name}.`
          : explainError("sso_link_needed")
      }
      footer={
        <>
          Forgot your password? <QuietLink href="/recovery">Reset it</QuietLink>
        </>
      }
    >
      <a href={href} className={buttonVariants({ size: "lg", className: "w-full sm:w-fit" })}>
        Link your account
        <ArrowRight
          className="h-4 w-4 transition-transform group-hover:translate-x-1"
          aria-hidden
        />
      </a>
    </LoginLayout>
  );
}

function SignInProblem({ problem, next }: { problem: Problem; next: string | null }) {
  return problem === "looping" ? (
    <LoginLayout
      eyebrow="Sign in"
      title="Sign-in keeps starting over"
      description="Your browser may be blocking this site's cookies. Allow cookies for this site, then sign in again. If it keeps happening, contact your administrator."
    >
      <SignInButton next={next} />
    </LoginLayout>
  ) : (
    <LoginLayout
      eyebrow="Sign in"
      title="Couldn't reach the server"
      description={explainError("network_error")}
    >
      <Button size="lg" className="w-full sm:w-fit" onClick={() => window.location.reload()}>
        <RotateCw className="h-4 w-4" aria-hidden />
        Try again
      </Button>
    </LoginLayout>
  );
}

function SignInButton({
  next,
  label = "Sign in again",
  onStart,
}: {
  next: string | null;
  label?: string;
  onStart?: () => void;
}) {
  const [leaving, setLeaving] = useState(false);
  return (
    <Button
      size="lg"
      disabled={leaving}
      className="w-full sm:w-fit"
      onClick={() => {
        setLeaving(true);
        onStart?.();
        startSignIn(next, { force: true });
      }}
    >
      {leaving ? "Signing in…" : label}
      <ArrowRight className="h-4 w-4 transition-transform group-hover:translate-x-1" aria-hidden />
    </Button>
  );
}

/** The sign-in page's two columns: the content, and the brand graphic. */
function LoginLayout({
  eyebrow,
  title,
  description,
  children,
  footer,
}: {
  eyebrow: string;
  title: string;
  description: ReactNode;
  children: ReactNode;
  footer?: ReactNode;
}) {
  return (
    <main className="relative flex min-h-screen flex-col overflow-hidden">
      {/* Ambient corner glows — felt more than seen */}
      <div className="pointer-events-none absolute inset-0 -z-10">
        <div className="absolute -left-32 top-0 h-[520px] w-[520px] rounded-full bg-[var(--accent)]/[0.04] blur-[150px]" />
        <div className="absolute -right-32 bottom-0 h-[520px] w-[520px] rounded-full bg-[var(--accent-secondary)]/[0.05] blur-[150px]" />
      </div>

      {/* Brand strip */}
      <div className="absolute inset-x-0 top-0 z-10 px-6 py-6 sm:px-8">
        <div className="mx-auto flex max-w-6xl items-center justify-between">
          <BrandLogo />
          <span className="hidden text-xs text-[var(--muted-foreground)] sm:block">
            Telemedicine · Sri Lanka
          </span>
        </div>
      </div>

      {/* Two-column form / graphic — asymmetric 1.1fr / 0.9fr per the design spec */}
      <div className="mx-auto grid w-full max-w-6xl flex-1 items-center gap-12 px-6 py-24 sm:px-8 lg:grid-cols-[1.1fr_0.9fr]">
        <motion.div
          initial="hidden"
          animate="visible"
          variants={staggerTight}
          className="flex flex-col gap-7"
        >
          <motion.div variants={fadeInUp}>
            <SectionLabel pulse>{eyebrow}</SectionLabel>
          </motion.div>

          <motion.h1 variants={fadeInUp} className="text-page-heading">
            {title}
          </motion.h1>

          <motion.div
            variants={fadeInUp}
            className="max-w-md text-clinical-value text-[var(--muted-foreground)]"
          >
            {description}
          </motion.div>

          <motion.div variants={fadeInUp} className="flex w-full max-w-md flex-col gap-4">
            {children}
          </motion.div>

          {footer && (
            <motion.p variants={fadeIn} className="text-sm text-[var(--muted-foreground)]">
              {footer}
            </motion.p>
          )}
        </motion.div>

        {/* Hero graphic — hidden on mobile so the form takes the screen */}
        <div className="hidden lg:block">
          <LoginHeroGraphic />
        </div>
      </div>
      <footer className="px-6 py-3 text-right">
        <AppVersion />
      </footer>
    </main>
  );
}
