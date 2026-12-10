import type { Meta, StoryObj } from "@storybook/nextjs-vite";
import { LoginFlowToJSON, type LoginFlow } from "@ory/client-fetch";
import { http, HttpResponse, type RequestHandler } from "msw";
import { userEvent, within } from "storybook/test";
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
