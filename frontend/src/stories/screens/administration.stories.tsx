import type { Meta, StoryObj } from "@storybook/nextjs-vite";
import { expect, screen, userEvent, within } from "storybook/test";
import { Screen } from "../screen";
import { scenario } from "../scenario";

const meta = {
  title: "Screens/Administration",
  component: Screen,
  tags: ["!autodocs"],
  parameters: { layout: "fullscreen" },
  argTypes: { path: { control: false } },
} satisfies Meta<typeof Screen>;
export default meta;
type Story = StoryObj<typeof meta>;

export const DoctorRoster: Story = {
  args: { path: "/admin" },
  parameters: scenario({ role: "admin" }),
};
export const EmptyDoctorRoster: Story = {
  args: { path: "/admin" },
  parameters: scenario({ role: "admin", empty: true }),
};
export const DoctorRosterError: Story = {
  args: { path: "/admin" },
  parameters: scenario({ role: "admin", error: true }),
};
export const InviteDoctor: Story = {
  args: { path: "/admin/doctors/new" },
  parameters: scenario({ role: "admin" }),
};
export const DoctorProfile: Story = {
  args: { path: "/admin/doctors/1" },
  parameters: scenario({ role: "admin" }),
};
// "Reset institution sign-in" (#262): the doctor belongs to Demo General
// Hospital. Confirm, and their linked institution account is removed, so
// they're no longer linked (#273).
export const ResetInstitutionSignIn: Story = {
  args: { path: "/admin/doctors/1" },
  parameters: scenario({ role: "admin" }),
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await canvas.findByRole("heading", { name: "Institution sign-in" });
    await canvas.findByText("Linked");
    await userEvent.click(canvas.getByRole("button", { name: "Reset institution sign-in" }));
    await canvas.findByText(
      /^Unlink their Demo General Hospital sign-in and sign them out everywhere\?/,
    );
    const confirm = canvas.getAllByRole("button", { name: "Reset institution sign-in" });
    await userEvent.click(confirm[confirm.length - 1]);
    await canvas.findByText(
      /^Reset\. Their Demo General Hospital sign-in is unlinked and they're signed out\./,
    );
    await canvas.findByText("Not linked yet");
  },
};
// Choosing another institution says, before saving, that it unlinks their
// institution sign-in (#262).
export const ChangeDoctorInstitution: Story = {
  args: { path: "/admin/doctors/1" },
  parameters: scenario({ role: "admin" }),
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    const select = await canvas.findByRole("combobox", { name: "Institution" });
    await canvas.findByRole("option", { name: "Demo Teaching Hospital" });
    expect(canvas.queryByText(/^Saving unlinks their institution sign-in/)).toBeNull();
    await userEvent.selectOptions(select, "Demo Teaching Hospital");
    await canvas.findByText("Saving unlinks their institution sign-in, if they linked one.");
  },
};
export const AwaitingApproval: Story = {
  args: { path: "/admin/doctors/1" },
  parameters: scenario({ role: "admin", doctorStatus: "awaiting_approval" }),
};
export const AwaitingSetup: Story = {
  args: { path: "/admin/doctors/1" },
  parameters: scenario({ role: "admin", doctorStatus: "awaiting_setup" }),
};
export const RejectedApplication: Story = {
  args: { path: "/admin/doctors/1" },
  parameters: scenario({ role: "admin", doctorStatus: "rejected" }),
};
export const HealthworkerAccounts: Story = {
  args: { path: "/admin/healthworkers" },
  parameters: scenario({ role: "admin" }),
};
export const SystemConfiguration: Story = {
  args: { path: "/sysadmin" },
  parameters: scenario({ role: "sys-admin" }),
};
// Just after first-run setup: no team yet, so the getting-started checklist shows.
export const SystemGettingStarted: Story = {
  args: { path: "/sysadmin" },
  parameters: scenario({ role: "sys-admin", empty: true }),
};
export const SystemConfigurationError: Story = {
  args: { path: "/sysadmin" },
  parameters: scenario({ role: "sys-admin", error: true }),
};
export const AllAccounts: Story = {
  args: { path: "/sysadmin/accounts" },
  parameters: scenario({ role: "sys-admin" }),
};
// Whether someone has linked their institution account (#273), on their panel
// next to "Reset institution sign-in". demo.admin and the doctor belong to Demo
// General Hospital.
const openPanel = async (canvasElement: HTMLElement, login: RegExp) => {
  const canvas = within(canvasElement);
  await userEvent.click(await canvas.findByRole("button", { name: login }));
  await canvas.findByRole("heading", { name: "Institution sign-in" });
  return canvas;
};
const ADMIN_ROW = /^demo\.admin@example\.test/;
const DOCTOR_ROW = /^doctor@example\.test/;
export const AccountInstitutionLinked: Story = {
  args: { path: "/sysadmin/accounts" },
  parameters: scenario({ role: "sys-admin" }),
  play: async ({ canvasElement }) => {
    const canvas = await openPanel(canvasElement, ADMIN_ROW);
    await canvas.findByText("Linked");
    await canvas.findByText("They can sign in with their Demo General Hospital account.");
  },
};
export const AccountInstitutionNotLinked: Story = {
  args: { path: "/sysadmin/accounts" },
  parameters: scenario({ role: "sys-admin", signInStates: { "demo.admin": "not_linked" } }),
  play: async ({ canvasElement }) => {
    const canvas = await openPanel(canvasElement, ADMIN_ROW);
    await canvas.findByText("Not linked yet");
    await canvas.findByText(
      "Ask them to sign in and link their Demo General Hospital account on the Account security page.",
    );
    expect(canvas.queryByText("Linked")).toBeNull();
  },
};
// A link that isn't theirs, or changed: reset it, and they're not linked.
export const AccountInstitutionNeedsReset: Story = {
  args: { path: "/sysadmin/accounts" },
  parameters: scenario({ role: "sys-admin", signInStates: { "demo.admin": "needs_reset" } }),
  play: async ({ canvasElement }) => {
    const canvas = await openPanel(canvasElement, ADMIN_ROW);
    await canvas.findByText("Needs a reset");
    await canvas.findByText(
      "Their Demo General Hospital sign-in has changed, so it won't work. Reset it, then ask them to link their Demo General Hospital account again.",
    );
    await userEvent.click(canvas.getByRole("button", { name: "Reset institution sign-in" }));
    const confirm = await canvas.findAllByRole("button", { name: "Reset institution sign-in" });
    await userEvent.click(confirm[confirm.length - 1]);
    await canvas.findByText(/^Reset\. Their Demo General Hospital sign-in is unlinked/);
    await canvas.findByText("Not linked yet");
    expect(canvas.queryByText("Needs a reset")).toBeNull();
  },
};
// Kratos didn't answer: say so, and offer to look again.
export const AccountInstitutionUnknown: Story = {
  args: { path: "/sysadmin/accounts" },
  parameters: scenario({ role: "sys-admin", signInStates: { "demo.admin": "unknown" } }),
  play: async ({ canvasElement }) => {
    const canvas = await openPanel(canvasElement, ADMIN_ROW);
    await canvas.findByText("Couldn't check their Demo General Hospital sign-in right now.");
    await canvas.findByRole("button", { name: "Check again" });
  },
};
// The server failing reads the same: it may pass, so offer to look again.
export const AccountInstitutionServerError: Story = {
  args: { path: "/sysadmin/accounts" },
  parameters: scenario({
    role: "sys-admin",
    signInErrors: { "demo.admin": { status: 503, code: "identity_unavailable" } },
  }),
  play: async ({ canvasElement }) => {
    const canvas = await openPanel(canvasElement, ADMIN_ROW);
    // Retried once before it gives up.
    await canvas.findByText(
      "Couldn't check their Demo General Hospital sign-in right now.",
      undefined,
      {
        timeout: 5000,
      },
    );
    await canvas.findByRole("button", { name: "Check again" });
  },
};
// A refusal (here, the account was deleted meanwhile) says why: looking again
// won't help.
export const AccountInstitutionRefused: Story = {
  args: { path: "/sysadmin/accounts" },
  parameters: scenario({
    role: "sys-admin",
    signInErrors: { "demo.admin": { status: 404, code: "account_not_found" } },
  }),
  play: async ({ canvasElement }) => {
    const canvas = await openPanel(canvasElement, ADMIN_ROW);
    await canvas.findByText("That account no longer exists.");
    expect(canvas.queryByText(/^Couldn't check/)).toBeNull();
    expect(canvas.queryByRole("button", { name: "Check again" })).toBeNull();
  },
};
// No setup code used yet: there's no sign-in to link from, so don't ask them to.
export const AccountInstitutionNotSetUp: Story = {
  args: { path: "/sysadmin/accounts" },
  parameters: scenario({ role: "sys-admin", signInStates: { "demo.admin": "not_set_up" } }),
  play: async ({ canvasElement }) => {
    const canvas = await openPanel(canvasElement, ADMIN_ROW);
    await canvas.findByText("Not set up yet");
    await canvas.findByText(
      "They haven't set up their account yet. Once they have, they can link their Demo General Hospital account on the Account security page.",
    );
    expect(canvas.queryByText(/^Ask them to sign in/)).toBeNull();
  },
};
export const DoctorInstitutionLinked: Story = {
  args: { path: "/sysadmin/accounts" },
  parameters: scenario({ role: "sys-admin" }),
  play: async ({ canvasElement }) => {
    const canvas = await openPanel(canvasElement, DOCTOR_ROW);
    await canvas.findByText("Linked");
    await canvas.findByText("They can sign in with their Demo General Hospital account.");
  },
};
export const DoctorInstitutionNotLinked: Story = {
  args: { path: "/sysadmin/accounts" },
  parameters: scenario({ role: "sys-admin", signInStates: { "demo.doctor": "not_linked" } }),
  play: async ({ canvasElement }) => {
    const canvas = await openPanel(canvasElement, DOCTOR_ROW);
    await canvas.findByText("Not linked yet");
    await canvas.findByText(
      "Ask them to sign in and link their Demo General Hospital account on the Account security page.",
    );
  },
};
export const DoctorInstitutionNeedsReset: Story = {
  args: { path: "/sysadmin/accounts" },
  parameters: scenario({ role: "sys-admin", signInStates: { "demo.doctor": "needs_reset" } }),
  play: async ({ canvasElement }) => {
    const canvas = await openPanel(canvasElement, DOCTOR_ROW);
    await canvas.findByText("Needs a reset");
    await canvas.findByText(/^Their Demo General Hospital sign-in has changed, so it won't work\./);
    await canvas.findByRole("button", { name: "Reset institution sign-in" });
  },
};
export const EmptyAccounts: Story = {
  args: { path: "/sysadmin/accounts" },
  parameters: scenario({ role: "sys-admin", empty: true }),
};
// Institutions (#261): one provider set up on the server, one not yet.
export const Institutions: Story = {
  args: { path: "/sysadmin/institutions" },
  parameters: scenario({ role: "sys-admin" }),
};
// Turning "Require sign-in with the institution" on says, before saving, that
// everyone there is signed out (#262).
export const RequireInstitutionSignIn: Story = {
  args: { path: "/sysadmin/institutions" },
  parameters: scenario({ role: "sys-admin" }),
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await userEvent.click(
      await canvas.findByRole("button", { name: "Edit Demo General Hospital" }),
    );
    const dialog = within(await screen.findByRole("dialog"));
    const warning =
      "Everyone at Demo General Hospital will be signed out and must sign in with Demo General Hospital.";
    expect(dialog.queryByText(warning)).toBeNull();
    expect(dialog.queryByText(/linked\./)).toBeNull();
    await userEvent.click(dialog.getByLabelText(/Require sign-in with the institution/));
    await dialog.findByText(warning);
    // Who has linked (#273), asked for only now: both of its people have.
    await dialog.findByText("2 of 2 linked.");
    await dialog.findByText("Everyone can sign in with Demo General Hospital.");
  },
};
// Not everyone has linked (#273): the form says how many will need to before
// the requirement goes on.
export const InstitutionNotReadyToRequire: Story = {
  args: { path: "/sysadmin/institutions" },
  parameters: scenario({
    role: "sys-admin",
    signInStates: { "demo.admin": "needs_reset", "demo.doctor": "not_linked" },
  }),
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await userEvent.click(
      await canvas.findByRole("button", { name: "Edit Demo General Hospital" }),
    );
    const dialog = within(await screen.findByRole("dialog"));
    await userEvent.click(dialog.getByLabelText(/Require sign-in with the institution/));
    await dialog.findByText("0 of 2 linked.");
    await dialog.findByText("1 will need to link before they can sign in.");
    await dialog.findByText("1 needs their institution sign-in reset before they can sign in.");
    expect(dialog.queryByText(/^Everyone can sign in/)).toBeNull();
  },
};
// Someone who can't sign in yet (no setup code used) doesn't hold it up, and is
// mentioned apart.
export const InstitutionReadyExceptNotSetUp: Story = {
  args: { path: "/sysadmin/institutions" },
  parameters: scenario({ role: "sys-admin", signInStates: { "demo.doctor": "not_set_up" } }),
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await userEvent.click(
      await canvas.findByRole("button", { name: "Edit Demo General Hospital" }),
    );
    const dialog = within(await screen.findByRole("dialog"));
    await userEvent.click(dialog.getByLabelText(/Require sign-in with the institution/));
    await dialog.findByText("1 of 1 linked.");
    await dialog.findByText("Everyone can sign in with Demo General Hospital.");
    await dialog.findByText("Not counted: 1 who hasn't set up their account yet or is disabled.");
  },
};
export const EmptyInstitutions: Story = {
  args: { path: "/sysadmin/institutions" },
  parameters: scenario({ role: "sys-admin", empty: true }),
};
export const InstitutionsError: Story = {
  args: { path: "/sysadmin/institutions" },
  parameters: scenario({ role: "sys-admin", error: true }),
};
export const OperatorDoctorInvite: Story = {
  args: { path: "/sysadmin/doctors/new" },
  parameters: scenario({ role: "sys-admin" }),
};
export const OperatorManualDoctor: Story = {
  args: { path: "/sysadmin/doctors/new?mode=manual" },
  parameters: scenario({ role: "sys-admin" }),
};
