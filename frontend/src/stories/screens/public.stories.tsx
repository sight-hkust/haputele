import type { Meta, StoryObj } from "@storybook/nextjs-vite";
import { LoginFlowToJSON, type LoginFlow } from "@ory/client-fetch";
import { delay, http, HttpResponse, type RequestHandler } from "msw";
import { expect, userEvent, waitFor, within } from "storybook/test";
import { rememberInstitution } from "@/components/ory/institution-sign-in";
import * as flows from "../ory/flows";
import { Screen } from "../screen";
import { scenario } from "../scenario";

const meta = {
  title: "Screens/Public",
  component: Screen,
  tags: ["!autodocs"],
  parameters: { layout: "fullscreen" },
  argTypes: { path: { control: false } },
} satisfies Meta<typeof Screen>;
export default meta;
type Story = StoryObj<typeof meta>;

// Sign-in (#221) is Kratos's login flow for Hydra's challenge: /login?flow=…
// fetches it from Kratos's public API, which MSW answers on the same-origin
// path Storybook forces (.storybook/main.ts). A right password continues to
// Hydra and the API's callback, which would leave the preview, so these stop
// short of it. The callback's refusals arrive as /login?error=….
const K = flows.KRATOS;
function signInScreen(path: string, handlers: RequestHandler[] = []) {
  const base = scenario({ role: null, path });
  return { ...base, msw: { handlers: [...handlers, ...base.msw.handlers] } };
}
const loginFlow = (flow: LoginFlow) =>
  http.get(`${K}/self-service/login/flows`, () => HttpResponse.json(LoginFlowToJSON(flow)));

export const RoleEntry: Story = { args: { path: "/" }, parameters: scenario() };
export const Login: Story = {
  args: { path: `/login?flow=${flows.signIn.id}` },
  parameters: signInScreen("/login", [loginFlow(flows.signIn)]),
};
export const WrongPassword: Story = {
  args: { path: `/login?flow=${flows.signIn.id}` },
  parameters: signInScreen("/login", [
    loginFlow(flows.signIn),
    http.post(`${K}/self-service/login`, () =>
      HttpResponse.json(LoginFlowToJSON(flows.signInWrongPassword), { status: 400 }),
    ),
  ]),
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await userEvent.type(await canvas.findByLabelText("Email"), flows.EMAIL);
    await userEvent.type(canvas.getByLabelText("Password", { exact: true }), "not-my-password");
    await userEvent.click(canvas.getByRole("button", { name: /^Sign in$/ }));
    await canvas.findByText("Incorrect email or password. Try again.");
  },
};
// Caddy's per-IP limit on sign-in POSTs (plan §3.7): a 429 with no body.
export const SignInRateLimited: Story = {
  args: { path: `/login?flow=${flows.signIn.id}` },
  parameters: signInScreen("/login", [
    loginFlow(flows.signIn),
    http.post(
      `${K}/self-service/login`,
      () => new HttpResponse(null, { status: 429, headers: { "Retry-After": "60" } }),
    ),
  ]),
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await userEvent.type(await canvas.findByLabelText("Email"), flows.EMAIL);
    await userEvent.type(canvas.getByLabelText("Password", { exact: true }), "a-long-passphrase");
    await userEvent.click(canvas.getByRole("button", { name: /^Sign in$/ }));
    await canvas.findByText(
      "Too many attempts right now. Wait a minute, then try again. If it keeps happening, tell your administrator.",
    );
  },
};
export const ConfirmItsYouAfterSetupCode: Story = {
  args: { path: `/login?flow=${flows.signInConfirm.id}` },
  parameters: signInScreen("/login", [loginFlow(flows.signInConfirm)]),
};
export const AccountDisabledAtSignIn: Story = {
  args: { path: `/login?flow=${flows.signIn.id}` },
  parameters: signInScreen("/login", [
    loginFlow(flows.signIn),
    http.post(`${K}/self-service/login`, () =>
      HttpResponse.json(flows.identityDisabled, { status: 401 }),
    ),
  ]),
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await userEvent.type(await canvas.findByLabelText("Email"), flows.EMAIL);
    await userEvent.type(canvas.getByLabelText("Password", { exact: true }), "a-long-passphrase");
    await userEvent.click(canvas.getByRole("button", { name: /^Sign in$/ }));
    await canvas.findByText(/This account has been disabled/);
  },
};
export const DoctorAwaitingApproval: Story = {
  args: { path: "/login?error=account_pending_approval" },
  parameters: signInScreen("/login"),
};
export const DoctorRejected: Story = {
  args: { path: "/login?error=account_rejected" },
  parameters: signInScreen("/login"),
};
export const SignInExpired: Story = {
  args: { path: "/login?error=sign_in_expired" },
  parameters: signInScreen("/login"),
};
export const SignInServiceDown: Story = {
  args: { path: "/login?error=identity_unavailable" },
  parameters: signInScreen("/login"),
};

// Signing in with an institution (#262). The flow lists the institutions'
// providers; the page offers the one the email belongs to, or a list. Choosing
// one posts the flow with method=oidc, and Kratos's 422 would leave the preview
// for the institution's sign-in page, so that post never answers here: the
// story ends on its way there.
let institutionSubmit: unknown = null;
const institutionSubmitNeverAnswers = http.post(`${K}/self-service/login`, async ({ request }) => {
  institutionSubmit = await request.json();
  await delay("infinite");
  return new HttpResponse(null, { status: 500 });
});
// What the page asked discovery, so a story can check no address was sent.
let discoveryQueries: string[] = [];
const recordDiscovery = http.get("/api/auth/sso/discover", ({ request }) => {
  discoveryQueries.push(new URL(request.url).search);
  // Nothing returned: the scenario's handler answers.
});
export const ContinueWithInstitution: Story = {
  args: { path: `/login?flow=${flows.signInWithInstitutions.id}` },
  parameters: signInScreen("/login", [
    loginFlow(flows.signInWithInstitutions),
    recordDiscovery,
    institutionSubmitNeverAnswers,
  ]),
  beforeEach: () => {
    institutionSubmit = null;
    discoveryQueries = [];
  },
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    // Kratos's own provider buttons aren't shown.
    expect(canvas.queryByRole("button", { name: /Sign in with Demo/ })).toBeNull();
    await userEvent.type(await canvas.findByLabelText("Email"), flows.INSTITUTION_EMAIL);
    await userEvent.tab();
    await userEvent.click(
      await canvas.findByRole("button", { name: "Continue with Demo General Hospital" }),
    );
    await waitFor(() =>
      expect(institutionSubmit).toMatchObject({
        method: "oidc",
        provider: "demo-general",
        csrf_token: "storybook-csrf-token",
        upstream_parameters: { login_hint: flows.INSTITUTION_EMAIL },
      }),
    );
    // Discovery was sent the domain alone, never the address.
    expect(discoveryQueries).toEqual(["?domain=example.test"]);
    // One submission at a time: the password form waits.
    expect(canvas.getByRole("button", { name: /^Sign in$/ })).toBeDisabled();
  },
};
// The other way round: while the password is checked, the institution's button
// can't start a second submission of the same flow.
export const SigningInWaitsForThePassword: Story = {
  args: { path: `/login?flow=${flows.signInWithInstitutions.id}` },
  parameters: signInScreen("/login", [
    loginFlow(flows.signInWithInstitutions),
    institutionSubmitNeverAnswers,
  ]),
  beforeEach: () => {
    institutionSubmit = null;
  },
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await userEvent.type(await canvas.findByLabelText("Email"), flows.INSTITUTION_EMAIL);
    await userEvent.tab();
    const institution = await canvas.findByRole("button", {
      name: "Continue with Demo General Hospital",
    });
    await userEvent.type(canvas.getByLabelText("Password", { exact: true }), "a-password-here");
    await userEvent.click(canvas.getByRole("button", { name: /^Sign in$/ }));
    await waitFor(() => expect(institutionSubmit).toMatchObject({ method: "password" }));
    expect(institution).toBeDisabled();
  },
};
// The email finds no institution: a quiet link opens the list, searchable by
// name. Choosing from it sends no login hint; the email wasn't the institution's.
export const ChooseYourInstitution: Story = {
  args: { path: `/login?flow=${flows.signInWithInstitutions.id}` },
  parameters: signInScreen("/login", [
    loginFlow(flows.signInWithInstitutions),
    http.get("/api/auth/sso/institutions", () =>
      HttpResponse.json([
        { name: "Demo Galle Base Hospital", slug: "demo-galle", providerId: "demo-galle" },
        {
          name: "Demo General Hospital",
          slug: "demo-general-hospital",
          providerId: "demo-general",
        },
        { name: "Demo Jaffna Teaching Hospital", slug: "demo-jaffna", providerId: "demo-jaffna" },
        { name: "Demo Kandy Teaching Hospital", slug: "demo-kandy", providerId: "demo-kandy" },
      ]),
    ),
    institutionSubmitNeverAnswers,
  ]),
  beforeEach: () => {
    institutionSubmit = null;
  },
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await userEvent.type(await canvas.findByLabelText("Email"), flows.EMAIL);
    await userEvent.tab();
    await userEvent.click(canvas.getByRole("button", { name: "Sign in with your institution" }));
    const list = await canvas.findByRole("list", { name: "Sign in with your institution" });
    expect(within(list).getAllByRole("button")).toHaveLength(4);
    await userEvent.type(canvas.getByLabelText("Institution name"), "teaching");
    await waitFor(() => expect(within(list).getAllByRole("button")).toHaveLength(2));
    await userEvent.click(
      within(list).getByRole("button", { name: "Demo Kandy Teaching Hospital" }),
    );
    await waitFor(() =>
      expect(institutionSubmit).toMatchObject({ method: "oidc", provider: "demo-kandy" }),
    );
    expect(institutionSubmit).not.toHaveProperty("upstream_parameters");
  },
};
// Back from an institution's sign-in nobody has linked: Kratos's 4000001
// ("Registration is not allowed…") becomes what to do about it.
export const InstitutionNotLinked: Story = {
  args: { path: `/login?flow=${flows.signInNotLinked.id}` },
  parameters: signInScreen("/login", [loginFlow(flows.signInNotLinked)]),
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await canvas.findByText(/^Your institution account isn't linked yet\./);
    expect(canvas.queryByText(/Registration is not allowed/)).toBeNull();
  },
};
// The callback refused a password: the account's institution requires its own
// sign-in (§9.3). It names the institution, which the next form offers.
export const InstitutionSignInRequired: Story = {
  args: { path: "/login?error=sso_required&institution=demo-general-hospital" },
  parameters: signInScreen("/login"),
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await canvas.findByRole("heading", { name: "Sign in with your institution" });
    await canvas.findByText(
      /^Demo General Hospital asks you to sign in with your Demo General Hospital account/,
    );
    await canvas.findByRole("button", { name: /Sign in again/ });
  },
};
// After that refusal's "Sign in again", the form offers the institution at
// once, and still does after a wrong password (the form remounts then).
export const InstitutionStillOfferedAfterAWrongPassword: Story = {
  args: { path: `/login?flow=${flows.signInWithInstitutions.id}` },
  parameters: signInScreen("/login", [
    loginFlow(flows.signInWithInstitutions),
    http.post(`${K}/self-service/login`, () =>
      HttpResponse.json(LoginFlowToJSON(flows.signInWithInstitutionsWrongPassword), {
        status: 400,
      }),
    ),
  ]),
  beforeEach: () => {
    rememberInstitution("demo-general-hospital");
  },
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    const offered = { name: "Continue with Demo General Hospital" };
    await canvas.findByRole("button", offered);
    await userEvent.type(canvas.getByLabelText("Email"), flows.EMAIL);
    await userEvent.type(canvas.getByLabelText("Password", { exact: true }), "not-my-password");
    await userEvent.click(canvas.getByRole("button", { name: /^Sign in$/ }));
    await canvas.findByText("Incorrect email or password. Try again.");
    await canvas.findByRole("button", offered);
  },
};
// The callback refused a password where the institution requires its own
// sign-in, for an account whose sign-in holds no institution account (#263).
// It ended this sign-in, so the person signs in to Kratos again to link.
export const InstitutionLinkNeeded: Story = {
  args: {
    path: "/login?error=sso_link_needed&institution=demo-general-hospital&next=%2Fhealthworker%2Fqueue",
  },
  parameters: signInScreen("/login"),
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await canvas.findByRole("heading", {
      name: "Link your Demo General Hospital account to continue",
    });
    await canvas.findByText(/enter your password once more, then sign in at Demo General Hospital/);
    // The callback ended this sign-in: a plain Kratos sign-in (no Hydra
    // challenge) back to Account security, to link, keeping where it was going.
    const link = canvas.getByRole("link", { name: /Link your account/ });
    const href = new URL(link.getAttribute("href") ?? "", window.location.origin);
    expect(href.pathname).toBe(`${K}/self-service/login/browser`);
    expect([...href.searchParams.keys()]).toEqual(["return_to"]);
    const back = new URL(href.searchParams.get("return_to") ?? "");
    expect(back.origin).toBe(window.location.origin);
    expect(back.pathname).toBe("/settings");
    expect(back.searchParams.get("link")).toBe("demo-general-hospital");
    expect(back.searchParams.get("next")).toBe("/healthworker/queue");
    // Nobody is signed in here any more: nothing to sign out of.
    expect(canvas.queryByRole("button", { name: "Sign in as someone else" })).toBeNull();
  },
};
// "Link your account": Kratos's plain sign-in, which comes back to Account
// security. Only the password: the institution account isn't linked yet.
export const SignInToLink: Story = {
  args: { path: "/login?flow=storybook-sign-in-to-link" },
  parameters: signInScreen("/login", [
    http.get(`${K}/self-service/login/flows`, () =>
      HttpResponse.json(LoginFlowToJSON(flows.signInToLink())),
    ),
  ]),
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await canvas.findByRole("heading", { name: "Link your Demo General Hospital account" });
    await canvas.findByText("Enter your password to link Demo General Hospital.");
    await canvas.findByLabelText("Email");
    await canvas.findByLabelText("Password", { exact: true });
    expect(canvas.queryByRole("button", { name: /Continue with/ })).toBeNull();
    expect(canvas.queryByText(/Sign in with your institution/)).toBeNull();
  },
};
// A Kratos session appeared under the form (another tab signed in): Kratos
// sends the flow back with 4000001 "A valid session was detected"
// [verified-live]. The page starts over rather than showing it; here the loop
// guard is already spent, so it stops at its own page instead of leaving.
export const SignInToLinkStartsOver: Story = {
  args: { path: "/login?flow=storybook-sign-in-to-link" },
  parameters: signInScreen("/login", [
    http.get(`${K}/self-service/login/flows`, () =>
      HttpResponse.json(LoginFlowToJSON(flows.signInToLink())),
    ),
    http.post(`${K}/self-service/login`, () => {
      const flow = flows.signInToLink();
      const reason =
        "A valid session was detected and thus login is not possible. Did you forget to set `?refresh=true`?";
      return HttpResponse.json(
        LoginFlowToJSON({
          ...flow,
          ui: {
            ...flow.ui,
            messages: [{ id: 4000001, type: "error", text: reason, context: { reason } }],
          },
        }),
        { status: 400 },
      );
    }),
  ]),
  beforeEach: () => {
    const now = Date.now();
    sessionStorage.setItem("haputele.sign-in-starts", JSON.stringify(Array(6).fill(now)));
    return () => sessionStorage.removeItem("haputele.sign-in-starts");
  },
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await userEvent.type(await canvas.findByLabelText("Email"), flows.EMAIL);
    await userEvent.type(canvas.getByLabelText("Password", { exact: true }), "a password");
    await userEvent.click(canvas.getByRole("button", { name: "Sign in" }));
    await canvas.findByRole("heading", { name: "Sign-in keeps starting over" });
    expect(canvas.queryByText(/valid session was detected/)).toBeNull();
  },
};
// The callback refused an institution link the app never accepted as the
// account's (§9.3): someone else's, or a changed one. Only an admin can help.
export const InstitutionSignInChanged: Story = {
  args: { path: "/login?error=sso_link_unrecognised" },
  parameters: signInScreen("/login"),
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await canvas.findByRole("heading", { name: "Institution sign-in changed" });
    await canvas.findByText(
      "Your institution sign-in has changed. Ask your administrator to reset it.",
    );
  },
};
export const FirstRunSetup: Story = {
  args: { path: "/setup" },
  parameters: scenario({ role: null, path: "/setup", setupState: "unclaimed" }),
};
// A fresh deploy: the wizard waits for Kratos and Hydra before a claim.
export const FirstRunSetupWaitingForServices: Story = {
  args: { path: "/setup" },
  parameters: scenario({
    role: null,
    path: "/setup",
    setupState: "unclaimed",
    servicesStarting: true,
  }),
};
// Claimed: the sys-admin signs in, or gets a new code with the token.
export const FirstRunSetupClaimed: Story = {
  args: { path: "/setup" },
  parameters: scenario({ role: null, path: "/setup", setupState: "claimed" }),
};
export const NewDoctorOnboarding: Story = {
  args: { path: "/doctor-onboarding/storybook-invite" },
  parameters: scenario({
    role: null,
    path: "/doctor-onboarding/storybook-invite",
    inviteMode: "new",
  }),
};
export const ExpiredDoctorInvite: Story = {
  args: { path: "/doctor-onboarding/storybook-invite" },
  parameters: scenario({
    role: null,
    path: "/doctor-onboarding/storybook-invite",
    inviteMode: "expired",
  }),
};
export const PhoneCapture: Story = {
  args: { path: "/capture/storybook-capture" },
  parameters: scenario({ role: null, path: "/capture/storybook-capture" }),
};
export const ExpiredPhoneCapture: Story = {
  args: { path: "/capture/storybook-capture" },
  parameters: scenario({ role: null, path: "/capture/storybook-capture", captureExpired: true }),
};
export const NotFound: Story = {
  args: { path: "/missing" },
  parameters: scenario({ path: "/missing" }),
};
