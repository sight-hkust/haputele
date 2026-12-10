import type { Meta, StoryObj } from "@storybook/nextjs-vite";
import { expect, fn, userEvent, waitFor, within } from "storybook/test";
import { FlowForm } from "@/components/ory/flow-form";
import { scenario } from "../scenario";
import * as flows from "./flows";

const meta = {
  title: "Identity/FlowForm",
  component: FlowForm,
  tags: ["autodocs"],
  args: { ui: flows.setupCode.ui, onSubmit: fn() },
  parameters: {
    ...scenario({ role: null, path: "/recovery" }),
    controls: { disable: true },
    docs: {
      description: {
        component:
          "Renders a Kratos flow's UI nodes: hidden csrf_token, text, email and password inputs, and submit buttons, with flow-level and field-level messages. Message ids map to HapuTele copy through error-codes.ts (`kratos_<id>`); ids without copy show Kratos's own English. Only the pressed button is submitted, so “Send a new code” posts `email` while “Continue” posts `method=code`. The fixtures are shapes captured from Kratos v26.2.0 with synthetic values; onSubmit receives the posted values.",
      },
    },
  },
  decorators: [
    (Story) => (
      <div className="w-full max-w-md">
        <Story />
      </div>
    ),
  ],
} satisfies Meta<typeof FlowForm>;
export default meta;
type Story = StoryObj<typeof meta>;

export const SetupCode: Story = {
  play: async ({ canvasElement, args }) => {
    const canvas = within(canvasElement);
    await userEvent.type(canvas.getByLabelText("6-digit code"), "430847");
    await userEvent.click(canvas.getByRole("button", { name: "Continue" }));
    await waitFor(() =>
      expect(args.onSubmit).toHaveBeenCalledWith({ code: "430847", method: "code" }),
    );
  },
};
export const SetupCodeWrong: Story = { args: { ui: flows.setupCodeWrong.ui } };
export const RecoveryEmail: Story = { args: { ui: flows.recoveryEmail.ui } };
export const RecoveryEmailInvalid: Story = { args: { ui: flows.recoveryEmailInvalid.ui } };
export const RecoveryCodeSent: Story = {
  args: { ui: flows.recoveryCodeSent.ui },
  play: async ({ canvasElement, args }) => {
    // Resending posts the address and skips the required code field.
    await userEvent.click(within(canvasElement).getByRole("button", { name: "Send a new code" }));
    await waitFor(() =>
      expect(args.onSubmit).toHaveBeenCalledWith(
        expect.objectContaining({ email: flows.EMAIL, method: "code" }),
      ),
    );
  },
};
export const RecoveryCodeWrong: Story = { args: { ui: flows.recoveryCodeWrong.ui } };
export const TooManyAttemptsUnmappedMessage: Story = {
  args: { ui: flows.recoveryTooManyAttempts.ui },
};
export const SetupCodeExpired: Story = { args: { ui: flows.setupCodeExpired.ui } };
export const NewPasswordAfterCode: Story = { args: { ui: flows.settingsAfterCode.ui } };
export const PasswordBreached: Story = { args: { ui: flows.settingsBreached.ui } };
export const PasswordTooSimilar: Story = { args: { ui: flows.settingsTooSimilar.ui } };
export const PasswordTooShort: Story = { args: { ui: flows.settingsTooShort.ui } };
export const PasswordSaved: Story = { args: { ui: flows.settingsSaved.ui } };
export const InstitutionButtonsSeam: Story = {
  args: { ui: flows.loginWithInstitutions.ui },
  parameters: {
    docs: {
      description: {
        story:
          "A login flow with an `oidc` provider button, as dev's `dev-clinic` provider produces (docker-compose.sso.yml), shows where institutional SSO (§9) plugs in: FlowForm hands `oidc` nodes to `renderOidc`, which defaults to plain secondary buttons, and shows them after the primary action, behind an “or”.",
      },
    },
  },
};
export const EnterSignsInWithThePassword: Story = {
  args: { ui: flows.loginWithInstitutions.ui },
  parameters: {
    docs: {
      description: {
        story:
          "Enter in the password field submits the form's first submit button. Kratos lists the institution's button first, so FlowForm renders it after the primary action: Enter posts `method=password`, never `provider=<id>`.",
      },
    },
  },
  play: async ({ canvasElement, args }) => {
    const canvas = within(canvasElement);
    await userEvent.type(canvas.getByLabelText("Password"), "a-long-enough-password-1{Enter}");
    await waitFor(() => expect(args.onSubmit).toHaveBeenCalledTimes(1));
    expect(args.onSubmit).toHaveBeenCalledWith(
      expect.objectContaining({
        identifier: flows.EMAIL,
        password: "a-long-enough-password-1",
        method: "password",
      }),
    );
    expect(args.onSubmit).not.toHaveBeenCalledWith(
      expect.objectContaining({ provider: expect.anything() }),
    );
  },
};
