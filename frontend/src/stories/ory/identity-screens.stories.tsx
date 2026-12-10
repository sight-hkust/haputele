import type { Meta, StoryObj } from "@storybook/nextjs-vite";
import { delay, http, HttpResponse, type RequestHandler } from "msw";
import { expect, userEvent, waitFor, within } from "storybook/test";
import { FlowErrorToJSON, RecoveryFlowToJSON, SettingsFlowToJSON } from "@ory/client-fetch";
import type { RecoveryFlow, SettingsFlow } from "@ory/client-fetch";
import RecoveryPage from "@/app/recovery/page";
import SettingsPage from "@/app/settings/page";
import IdentityErrorPage from "@/app/error/page";
import { type ScenarioOptions, scenario } from "../scenario";
import * as flows from "./flows";

const K = flows.KRATOS;

// Pages read ?flow= / ?id= through useSearchParams; MSW answers Kratos's public
// API on the same-origin path Storybook forces (.storybook/main.ts). Successful
// codes and Kratos's own navigations would leave the preview, so these stories
// stop short of them.
function identityScreen(
  path: string,
  query: Record<string, string>,
  handlers: RequestHandler[],
  options: ScenarioOptions = {},
) {
  const base = scenario({ role: null, path, ...options });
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

// Linking an institution account (#263). The flow offers every provider Kratos
// has; the page offers only the account's institution's (Demo General
// Hospital's), which the API names from the Kratos session. Linking posts the
// flow with method=oidc, and Kratos's 422 would leave the preview for the
// institution's sign-in page, so that post never answers here.
let settingsSubmit: unknown = null;
const settingsSubmitNeverAnswers = http.post(`${K}/self-service/settings`, async ({ request }) => {
  settingsSubmit = await request.json();
  await delay("infinite");
  return new HttpResponse(null, { status: 500 });
});
const DEMO_GENERAL = { slug: "demo-general-hospital" };
const passwordCopy = /Password saved|Other devices|new password is saved/;

// After the callback's sso_link_needed: the institution requires its sign-in,
// nothing is linked, and there's no app session, only Kratos's.
export const LinkInstitution: Story = {
  render: () => <SettingsPage />,
  parameters: identityScreen(
    "/settings",
    { flow: flows.settingsInstitutionNotLinked.id },
    [settingsFlow(flows.settingsInstitutionNotLinked), settingsSubmitNeverAnswers],
    { kratosInstitution: { ...DEMO_GENERAL, ssoRequired: true } },
  ),
  beforeEach: () => {
    settingsSubmit = null;
  },
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await canvas.findByRole("heading", { name: "How you sign in" });
    await canvas.findByText(/asks you to sign in with your Demo General Hospital account/);
    // Only the institution's provider: not Kratos's others, nor its labels.
    expect(canvas.queryByRole("button", { name: /Demo Kandy/ })).toBeNull();
    expect(canvas.queryByRole("button", { name: /Unlink/ })).toBeNull();
    await userEvent.click(canvas.getByRole("button", { name: "Link Demo General Hospital" }));
    await waitFor(() =>
      expect(settingsSubmit).toEqual({
        method: "oidc",
        link: "demo-general",
      }),
    );
    // One submission at a time: the password form waits.
    expect(canvas.getByRole("button", { name: "Save" })).toBeDisabled();
  },
};
// Signed in, at an institution that doesn't require its sign-in: unlinking
// answers at once, with its own message, not the password's.
export const UnlinkInstitution: Story = {
  render: () => <SettingsPage />,
  parameters: identityScreen(
    "/settings",
    { flow: flows.settingsInstitutionLinked.id },
    [
      settingsFlow(flows.settingsInstitutionLinked),
      http.post(`${K}/self-service/settings`, async ({ request }) => {
        settingsSubmit = await request.json();
        return HttpResponse.json(SettingsFlowToJSON(flows.settingsJustUnlinked));
      }),
    ],
    { role: "healthworker", kratosInstitution: DEMO_GENERAL },
  ),
  beforeEach: () => {
    settingsSubmit = null;
  },
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await canvas.findByText("Linked");
    await canvas.findByText("You can sign in with “Continue with Demo General Hospital”.");
    // Already signed in to the app: nothing to continue with.
    expect(canvas.queryByRole("button", { name: /Continue with/ })).toBeNull();
    await userEvent.click(canvas.getByRole("button", { name: "Unlink Demo General Hospital" }));
    await canvas.findByText("Demo General Hospital unlinked.");
    expect(settingsSubmit).toEqual({
      method: "oidc",
      unlink: "demo-general",
    });
    await canvas.findByRole("button", { name: "Link Demo General Hospital" });
    expect(canvas.queryByText(passwordCopy)).toBeNull();
    await canvas.findByRole("link", { name: "Back to your dashboard" });
  },
};
// An unlink on an older session: the page left for "Confirm it's you", and
// Kratos finished the unlink before coming back here [verified-live]. The flow
// doesn't say it was an unlink; the page remembered.
export const UnlinkedAfterConfirming: Story = {
  render: () => <SettingsPage />,
  parameters: identityScreen(
    "/settings",
    { flow: flows.settingsJustUnlinked.id },
    [settingsFlow(flows.settingsJustUnlinked)],
    { role: "healthworker", kratosInstitution: DEMO_GENERAL },
  ),
  beforeEach: () => {
    sessionStorage.setItem(
      "haputele.settings.leftWith",
      JSON.stringify({ flowId: flows.settingsJustUnlinked.id, submitted: "unlink" }),
    );
  },
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await canvas.findByText("Demo General Hospital unlinked.");
    expect(canvas.queryByText(passwordCopy)).toBeNull();
    // Remembered once.
    expect(sessionStorage.getItem("haputele.settings.leftWith")).toBeNull();
  },
};
// An institution with two providers, both linked: unlinking one leaves the
// other's Unlink, and the message says what was done, not what's left.
export const UnlinkOneOfTwo: Story = {
  render: () => <SettingsPage />,
  parameters: identityScreen(
    "/settings",
    { flow: flows.settingsTwoLinked.id },
    [
      settingsFlow(flows.settingsTwoLinked),
      http.post(`${K}/self-service/settings`, async ({ request }) => {
        settingsSubmit = await request.json();
        return HttpResponse.json(SettingsFlowToJSON(flows.settingsOneOfTwoUnlinked));
      }),
    ],
    {
      role: "healthworker",
      kratosInstitution: { ...DEMO_GENERAL, providerIds: ["demo-general", "demo-general-2"] },
    },
  ),
  beforeEach: () => {
    settingsSubmit = null;
  },
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    const unlinks = await canvas.findAllByRole("button", { name: "Unlink Demo General Hospital" });
    expect(unlinks).toHaveLength(2);
    await userEvent.click(unlinks[0]);
    await canvas.findByText("Demo General Hospital unlinked.");
    expect(settingsSubmit).toEqual({ method: "oidc", unlink: "demo-general" });
    expect(canvas.getAllByRole("button", { name: "Unlink Demo General Hospital" })).toHaveLength(1);
    expect(canvas.queryByText("Demo General Hospital linked.")).toBeNull();
  },
};
// Back from "Link your account" on /login (after `sso_link_needed`): Kratos's
// sign-in returns to /settings?link=…&next=…, and the link starts at once.
const settingsNew = (flow: SettingsFlow) =>
  http.get(`${K}/self-service/settings/browser`, () => HttpResponse.json(SettingsFlowToJSON(flow)));
// Kratos's 422 would send the browser to the institution; here, to a fragment
// of this page, so the story stays to look at what the page kept.
export const LinkOnArrival: Story = {
  render: () => <SettingsPage />,
  parameters: identityScreen(
    "/settings",
    { link: DEMO_GENERAL.slug, next: "/healthworker/queue" },
    [
      settingsNew(flows.settingsInstitutionNotLinked),
      http.post(`${K}/self-service/settings`, async ({ request }) => {
        settingsSubmit = await request.json();
        return HttpResponse.json(
          {
            error: { id: "browser_location_change_required", code: 422 },
            redirect_browser_to: "#institution-sign-in",
          },
          { status: 422 },
        );
      }),
    ],
    { kratosInstitution: { ...DEMO_GENERAL, ssoRequired: true } },
  ),
  beforeEach: () => {
    settingsSubmit = null;
    sessionStorage.removeItem("haputele.settings.leftWith");
  },
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    // Nothing clicked: on to the institution's sign-in page.
    await waitFor(() => expect(settingsSubmit).toEqual({ method: "oidc", link: "demo-general" }));
    await waitFor(() =>
      expect(canvas.getByRole("button", { name: "Link Demo General Hospital" })).toBeDisabled(),
    );
    // Kept with this flow for "Continue with Demo General Hospital", once
    // back on it; no other flow reads it.
    const left = JSON.parse(sessionStorage.getItem("haputele.settings.leftWith") ?? "null");
    expect(left).toEqual({
      flowId: flows.settingsInstitutionNotLinked.id,
      submitted: "link",
      next: "/healthworker/queue",
    });
  },
};
// Came to link, but Kratos offers none of the institution's providers (not
// loaded yet): say so, rather than show only the password form.
export const LinkUnavailable: Story = {
  render: () => <SettingsPage />,
  parameters: identityScreen(
    "/settings",
    { link: DEMO_GENERAL.slug },
    [settingsNew(flows.settingsPassword), settingsSubmitNeverAnswers],
    { kratosInstitution: { ...DEMO_GENERAL, ssoRequired: true } },
  ),
  beforeEach: () => {
    settingsSubmit = null;
  },
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await canvas.findByText(
      "Your Demo General Hospital account can’t be linked right now. Ask your administrator.",
    );
    expect(canvas.getByRole("heading", { level: 1 })).toHaveTextContent("How you sign in");
    expect(canvas.queryByRole("button", { name: /Link/ })).toBeNull();
    await canvas.findByRole("button", { name: "Save" });
    expect(settingsSubmit).toBeNull();
  },
};
// The Kratos session ended under the page (another tab signed out): the
// institution's lookup says so, and the page says sign in, not "reload".
export const SettingsSessionEnded: Story = {
  render: () => <SettingsPage />,
  parameters: identityScreen(
    "/settings",
    { flow: flows.settingsInstitutionNotLinked.id },
    [
      settingsFlow(flows.settingsInstitutionNotLinked),
      http.get("/api/auth/kratos/institution", () =>
        HttpResponse.json({ error: "no_kratos_session" }, { status: 401 }),
      ),
    ],
    { kratosInstitution: DEMO_GENERAL },
  ),
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await canvas.findByRole("heading", { name: "Sign in to change your password" });
    expect(canvas.queryByText(/Reload the page/)).toBeNull();
  },
};
// Where the institution requires its sign-in, only an admin unlinks it
// ("Reset institution sign-in").
export const UnlinkHiddenWhenRequired: Story = {
  render: () => <SettingsPage />,
  parameters: identityScreen(
    "/settings",
    { flow: flows.settingsInstitutionLinked.id },
    [settingsFlow(flows.settingsInstitutionLinked)],
    { role: "healthworker", kratosInstitution: { ...DEMO_GENERAL, ssoRequired: true } },
  ),
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await canvas.findByText("Linked");
    await canvas.findByText(
      /If your Demo General Hospital account changes, ask your administrator\./,
    );
    expect(canvas.queryByRole("button", { name: /Unlink/ })).toBeNull();
    expect(canvas.queryByRole("button", { name: /Link Demo/ })).toBeNull();
    // The password form is still there.
    await canvas.findByRole("button", { name: "Save" });
  },
};
// Back from the institution's sign-in page, linked, with no app session yet (a
// sign-in sent to link first): its own message, and on to sign in with it.
let kratosSignOuts = 0;
export const InstitutionLinked: Story = {
  render: () => <SettingsPage />,
  parameters: identityScreen(
    "/settings",
    { flow: flows.settingsJustLinked.id },
    [
      settingsFlow(flows.settingsJustLinked),
      // Signing in leaves the preview; stop on the way, ending Kratos's session.
      http.post("/api/auth/kratos/sign-out", async () => {
        kratosSignOuts += 1;
        await delay("infinite");
        return new HttpResponse(null, { status: 204 });
      }),
    ],
    { kratosInstitution: { ...DEMO_GENERAL, ssoRequired: true } },
  ),
  beforeEach: () => {
    kratosSignOuts = 0;
  },
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await canvas.findByText("Demo General Hospital linked.");
    expect(canvas.queryByText(passwordCopy)).toBeNull();
    expect(canvas.getByRole("heading", { level: 1 })).toHaveTextContent("How you sign in");
    await userEvent.click(
      await canvas.findByRole("button", { name: "Continue with Demo General Hospital" }),
    );
    await waitFor(() => expect(kratosSignOuts).toBe(1));
    expect(
      canvas.getByRole("button", { name: "Continue with Demo General Hospital" }),
    ).toBeDisabled();
  },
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
