import type { Meta, StoryObj } from "@storybook/nextjs-vite";
import { http, HttpResponse, type RequestHandler } from "msw";
import { userEvent, within } from "storybook/test";
import { FlowErrorToJSON, RecoveryFlowToJSON, SettingsFlowToJSON } from "@ory/client-fetch";
import type { RecoveryFlow, SettingsFlow } from "@ory/client-fetch";
import RecoveryPage from "@/app/recovery/page";
import SettingsPage from "@/app/settings/page";
import IdentityErrorPage from "@/app/error/page";
import { scenario } from "../scenario";
import * as flows from "./flows";

const K = flows.KRATOS;

// Pages read ?flow= / ?id= through useSearchParams; MSW answers Kratos's public
// API on the same-origin path Storybook forces (.storybook/main.ts). Successful
// codes and Kratos's own navigations would leave the preview, so these stories
// stop short of them.
function identityScreen(path: string, query: Record<string, string>, handlers: RequestHandler[]) {
  const base = scenario({ role: null, path });
  return {
    ...base,
    layout: "fullscreen",
    nextjs: { ...base.nextjs, navigation: { ...base.nextjs.navigation, query } },
    msw: { handlers: [...handlers, ...base.msw.handlers] },
  };
}

const recoveryFlow = (flow: RecoveryFlow) =>
  http.get(`${K}/self-service/recovery/flows`, () => HttpResponse.json(RecoveryFlowToJSON(flow)));
const settingsFlow = (flow: SettingsFlow) =>
  http.get(`${K}/self-service/settings/flows`, () => HttpResponse.json(SettingsFlowToJSON(flow)));

const meta = {
  title: "Screens/Identity",
  component: RecoveryPage,
  tags: ["!autodocs"],
  parameters: { layout: "fullscreen" },
} satisfies Meta<typeof RecoveryPage>;
export default meta;
type Story = StoryObj<typeof meta>;

export const SetupCodeLink: Story = {
  parameters: identityScreen("/recovery", { flow: flows.setupCode.id }, [
    recoveryFlow(flows.setupCode),
    http.post(`${K}/self-service/recovery`, () =>
      HttpResponse.json(RecoveryFlowToJSON(flows.setupCodeWrong)),
    ),
  ]),
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await userEvent.type(await canvas.findByLabelText("6-digit code"), "000000");
    await userEvent.click(canvas.getByRole("button", { name: "Continue" }));
    await canvas.findByText(/wrong or has already been used/);
  },
};
export const RecoveryCheckEmail: Story = {
  parameters: identityScreen("/recovery", { flow: flows.recoveryCodeSent.id }, [
    recoveryFlow(flows.recoveryCodeSent),
  ]),
};
export const RecoveryEnterEmail: Story = {
  parameters: identityScreen("/recovery", { flow: flows.recoveryEmail.id }, [
    recoveryFlow(flows.recoveryEmail),
  ]),
};
export const ExpiredSetupCode: Story = {
  parameters: identityScreen("/recovery", { flow: "storybook-expired" }, [
    http.get(`${K}/self-service/recovery/flows`, () =>
      HttpResponse.json(flows.expired, { status: 410 }),
    ),
  ]),
};
export const BrokenSetupLink: Story = {
  parameters: identityScreen("/recovery", { flow: "storybook-broken" }, [
    http.get(`${K}/self-service/recovery/flows`, () =>
      HttpResponse.json(flows.notFound, { status: 404 }),
    ),
  ]),
};
// Recovery starts by fetch: while someone's Kratos session is alive, Kratos
// answers 400 session_already_available. The app's API ends that session;
// after that, recovery starts normally.
let otherSessionAlive = true;
export const SomeoneElseSignedIn: Story = {
  parameters: identityScreen("/recovery", {}, [
    http.get(`${K}/self-service/recovery/browser`, () =>
      otherSessionAlive
        ? HttpResponse.json(
            {
              error: {
                id: "session_already_available",
                code: 400,
                status: "Bad Request",
                message: "A valid session was detected and thus recovery is not possible.",
              },
            },
            { status: 400 },
          )
        : HttpResponse.json(RecoveryFlowToJSON(flows.recoveryEmail)),
    ),
    recoveryFlow(flows.recoveryEmail),
    http.post("/api/auth/kratos/sign-out", () => {
      otherSessionAlive = false;
      return new HttpResponse(null, { status: 204 });
    }),
  ]),
  beforeEach: () => {
    otherSessionAlive = true;
  },
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await canvas.findByText("Someone is signed in here");
    await userEvent.click(canvas.getByRole("button", { name: "Sign out and continue" }));
    await canvas.findByRole("button", { name: /Send|Continue/ });
  },
};
export const ChoosePasswordAfterCode: Story = {
  render: () => <SettingsPage />,
  parameters: identityScreen("/settings", { flow: flows.settingsAfterCode.id }, [
    settingsFlow(flows.settingsAfterCode),
    http.post(`${K}/self-service/settings`, () =>
      HttpResponse.json(SettingsFlowToJSON(flows.settingsBreached), { status: 400 }),
    ),
  ]),
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await userEvent.type(await canvas.findByLabelText("Password"), "password123");
    await userEvent.click(canvas.getByRole("button", { name: "Save" }));
    await canvas.findByText(/known data breach/);
  },
};
export const PasswordSaved: Story = {
  render: () => <SettingsPage />,
  parameters: identityScreen("/settings", { flow: flows.settingsSaved.id }, [
    settingsFlow(flows.settingsSaved),
  ]),
};
// Someone who came with a setup code took longer than Kratos's 5-minute window.
// They have no password to confirm, so they start over. (Anyone else follows
// Kratos to /login's "Confirm it's you", which would leave the preview.)
export const SetupCodeTimedOut: Story = {
  render: () => <SettingsPage />,
  parameters: identityScreen("/settings", { flow: flows.settingsAfterCode.id }, [
    settingsFlow(flows.settingsAfterCode),
    http.post(`${K}/self-service/settings`, () =>
      HttpResponse.json(flows.refreshRequired, { status: 403 }),
    ),
  ]),
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await userEvent.type(await canvas.findByLabelText("Password"), "a-long-new-passphrase");
    await userEvent.click(canvas.getByRole("button", { name: "Save" }));
    await canvas.findByRole("heading", { name: "Confirm it's you" });
  },
};
export const SettingsSignedOut: Story = {
  render: () => <SettingsPage />,
  parameters: identityScreen("/settings", {}, [
    http.get(`${K}/self-service/settings/browser`, () =>
      HttpResponse.json(flows.noSession, { status: 401 }),
    ),
  ]),
};

export const KratosError: Story = {
  render: () => <IdentityErrorPage />,
  parameters: identityScreen("/error", { id: flows.flowErrorReturnTo.id }, [
    http.get(`${K}/self-service/errors`, () =>
      HttpResponse.json(FlowErrorToJSON(flows.flowErrorReturnTo)),
    ),
  ]),
};
export const HydraError: Story = {
  render: () => <IdentityErrorPage />,
  parameters: identityScreen(
    "/error",
    {
      error: "request_forbidden",
      error_description: "The request is not allowed.",
    },
    [],
  ),
};
