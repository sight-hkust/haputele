"use client";

import { useId, useState, type FormEvent, type ReactNode, type SyntheticEvent } from "react";
import type { UiContainer, UiNode, UiNodeInputAttributes, UiText } from "@ory/client-fetch";
import { CheckCircle2, Info, Loader2 } from "lucide-react";

import { Button } from "@/components/primitives/button";
import { CapsLockHint } from "@/components/primitives/caps-lock-hint";
import { ErrorBanner } from "@/components/primitives/error-banner";
import { Input, Label } from "@/components/primitives/input";
import { cn } from "@/lib/cn";
import { kratosText } from "@/lib/ory";
import { useCapsLock } from "@/lib/use-caps-lock";

/** Field name → value, as the clicked button submits them. */
export type FlowFormValues = Record<string, string>;

type InputNode = UiNode & { attributes: UiNodeInputAttributes };

function isInputNode(node: UiNode): node is InputNode {
  return node.attributes.node_type === "input";
}

function isAction(node: InputNode) {
  return node.attributes.type === "submit" || node.attributes.type === "button";
}

function buttonKey(node: InputNode) {
  return `${node.attributes.name}:${String(node.attributes.value ?? "")}`;
}

/**
 * Renders a Kratos flow's `ui` (§3.6) and posts what the user typed.
 *
 * With our Kratos config, login, recovery and settings produce four node kinds:
 * a hidden `csrf_token`, text inputs (`identifier`, `email`, `code`), a password
 * input, and submit buttons. Non-input nodes (images, scripts, anchors) only come
 * with methods we don't enable, so they are not rendered.
 *
 * The form is uncontrolled: give it a new `key` when a new flow arrives so the
 * fields take Kratos's values (it echoes everything but passwords).
 *
 * Submission includes only the button that was pressed, like a native form, so
 * "Send a new code" posts `email` and "Continue" posts `method=code`. Buttons
 * other than `method` are secondary actions and skip the browser's required-field
 * check (resending a code shouldn't demand the code).
 */
export function FlowForm({
  ui,
  onSubmit,
  renderOidc = (nodes) => <ActionButtons nodes={nodes} pending={null} locked={false} />,
  onFieldChange,
  busy = false,
  hideMessages = false,
  className,
}: {
  ui: UiContainer;
  /** Posts the values to Kratos. The page owns the SDK call and what follows. */
  onSubmit: (values: FlowFormValues) => Promise<void>;
  /**
   * Seam for institutional SSO (§9): the flow's `oidc` group, one submit button
   * per provider (`name=provider`, `value=<id>` on login, `link=<id>` in
   * settings). Kratos sends them once a provider is configured (dev:
   * docker-compose.sso.yml). Pass branded institution buttons here, or null to
   * hide them. They submit through this form, after the primary action and an
   * "or", so Enter still submits the primary action.
   */
  renderOidc?: (nodes: InputNode[]) => ReactNode;
  /**
   * Told what is typed into a visible field, as it changes and again once the
   * field loses focus (`settled`): the login page finds the institution for an
   * email this way. Never told a password.
   */
  onFieldChange?: (name: string, value: string, settled: boolean) => void;
  /**
   * The page is submitting the flow another way (an institution's sign-in): the
   * form takes no submit meanwhile, and its fields and buttons are disabled.
   */
  busy?: boolean;
  /** The page shows the flow-level messages itself (e.g. above a heading). */
  hideMessages?: boolean;
  className?: string;
}) {
  const idPrefix = useId();
  const [pending, setPending] = useState<string | null>(null);
  const locked = pending !== null || busy;

  const inputs = ui.nodes.filter(isInputNode);
  const oidc = inputs.filter((node) => node.group === "oidc");
  const rest = inputs.filter((node) => node.group !== "oidc");
  const hidden = rest.filter((node) => node.attributes.type === "hidden");
  const fields = rest.filter((node) => node.attributes.type !== "hidden" && !isAction(node));
  // The primary action first: Enter submits the first submit button in the form.
  const actions = rest
    .filter(isAction)
    .sort(
      (a, b) => Number(b.attributes.name === "method") - Number(a.attributes.name === "method"),
    );
  const focusTarget =
    fields.find((node) => node.messages.some((m) => m.type === "error")) ?? fields[0];
  // After the actions: implicit submission (Enter in a field) uses the form's
  // first submit button, which must stay the primary action, not a provider.
  const sso = oidc.length > 0 ? renderOidc(oidc) : null;

  const fieldChanged = (settled: boolean) => (event: SyntheticEvent<HTMLFormElement>) => {
    const field = event.target;
    if (!onFieldChange || !(field instanceof HTMLInputElement)) return;
    if (field.type === "password" || field.type === "hidden") return;
    onFieldChange(field.name, field.value, settled);
  };

  const submit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (locked) return;
    const submitter = (event.nativeEvent as SubmitEvent).submitter;
    const values: FlowFormValues = {};
    new FormData(event.currentTarget, submitter).forEach((value, name) => {
      if (typeof value === "string") values[name] = value;
    });
    setPending(
      submitter instanceof HTMLButtonElement ? `${submitter.name}:${submitter.value}` : "",
    );
    try {
      await onSubmit(values);
    } finally {
      setPending(null);
    }
  };

  return (
    <form
      action={ui.action}
      method={ui.method}
      onSubmit={submit}
      onChange={fieldChanged(false)}
      onBlur={fieldChanged(true)}
      aria-busy={locked}
      className={cn("flex w-full flex-col gap-4", className)}
    >
      {!hideMessages && <FlowMessages messages={ui.messages} />}
      {hidden.map((node) => (
        <input
          key={node.attributes.name}
          type="hidden"
          name={node.attributes.name}
          value={String(node.attributes.value ?? "")}
        />
      ))}
      {fields.map((node) => (
        <FlowField
          key={node.attributes.name}
          node={node}
          id={`${idPrefix}-${node.attributes.name}`}
          autoFocus={node === focusTarget}
          disabled={locked}
        />
      ))}
      {actions.length > 0 && <ActionButtons nodes={actions} pending={pending} locked={locked} />}
      {sso != null && sso !== false && (
        <>
          <OrDivider />
          <div className="flex flex-col gap-2">{sso}</div>
        </>
      )}
    </form>
  );
}

/** The "or" before another way to do what the form does. */
export function OrDivider() {
  return (
    <div className="flex items-center gap-3 text-xs text-[var(--muted-foreground)]">
      <span className="h-px flex-1 bg-[var(--border)]" aria-hidden />
      or
      <span className="h-px flex-1 bg-[var(--border)]" aria-hidden />
    </div>
  );
}

function ActionButtons({
  nodes,
  pending,
  locked,
}: {
  nodes: InputNode[];
  pending: string | null;
  locked: boolean;
}) {
  return (
    <div className="flex flex-col gap-3 pt-1 sm:flex-row sm:items-center">
      {nodes.map((node) => {
        const primary = node.attributes.name === "method";
        const busy = pending === buttonKey(node);
        return (
          <Button
            key={buttonKey(node)}
            type="submit"
            name={node.attributes.name}
            value={String(node.attributes.value ?? "")}
            variant={primary ? "primary" : "secondary"}
            size={primary ? "lg" : "md"}
            formNoValidate={!primary}
            disabled={locked || node.attributes.disabled}
            className="w-full sm:w-auto"
          >
            {busy && <Loader2 className="h-4 w-4 animate-spin" aria-hidden />}
            {node.meta.label ? kratosText(node.meta.label) : "Continue"}
          </Button>
        );
      })}
    </div>
  );
}

function FlowField({
  node,
  id,
  autoFocus,
  disabled,
}: {
  node: InputNode;
  id: string;
  autoFocus: boolean;
  disabled: boolean;
}) {
  const { attributes } = node;
  const messagesId = `${id}-messages`;
  const invalid = node.messages.some((m) => m.type === "error");
  const isCode = attributes.name === "code";
  // The login identifier is the email address, though Kratos sends a text
  // input without autocomplete [verified-live]: let password managers and
  // phone keyboards treat it as one.
  const isIdentifier = attributes.name === "identifier";
  const props = {
    id,
    name: attributes.name,
    type: attributes.type,
    defaultValue: attributes.type === "password" ? undefined : String(attributes.value ?? ""),
    required: attributes.required,
    disabled: disabled || attributes.disabled,
    maxLength: attributes.maxlength,
    pattern: attributes.pattern,
    autoFocus,
    // Recovery and setup codes are six digits: bring up the number pad, and let
    // the OS offer a code it just received.
    inputMode: isCode ? ("numeric" as const) : isIdentifier ? ("email" as const) : undefined,
    autoCapitalize: isIdentifier ? "none" : undefined,
    autoComplete:
      attributes.autocomplete ??
      (isCode
        ? "one-time-code"
        : isIdentifier
          ? "username"
          : attributes.type === "email"
            ? "email"
            : "off"),
    "aria-invalid": invalid || undefined,
    "aria-describedby": node.messages.length > 0 ? messagesId : undefined,
  };
  const label = node.meta.label ? kratosText(node.meta.label) : attributes.name;

  return (
    <div className="flex flex-col gap-2">
      <Label htmlFor={id}>{label}</Label>
      {attributes.type === "password" ? <PasswordInput {...props} /> : <Input {...props} />}
      <NodeMessages id={messagesId} messages={node.messages} />
    </div>
  );
}

function PasswordInput(props: React.ComponentProps<typeof Input>) {
  const caps = useCapsLock();
  const describedBy = [props["aria-describedby"], caps.capsLockProps["aria-describedby"]]
    .filter(Boolean)
    .join(" ");
  return (
    <>
      <Input {...props} {...caps.capsLockProps} aria-describedby={describedBy || undefined} />
      <CapsLockHint id={caps.hintId} show={caps.capsLockOn} />
    </>
  );
}

function NodeMessages({ id, messages }: { id: string; messages: UiText[] }) {
  if (messages.length === 0) return null;
  return (
    <div id={id} className="flex flex-col gap-1">
      {messages.map((message) => (
        <p
          key={message.id}
          className={cn(
            "text-sm",
            message.type === "error" ? "text-rose-700" : "text-[var(--muted-foreground)]",
          )}
        >
          {kratosText(message)}
        </p>
      ))}
    </div>
  );
}

/** Flow-level messages: errors as alerts, info and success as polite status. */
export function FlowMessages({ messages }: { messages?: UiText[] }) {
  if (!messages?.length) return null;
  return (
    <div className="flex flex-col gap-3">
      {messages.map((message) =>
        message.type === "error" ? (
          <ErrorBanner key={message.id}>{kratosText(message)}</ErrorBanner>
        ) : (
          <Notice key={message.id} tone={message.type === "success" ? "success" : "info"}>
            {kratosText(message)}
          </Notice>
        ),
      )}
    </div>
  );
}

/** A polite status message: something done (`success`), or worth knowing. */
export function Notice({ tone, children }: { tone: "success" | "info"; children: ReactNode }) {
  return (
    <div
      role="status"
      className={cn(
        "flex items-start gap-3 rounded-xl border px-4 py-3 text-sm leading-relaxed",
        tone === "success"
          ? "border-emerald-200 bg-emerald-50 text-emerald-800"
          : "border-sky-200 bg-sky-50 text-sky-900",
      )}
    >
      {tone === "success" ? (
        <CheckCircle2 className="mt-0.5 h-4 w-4 shrink-0" aria-hidden />
      ) : (
        <Info className="mt-0.5 h-4 w-4 shrink-0" aria-hidden />
      )}
      <span>{children}</span>
    </div>
  );
}
