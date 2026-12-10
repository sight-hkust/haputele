"use client";

import { useId, useState } from "react";
import {
  AlertTriangle,
  CheckCircle2,
  ChevronRight,
  Landmark,
  Plus,
  RefreshCw,
  Trash2,
  Users,
  X,
} from "lucide-react";

import { Section } from "@/components/sysadmin/account-sections";
import { Button } from "@/components/primitives/button";
import { Card } from "@/components/primitives/card";
import { EmptyState } from "@/components/primitives/empty-state";
import { ApiErrorBanner, ErrorBanner } from "@/components/primitives/error-banner";
import { Input, Label } from "@/components/primitives/input";
import { Modal } from "@/components/primitives/modal";
import { PageHeader } from "@/components/primitives/page-header";
import { cn } from "@/lib/cn";
import { explainError } from "@/lib/error-codes";
import {
  institutionErrorText,
  normalizeDomain,
  PROVIDER_STATUS_LABEL,
  readinessText,
} from "@/lib/institutions";
import { isPublicProviderEmail } from "@/lib/login-email";
import {
  useCreateInstitution,
  useDeleteInstitution,
  useInstitutionReadiness,
  useInstitutions,
  useUpdateInstitution,
} from "@/lib/use-api";
import type { Institution, KratosProvider, KratosProviderStatus } from "@/types/api";

// The sys-admin's institutions screen (#261, docs/ory-auth-migration.md §9):
// the organisations whose staff may sign in with their own institution
// account. Each institution's sign-in provider is set up on the server
// first (in Kratos); this screen names it, and says whether the server has
// it.

export function InstitutionsSurface() {
  const { data, error, isLoading, refetch } = useInstitutions();
  const [creating, setCreating] = useState(false);
  // Tracks an id, not a snapshot, so the form shows fresh data after a save.
  const [editingId, setEditingId] = useState<string | null>(null);
  const editing = data?.find((i) => i.id === editingId) ?? null;

  return (
    <div className="mx-auto flex max-w-7xl flex-col gap-8 px-6 py-12">
      <div className="flex flex-wrap items-end justify-between gap-4">
        <PageHeader
          label="Sys-admin"
          title="Institutions."
          subtitle="Hospitals and clinics whose staff can sign in with their own work account. New accounts with an email at an institution's domain join it."
        />
        <Button onClick={() => setCreating(true)}>
          <Plus className="h-4 w-4" />
          Add institution
        </Button>
      </div>

      {error ? <ApiErrorBanner error={error} onRetry={() => refetch()} /> : null}

      <Card variant="flat" className="flex flex-col">
        {isLoading || (!data && !error) ? (
          <div className="p-10 text-center text-sm text-[var(--muted-foreground)]">Loading…</div>
        ) : !data || data.length === 0 ? (
          <div className="p-6">
            <EmptyState
              Icon={Landmark}
              title="No institutions yet"
              description="This is optional. Add one when a hospital or clinic wants its staff to sign in with their own work account."
              action={
                <Button onClick={() => setCreating(true)}>
                  <Plus className="h-4 w-4" />
                  Add institution
                </Button>
              }
            />
          </div>
        ) : (
          <table className="w-full text-sm">
            <thead>
              <tr className="border-b border-[var(--border)] text-left">
                <Th>Institution</Th>
                <Th>Sign-in providers</Th>
                <Th>Sign-in</Th>
                <Th>Accounts</Th>
                <th className="px-5 py-3" />
              </tr>
            </thead>
            <tbody>
              {data.map((institution) => (
                <InstitutionRow
                  key={institution.id}
                  institution={institution}
                  onOpen={() => setEditingId(institution.id)}
                />
              ))}
            </tbody>
          </table>
        )}
      </Card>

      <Modal
        open={creating}
        onClose={() => setCreating(false)}
        title="Add institution"
        description="Its sign-in provider must be set up on the server too. You can add it later."
      >
        {creating ? <InstitutionForm onDone={() => setCreating(false)} /> : null}
      </Modal>

      <Modal
        open={editing !== null}
        onClose={() => setEditingId(null)}
        title={editing ? editing.name : "Institution"}
        description="Changes apply to new sign-ins. Changing the email domains doesn't move existing accounts."
      >
        {editing ? (
          <InstitutionForm
            key={editing.id}
            institution={editing}
            onDone={() => setEditingId(null)}
          />
        ) : null}
      </Modal>
    </div>
  );
}

function Th({ children }: { children: React.ReactNode }) {
  return (
    <th className="px-5 py-3 text-field-label font-normal text-[var(--muted-foreground)]">
      {children}
    </th>
  );
}

function InstitutionRow({ institution, onOpen }: { institution: Institution; onOpen: () => void }) {
  return (
    // biome-ignore lint/a11y/useSemanticElements: table row acting as a button — HTML forbids <button> inside <tr>; role/tabIndex + key handler replicate it.
    <tr
      onClick={onOpen}
      tabIndex={0}
      role="button"
      aria-label={`Edit ${institution.name}`}
      onKeyDown={(e) => {
        if (e.key === "Enter" || e.key === " ") {
          e.preventDefault();
          onOpen();
        }
      }}
      className="cursor-pointer border-b border-[var(--border)] align-top outline-none transition-colors last:border-0 hover:bg-[var(--muted)]/40 focus-visible:bg-[var(--muted)]/40"
    >
      <td className="px-5 py-3.5">
        <p className="font-medium text-[var(--foreground)]">{institution.name}</p>
        <p className="text-xs text-[var(--muted-foreground)]">
          {institution.emailDomains.length > 0
            ? institution.emailDomains.map((d) => `@${d}`).join(", ")
            : "No email domains"}
        </p>
      </td>
      <td className="px-5 py-3.5">
        {institution.kratosProviders.length > 0 ? (
          <ul className="flex flex-col gap-1.5">
            {institution.kratosProviders.map((provider) => (
              <li key={provider.id}>
                <ProviderBadge provider={provider} />
              </li>
            ))}
          </ul>
        ) : (
          <span className="text-xs text-[var(--muted-foreground)]">None yet</span>
        )}
      </td>
      <td className="px-5 py-3.5">
        {institution.ssoRequired ? (
          <Pill tone="accent">Institution account only</Pill>
        ) : (
          <Pill tone="muted">Password or institution</Pill>
        )}
      </td>
      <td className="px-5 py-3.5 tabular-nums text-[var(--muted-foreground)]">
        {institution.accountCount}
      </td>
      <td className="px-5 py-3.5 text-right">
        <ChevronRight className="ml-auto h-4 w-4 text-[var(--muted-foreground)]" />
      </td>
    </tr>
  );
}

const STATUS_TONE: Record<KratosProviderStatus, string> = {
  configured: "bg-emerald-500",
  not_configured: "bg-amber-500",
  unknown: "bg-slate-400",
};

function ProviderBadge({ provider }: { provider: KratosProvider }) {
  return (
    <span className="inline-flex flex-wrap items-center gap-x-2 gap-y-0.5">
      <span className="font-mono text-xs text-[var(--foreground)]">{provider.id}</span>
      <span className="inline-flex items-center gap-1.5 text-xs text-[var(--muted-foreground)]">
        <span
          className={cn("h-1.5 w-1.5 rounded-full", STATUS_TONE[provider.status])}
          aria-hidden
        />
        {PROVIDER_STATUS_LABEL[provider.status]}
      </span>
    </span>
  );
}

function Pill({ tone, children }: { tone: "accent" | "muted"; children: React.ReactNode }) {
  return (
    <span
      className={cn(
        "inline-flex items-center rounded-full border px-2.5 py-0.5 text-xs font-medium",
        tone === "accent"
          ? "border-[var(--accent)]/30 bg-[var(--accent)]/5 text-[var(--accent)]"
          : "border-[var(--border)] bg-[var(--muted)]/50 text-[var(--muted-foreground)]",
      )}
    >
      {children}
    </span>
  );
}

// ── the form ───────────────────────────────────────────────────────────

/** Typed text split into entries, so a pasted "a.lk, b.lk" is two. */
function entries(text: string, normalize: (value: string) => string): string[] {
  return text
    .split(/[\s,;]+/)
    .map(normalize)
    .filter(Boolean);
}

function withEntries(list: string[], added: string[]): string[] {
  return [...new Set([...list, ...added])];
}

function InstitutionForm({
  institution,
  onDone,
}: {
  institution?: Institution;
  onDone: () => void;
}) {
  const create = useCreateInstitution();
  const update = useUpdateInstitution();
  const save = institution ? update : create;
  const ids = useId();

  const [name, setName] = useState(institution?.name ?? "");
  const [domains, setDomains] = useState<string[]>(institution?.emailDomains ?? []);
  const [domainDraft, setDomainDraft] = useState("");
  const [providers, setProviders] = useState<string[]>(
    institution?.kratosProviders.map((p) => p.id) ?? [],
  );
  const [providerDraft, setProviderDraft] = useState("");
  const [ssoRequired, setSsoRequired] = useState(institution?.ssoRequired ?? false);
  const [localError, setLocalError] = useState<string | null>(null);

  // Typed but not yet added counts too: Save shouldn't drop it.
  const allDomains = withEntries(domains, entries(domainDraft, normalizeDomain));
  const allProviders = withEntries(
    providers,
    entries(providerDraft, (v) => v.trim()),
  );
  const statusOf = (id: string) => institution?.kratosProviders.find((p) => p.id === id)?.status;
  const notOnServer = allProviders.filter((id) => statusOf(id) !== "configured");
  const publicDomains = allDomains.filter((d) => isPublicProviderEmail(`x@${d}`));

  const submit = (e: React.FormEvent) => {
    e.preventDefault();
    setLocalError(null);
    if (!name.trim()) return setLocalError(explainError("institution_name_required"));
    if (ssoRequired && allProviders.length === 0)
      return setLocalError(explainError("institution_sso_needs_provider"));
    const body = {
      name: name.trim(),
      emailDomains: allDomains,
      kratosProviderIds: allProviders,
      ssoRequired,
    };
    const done = { onSuccess: onDone };
    if (institution) update.mutate({ id: institution.id, body }, done);
    else create.mutate(body, done);
  };

  return (
    <div className="flex flex-col gap-6">
      <form onSubmit={submit} className="flex flex-col gap-5">
        <div className="flex flex-col gap-1.5">
          <Label htmlFor={`${ids}-name`}>Name</Label>
          <Input
            id={`${ids}-name`}
            value={name}
            onChange={(e) => setName(e.target.value)}
            placeholder="e.g. Lanka General Hospital"
            autoFocus={!institution}
          />
        </div>

        <ListField
          id={`${ids}-domains`}
          label="Email domains"
          hint="New accounts with an email at these domains join this institution. Type the part after the @, such as clinic.lk."
          placeholder="clinic.lk"
          values={domains}
          draft={domainDraft}
          onDraftChange={setDomainDraft}
          onChange={setDomains}
          normalize={normalizeDomain}
          renderValue={(d) => `@${d}`}
        />
        {publicDomains.length > 0 ? (
          <Warning>
            Anyone can get an address at {publicDomains.join(", ")}. Only add domains that belong to
            the institution.
          </Warning>
        ) : null}

        <ListField
          id={`${ids}-providers`}
          label="Sign-in providers"
          hint="The provider ID set up for this institution on the server, as written there. Ask whoever runs the server if you don't know it."
          placeholder="e.g. lanka-general"
          values={providers}
          draft={providerDraft}
          onDraftChange={setProviderDraft}
          onChange={setProviders}
          normalize={(v) => v.trim()}
          mono
          renderStatus={(id) => {
            const status = statusOf(id);
            return status ? PROVIDER_STATUS_LABEL[status] : "Checked when you save";
          }}
        />

        <label className="flex items-start gap-2.5 text-sm">
          <input
            type="checkbox"
            className="mt-0.5 size-4 accent-[var(--accent)]"
            checked={ssoRequired}
            disabled={!ssoRequired && allProviders.length === 0}
            onChange={(e) => setSsoRequired(e.target.checked)}
          />
          <span>
            Require sign-in with the institution
            <span className="block text-xs text-[var(--muted-foreground)]">
              {allProviders.length === 0 && !ssoRequired
                ? "Add a sign-in provider first."
                : "Its accounts can't sign in with a password. They must use their institution account."}
            </span>
          </span>
        </label>
        {institution && !institution.ssoRequired && ssoRequired ? (
          <>
            {/* Saving ends their sessions (#262), so a password sign-in from
                before can't outlast the requirement. */}
            <Warning>
              Everyone at {name.trim() || institution.name} will be signed out and must sign in with{" "}
              {name.trim() || institution.name}.
            </Warning>
            <Readiness institution={institution} name={name.trim() || institution.name} />
          </>
        ) : null}
        {ssoRequired && notOnServer.length > 0 ? (
          <Warning>
            {notOnServer.join(", ")} {notOnServer.length === 1 ? "isn't" : "aren't"} confirmed on
            the server. Until {notOnServer.length === 1 ? "it is" : "they are"}, this
            institution&rsquo;s accounts may not be able to sign in at all.
          </Warning>
        ) : null}

        {localError ? <ErrorBanner>{localError}</ErrorBanner> : null}
        {save.error ? <ErrorBanner>{institutionErrorText(save.error)}</ErrorBanner> : null}

        <div className="flex justify-end gap-2">
          <Button type="button" variant="ghost" onClick={onDone}>
            Cancel
          </Button>
          <Button type="submit" disabled={save.isPending}>
            {save.isPending ? "Saving…" : institution ? "Save changes" : "Add institution"}
          </Button>
        </div>
      </form>

      {institution ? <DeleteInstitution institution={institution} onDeleted={onDone} /> : null}
    </div>
  );
}

// Who at the institution has linked their institution account (#273), shown
// as the requirement is about to go on. The server asks Kratos about each of
// its people for this, so it's asked only then.
function Readiness({ institution, name }: { institution: Institution; name: string }) {
  const readiness = useInstitutionReadiness(institution.id);
  const { data, error } = readiness;
  if (readiness.isPending)
    return (
      <p role="status" className="text-xs text-[var(--muted-foreground)]">
        Checking who has linked their {name} account…
      </p>
    );
  // A refusal (403, 404) says why; looking again won't change it. The server
  // or the network failing may pass.
  const refused =
    error && error.status >= 400 && error.status < 500 ? explainError(error.error) : null;
  const lines = data
    ? readinessText(data, name)
    : [refused ?? `Couldn't check who has linked their ${name} account.`];
  const ready = data !== undefined && data.people > 0 && data.linked === data.people;
  const retry = !refused && (!data || data.unknown > 0);
  const Icon = ready ? CheckCircle2 : Users;
  return (
    <div
      role="status"
      className={cn(
        "flex items-start gap-2 rounded-xl border px-3 py-2.5 text-xs",
        ready
          ? "border-emerald-200 bg-emerald-50/60 text-emerald-800"
          : "border-amber-200 bg-amber-50/60 text-amber-800",
      )}
    >
      <Icon className="mt-px h-3.5 w-3.5 shrink-0" aria-hidden />
      <div className="flex flex-col gap-0.5">
        <p className="font-medium">{lines[0]}</p>
        {lines.slice(1).map((line) => (
          <p key={line}>{line}</p>
        ))}
        {retry ? (
          <div className="mt-1">
            <Button
              type="button"
              variant="ghost"
              size="sm"
              onClick={() => readiness.refetch()}
              disabled={readiness.isFetching}
            >
              <RefreshCw className="h-3.5 w-3.5" aria-hidden />
              {readiness.isFetching ? "Checking…" : "Check again"}
            </Button>
          </div>
        ) : null}
      </div>
    </div>
  );
}

function Warning({ children }: { children: React.ReactNode }) {
  return (
    <p role="status" className="flex items-start gap-1.5 text-xs font-medium text-amber-700">
      <AlertTriangle className="mt-px h-3.5 w-3.5 shrink-0" aria-hidden />
      <span>{children}</span>
    </p>
  );
}

/** A list of short values, typed one at a time (Enter or comma adds one)
 *  and removed with their ×. */
function ListField({
  id,
  label,
  hint,
  placeholder,
  values,
  draft,
  onDraftChange,
  onChange,
  normalize,
  renderValue = (v) => v,
  renderStatus,
  mono = false,
}: {
  id: string;
  label: string;
  hint: string;
  placeholder: string;
  values: string[];
  draft: string;
  onDraftChange: (draft: string) => void;
  onChange: (values: string[]) => void;
  normalize: (value: string) => string;
  renderValue?: (value: string) => string;
  renderStatus?: (value: string) => string;
  mono?: boolean;
}) {
  const add = () => {
    const added = entries(draft, normalize);
    if (added.length > 0) onChange(withEntries(values, added));
    onDraftChange("");
  };

  return (
    <div className="flex flex-col gap-1.5">
      <Label htmlFor={id}>{label}</Label>
      {values.length > 0 ? (
        <ul className="flex flex-col gap-1.5">
          {values.map((value) => (
            <li
              key={value}
              className="flex items-center justify-between gap-3 rounded-xl border border-[var(--border)] bg-[var(--muted)]/40 py-1 pl-3 pr-1"
            >
              <span className="flex min-w-0 flex-wrap items-baseline gap-x-2">
                <span className={cn("truncate text-sm", mono && "font-mono text-xs")}>
                  {renderValue(value)}
                </span>
                {renderStatus ? (
                  <span className="text-xs text-[var(--muted-foreground)]">
                    {renderStatus(value)}
                  </span>
                ) : null}
              </span>
              <Button
                type="button"
                variant="ghost"
                size="icon"
                className="h-8 w-8 shrink-0"
                aria-label={`Remove ${renderValue(value)}`}
                onClick={() => onChange(values.filter((v) => v !== value))}
              >
                <X className="h-3.5 w-3.5" />
              </Button>
            </li>
          ))}
        </ul>
      ) : null}
      <div className="flex gap-2">
        <Input
          id={id}
          value={draft}
          onChange={(e) => onDraftChange(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "Enter" || e.key === ",") {
              e.preventDefault();
              add();
            }
          }}
          placeholder={placeholder}
          autoComplete="off"
          className={cn(mono && "font-mono")}
        />
        <Button type="button" variant="secondary" onClick={add} disabled={!draft.trim()}>
          Add
        </Button>
      </div>
      <p className="text-xs text-[var(--muted-foreground)]">{hint}</p>
    </div>
  );
}

function DeleteInstitution({
  institution,
  onDeleted,
}: {
  institution: Institution;
  onDeleted: () => void;
}) {
  const del = useDeleteInstitution();
  const [confirming, setConfirming] = useState(false);

  return (
    <div className="border-t border-[var(--border)] pt-5">
      <Section title="Delete" tone="danger">
        <p className="text-sm text-[var(--muted-foreground)]">
          {institution.accountCount > 0
            ? `${institution.accountCount === 1 ? "1 account belongs" : `${institution.accountCount} accounts belong`} to this institution. Move ${institution.accountCount === 1 ? "it" : "them"} to another institution, or to none, before deleting it.`
            : "No accounts belong to this institution, so it can be deleted."}
        </p>
        {del.error ? <ErrorBanner>{institutionErrorText(del.error)}</ErrorBanner> : null}
        {confirming ? (
          <div className="flex flex-wrap items-center gap-2">
            <span className="text-sm">Delete {institution.name}? This can&rsquo;t be undone.</span>
            <Button
              variant="destructive"
              size="sm"
              disabled={del.isPending}
              onClick={() => del.mutate(institution.id, { onSuccess: onDeleted })}
            >
              {del.isPending ? "Deleting…" : "Delete"}
            </Button>
            <Button
              variant="ghost"
              size="sm"
              disabled={del.isPending}
              onClick={() => {
                setConfirming(false);
                del.reset();
              }}
            >
              Keep it
            </Button>
          </div>
        ) : (
          <div>
            <Button variant="secondary" size="sm" onClick={() => setConfirming(true)}>
              <Trash2 className="h-4 w-4" />
              Delete institution
            </Button>
          </div>
        )}
      </Section>
    </div>
  );
}
