// Static Kratos flows for the identity stories. Shapes, message ids and Kratos's
// own texts are copied from responses captured on the dev stack (Kratos v26.2.0);
// ids, tokens and addresses are synthetic.
import type {
  FlowError,
  LoginFlow,
  RecoveryFlow,
  SettingsFlow,
  UiNode,
  UiNodeInputAttributes,
  UiText,
} from "@ory/client-fetch";

export const KRATOS = "/.ory/kratos/public";
const ISSUED = new Date("2026-12-09T03:30:00Z");
const EXPIRES = new Date("2026-12-09T04:30:00Z");
export const EMAIL = "nimal.perera@example.org";

type Attributes = Omit<UiNodeInputAttributes, "node_type" | "disabled"> & { disabled?: boolean };

function node(
  group: UiNode["group"],
  attributes: Attributes,
  label?: UiText,
  messages: UiText[] = [],
): UiNode {
  return {
    type: "input",
    group,
    attributes: { disabled: false, ...attributes, node_type: "input" },
    messages,
    meta: label ? { label } : {},
  };
}

const info = (id: number, text: string, context?: object): UiText => ({
  id,
  text,
  type: "info",
  ...(context ? { context } : {}),
});
const error = (id: number, text: string, context?: object): UiText => ({
  id,
  text,
  type: "error",
  ...(context ? { context } : {}),
});
const success = (id: number, text: string, context?: object): UiText => ({
  id,
  text,
  type: "success",
  ...(context ? { context } : {}),
});

const csrf = node("default", {
  name: "csrf_token",
  type: "hidden",
  value: "storybook-csrf-token",
  required: true,
});
const emailInput = (messages: UiText[] = [], value?: string) =>
  node(
    "code",
    { name: "email", type: "email", required: true, ...(value ? { value } : {}) },
    info(1070007, "Email"),
    messages,
  );
const codeInput = node(
  "code",
  { name: "code", type: "text", required: true, pattern: "[0-9]+", maxlength: 6 },
  info(1070010, "Recovery code"),
);
const continueButton = node(
  "code",
  { name: "method", type: "submit", value: "code" },
  info(1070009, "Continue"),
);
const resendButton = node(
  "code",
  { name: "email", type: "submit", value: EMAIL },
  info(1070008, "Resend code"),
);

function recovery(id: string, state: string, nodes: UiNode[], messages?: UiText[]): RecoveryFlow {
  return {
    id,
    type: "browser",
    state,
    active: "code",
    issued_at: ISSUED,
    expires_at: EXPIRES,
    request_url: `${KRATOS}/self-service/recovery/browser`,
    ui: {
      action: `${KRATOS}/self-service/recovery?flow=${id}`,
      method: "POST",
      nodes,
      ...(messages ? { messages } : {}),
    },
  };
}

const SENT = info(
  1060003,
  "An email containing a recovery code has been sent to the email address you provided. If you have not received an email, check the spelling of the address and make sure to use the address you registered with.",
);

/** /recovery, self-service: the first step asks for the email. */
export const recoveryEmail = recovery("storybook-recovery", "choose_method", [
  csrf,
  emailInput(),
  continueButton,
]);
export const recoveryEmailInvalid = recovery("storybook-recovery", "choose_method", [
  csrf,
  emailInput(
    [error(4000040, "Enter a valid email address", { value: "nimal.perera" })],
    "nimal.perera",
  ),
  continueButton,
]);
/** After the email: a code input, plus "Resend code" (a submit named `email`). */
export const recoveryCodeSent = recovery(
  "storybook-recovery",
  "sent_email",
  [
    csrf,
    codeInput,
    node("code", { name: "method", type: "hidden", value: "code" }),
    continueButton,
    resendButton,
  ],
  [SENT],
);
export const recoveryCodeWrong = recovery(
  "storybook-recovery",
  "sent_email",
  recoveryCodeSent.ui.nodes,
  [error(4060006, "The recovery code is invalid or has already been used. Please try again.")],
);
/** Kratos's replacement flow after five wrong codes (4000001 is generic: Kratos's text shows). */
export const recoveryTooManyAttempts = recovery(
  "storybook-recovery-2",
  "choose_method",
  recoveryEmail.ui.nodes,
  [error(4000001, "The request was submitted too often. Please request another code.")],
);
/** An admin-issued setup code's flow: no csrf_token node and nothing to resend to. */
export const setupCode = recovery("storybook-setup", "sent_email", [codeInput, continueButton]);
export const setupCodeWrong = recovery("storybook-setup", "sent_email", setupCode.ui.nodes, [
  error(4060006, "The recovery code is invalid or has already been used. Please try again."),
]);
/** What Kratos answers when an expired setup code is posted: a fresh public flow. */
export const setupCodeExpired = recovery(
  "storybook-recovery-3",
  "choose_method",
  recoveryEmail.ui.nodes,
  [error(4060005, "The recovery flow expired 0.03 minutes ago, please try again.")],
);

const passwordInput = (messages: UiText[] = []) =>
  node(
    "password",
    { name: "password", type: "password", required: true, autocomplete: "new-password" },
    info(1070001, "Password"),
    messages,
  );
const saveButton = node(
  "password",
  { name: "method", type: "submit", value: "password" },
  info(1070003, "Save"),
);

function settings(
  state: string,
  nodes: UiNode[],
  messages?: UiText[],
  { active }: { active?: string } = {},
): SettingsFlow {
  return {
    id: "storybook-settings",
    type: "browser",
    state,
    ...(active ? { active } : {}),
    issued_at: ISSUED,
    expires_at: EXPIRES,
    request_url: `${KRATOS}/self-service/settings/browser`,
    identity: {
      id: "storybook-identity",
      schema_id: "staff",
      schema_url: `${KRATOS}/schemas/c3RhZmY`,
      state: "active",
      traits: { email: EMAIL },
    },
    ui: {
      // After a success Kratos points the form at a fresh flow [verified-live].
      action: `${KRATOS}/self-service/settings?flow=${state === "success" ? "storybook-settings-2" : "storybook-settings"}`,
      method: "POST",
      nodes,
      ...(messages ? { messages } : {}),
    },
  };
}

/** /settings straight after a setup or recovery code. */
export const settingsAfterCode = settings(
  "show_form",
  [passwordInput(), csrf, saveButton],
  [
    success(
      1060001,
      "You successfully recovered your account. Please change your password or set up an alternative login method (e.g. social sign in) within the next 5.00 minutes.",
      { privileged_session_expires_at: "2026-12-09T03:35:00Z" },
    ),
  ],
);
/** /settings from the topbar. */
export const settingsPassword = settings("show_form", [passwordInput(), csrf, saveButton]);
export const settingsBreached = settings("show_form", [
  passwordInput([
    error(4000034, "The password has been found in data breaches and must no longer be used."),
  ]),
  csrf,
  saveButton,
]);
export const settingsTooSimilar = settings("show_form", [
  passwordInput([
    error(4000031, "The password can not be used because it is too similar to the identifier."),
  ]),
  csrf,
  saveButton,
]);
export const settingsTooShort = settings("show_form", [
  passwordInput([
    error(4000032, "The password must be at least 10 characters long, but got 5.", {
      min_length: 10,
      actual_length: 5,
    }),
  ]),
  csrf,
  saveButton,
]);
export const settingsSaved = settings(
  "success",
  [passwordInput(), csrf, saveButton],
  [success(1050001, "Your changes have been saved!")],
);

// Linking an institution account (#263). Kratos's settings flow has a button
// for every provider it has, `link=<id>`, and `unlink=<id>` once linked
// [verified-live]; Account security offers only the account's institution's
// (Demo General Hospital's `demo-general`, stories/fixtures.ts). Both succeed
// with Kratos's 1050001, the same message a password gets; a link's return is
// marked `active: "oidc"`, an unlink's answer isn't [verified-live].
const oidcButton = (action: "link" | "unlink", id: string, label: string) =>
  node(
    "oidc",
    { name: action, type: "submit", value: id },
    info(
      action === "link" ? 1050002 : 1050003,
      `${action === "link" ? "Link" : "Unlink"} ${label}`,
      { provider: label },
    ),
  );
const otherProvider = oidcButton("link", "demo-kandy", "Demo Kandy");
const institutionNotLinked = [
  passwordInput(),
  csrf,
  saveButton,
  oidcButton("link", "demo-general", "Demo General"),
  otherProvider,
];
const institutionLinked = [
  passwordInput(),
  csrf,
  saveButton,
  oidcButton("unlink", "demo-general", "Demo General"),
  otherProvider,
];
const SAVED = success(1050001, "Your changes have been saved!");
export const settingsInstitutionNotLinked = settings("show_form", institutionNotLinked);
export const settingsInstitutionLinked = settings("show_form", institutionLinked);
/** Back from the institution's sign-in page, linked. */
export const settingsJustLinked = settings("success", institutionLinked, [SAVED], {
  active: "oidc",
});
/** The answer to an unlink. */
export const settingsJustUnlinked = settings("success", institutionNotLinked, [SAVED]);
// An institution with two providers, both linked; then one unlinked, the
// other still linked.
const secondProvider = (action: "link" | "unlink") =>
  oidcButton(action, "demo-general-2", "Demo General (staff)");
export const settingsTwoLinked = settings("show_form", [
  ...institutionLinked,
  secondProvider("unlink"),
]);
export const settingsOneOfTwoUnlinked = settings(
  "success",
  [...institutionNotLinked, secondProvider("unlink")],
  [SAVED],
);

// Login flows (#221), as Kratos sends them for Hydra's challenge.
const identifierInput = (value?: string) =>
  node(
    "default",
    { name: "identifier", type: "text", required: true, ...(value ? { value } : {}) },
    info(1070002, "Email", { name: "traits.email", title: "Email" }),
  );
const currentPassword = node(
  "password",
  { name: "password", type: "password", required: true, autocomplete: "current-password" },
  info(1070001, "Password"),
);

function login(
  id: string,
  nodes: UiNode[],
  { refresh = false, messages }: { refresh?: boolean; messages?: UiText[] } = {},
): LoginFlow {
  const challenge = "storybook-login-challenge";
  return {
    id,
    type: "browser",
    state: "choose_method",
    refresh,
    requested_aal: "aal1",
    oauth2_login_challenge: challenge,
    issued_at: ISSUED,
    expires_at: EXPIRES,
    request_url: `${KRATOS}/self-service/login/browser?login_challenge=${challenge}`,
    ui: {
      action: `${KRATOS}/self-service/login?flow=${id}`,
      method: "POST",
      nodes,
      ...(messages ? { messages } : {}),
    },
  };
}

const signInButton = node(
  "password",
  { name: "method", type: "submit", value: "password" },
  info(1010022, "Sign in with password"),
);

export const signIn = login("storybook-sign-in", [
  csrf,
  identifierInput(),
  currentPassword,
  signInButton,
]);
/** 400 from the submit: the flow again, the address kept, the password not. */
export const signInWrongPassword = login(
  "storybook-sign-in",
  [csrf, identifierInput(EMAIL), currentPassword, signInButton],
  {
    messages: [
      error(
        4000006,
        "The provided credentials are invalid, check for spelling mistakes in your password or username, email address, or phone number.",
      ),
    ],
  },
);
/**
 * A sign-in while this browser holds a Kratos session Hydra doesn't remember
 * (here: one a setup code started). Kratos asks for that identity's password.
 */
export const signInConfirm = login(
  "storybook-sign-in-confirm",
  [
    csrf,
    node("default", { name: "identifier", type: "hidden", value: EMAIL, required: true }),
    currentPassword,
    node(
      "password",
      { name: "method", type: "submit", value: "password" },
      info(1010001, "Sign in"),
    ),
  ],
  {
    refresh: true,
    messages: [info(1010003, "Please confirm this action by verifying that it is you.")],
  },
);

// Signing in with an institution (#262). Kratos lists a button per provider it
// has, before the email; the login page shows the institution instead. The
// providers match the scenario's institutions (stories/fixtures.ts).
export const INSTITUTION_EMAIL = "kamala.silva@example.test";
const providerButton = (id: string, label: string) =>
  node(
    "oidc",
    { name: "provider", type: "submit", value: id },
    info(1010002, `Sign in with ${label}`, { provider: label }),
  );
const institutionButtons = [
  providerButton("demo-general", "Demo General"),
  providerButton("demo-kandy", "Demo Kandy"),
  providerButton("demo-galle", "Demo Galle"),
  providerButton("demo-jaffna", "Demo Jaffna"),
];
export const signInWithInstitutions = login("storybook-sign-in-sso", [
  csrf,
  ...institutionButtons,
  identifierInput(),
  currentPassword,
  signInButton,
]);
/** The same flow after a wrong password: Kratos's 4000006, the email kept. */
export const signInWithInstitutionsWrongPassword = login(
  "storybook-sign-in-sso",
  [csrf, ...institutionButtons, identifierInput(EMAIL), currentPassword, signInButton],
  {
    messages: [
      error(
        4000006,
        "The provided credentials are invalid, check for spelling mistakes in your password or username, email address, or phone number.",
      ),
    ],
  },
);
/**
 * Back from an institution's sign-in that nobody has linked to an account: a
 * new flow, with Kratos's 4000001 [verified-live, SSO-1a]. Nothing was created.
 */
export const signInNotLinked = login(
  "storybook-sign-in-not-linked",
  [csrf, ...institutionButtons, identifierInput(), currentPassword, signInButton],
  {
    messages: [
      error(4000001, "Registration is not allowed because it was disabled.", {
        reason: "Registration is not allowed because it was disabled.",
      }),
    ],
  },
);

/**
 * "Link your account" after `sso_link_needed` (#263): Kratos's plain browser
 * login, no Hydra challenge, back to Account security to link Demo General
 * Hospital. Kratos still lists its provider buttons; the page doesn't offer them.
 */
export function signInToLink(): LoginFlow {
  const id = "storybook-sign-in-to-link";
  const flow = login(id, [
    csrf,
    ...institutionButtons,
    identifierInput(),
    currentPassword,
    signInButton,
  ]);
  const returnTo = `${window.location.origin}/settings?link=demo-general-hospital&next=%2Fhealthworker%2Fqueue`;
  return {
    ...flow,
    oauth2_login_challenge: undefined,
    return_to: returnTo,
    request_url: `${KRATOS}/self-service/login/browser?return_to=${encodeURIComponent(returnTo)}`,
  };
}

/**
 * A login flow with institution buttons (§9), as dev's `dev-clinic` provider
 * produces (#264), to show FlowForm's `oidc` seam, and 4000006.
 */
export const loginWithInstitutions = {
  id: "storybook-login",
  ui: {
    action: `${KRATOS}/self-service/login?flow=storybook-login`,
    method: "POST",
    messages: [
      error(
        4000006,
        "The provided credentials are invalid, check for spelling mistakes in your password or username, email address, or phone number.",
      ),
    ],
    nodes: [
      csrf,
      node(
        "oidc",
        { name: "provider", type: "submit", value: "pgim" },
        info(1010002, "Sign in with PGIM"),
      ),
      node(
        "default",
        {
          name: "identifier",
          type: "email",
          required: true,
          autocomplete: "username",
          value: EMAIL,
        },
        info(1070004, "Email"),
      ),
      node(
        "password",
        { name: "password", type: "password", required: true, autocomplete: "current-password" },
        info(1070001, "Password"),
      ),
      node(
        "password",
        { name: "method", type: "submit", value: "password" },
        info(1010001, "Sign in"),
      ),
    ],
  },
};

/** GET /self-service/errors?id=… for a disallowed return_to. */
export const flowErrorReturnTo: FlowError = {
  id: "storybook-error",
  error: {
    id: "self_service_flow_return_to_forbidden",
    code: 400,
    status: "Bad Request",
    reason: 'Requested return_to URL "https://evil.example" is not allowed.',
    message: "The request was malformed or contained invalid parameters",
  },
};

/** 403 from a settings submit once the 5-minute privileged window closed. */
export const refreshRequired = {
  error: {
    id: "session_refresh_required",
    code: 403,
    status: "Forbidden",
    reason:
      "The login session is too old and thus not allowed to update these fields. Please re-authenticate.",
    message: "The requested action was forbidden",
  },
  redirect_browser_to: `${KRATOS}/self-service/login/browser?refresh=true`,
};

/** 401 from a login submit: the right password for a disabled identity [live]. */
export const identityDisabled = {
  error: {
    code: 401,
    status: "Unauthorized",
    reason: "This account was disabled.",
    message: "identity is disabled",
  },
};

export const notFound = {
  error: { code: 404, status: "Not Found", message: "Unable to locate the resource" },
};
export const expired = {
  error: {
    code: 410,
    status: "Gone",
    reason:
      "The recovery flow has expired. Redirect the user to the recovery flow init endpoint to initialize a new recovery flow.",
    message:
      "The requested resource is no longer available because it has expired or is otherwise invalid.",
  },
};
export const noSession = {
  error: {
    id: "session_inactive",
    code: 401,
    status: "Unauthorized",
    reason: "No active session was found in this request.",
    message: "request does not have a valid authentication session",
  },
};
