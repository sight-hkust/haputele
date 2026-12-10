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
// Hospital. Confirm, and their linked institution account is removed.
export const ResetInstitutionSignIn: Story = {
  args: { path: "/admin/doctors/1" },
  parameters: scenario({ role: "admin" }),
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await canvas.findByRole("heading", { name: "Institution sign-in" });
    await userEvent.click(canvas.getByRole("button", { name: "Reset institution sign-in" }));
    await canvas.findByText(
      /^Unlink their Demo General Hospital sign-in and sign them out everywhere\?/,
    );
    const confirm = canvas.getAllByRole("button", { name: "Reset institution sign-in" });
    await userEvent.click(confirm[confirm.length - 1]);
    await canvas.findByText(
      /^Reset\. Their Demo General Hospital sign-in is unlinked and they're signed out\./,
    );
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
    await userEvent.click(dialog.getByLabelText(/Require sign-in with the institution/));
    await dialog.findByText(warning);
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
