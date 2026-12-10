"use client";

import { useId, useMemo, useState } from "react";
import {
  ArrowDown,
  ArrowUp,
  ChevronRight,
  ChevronsUpDown,
  Plus,
  Search,
  ShieldCheck,
  Stethoscope,
  UserCog,
  Users,
} from "lucide-react";

import Link from "next/link";

import { AccountPanel } from "@/components/sysadmin/account-panel";
import { InvitePanel } from "@/components/doctors/new-doctor-surface";
import { Button } from "@/components/primitives/button";
import { Card } from "@/components/primitives/card";
import { EmptyState } from "@/components/primitives/empty-state";
import { ApiErrorBanner, ErrorBanner } from "@/components/primitives/error-banner";
import { Input, Label } from "@/components/primitives/input";
import { Modal } from "@/components/primitives/modal";
import { PageHeader } from "@/components/primitives/page-header";
import { Select } from "@/components/primitives/select";
import { cn } from "@/lib/cn";
import { EmailSetupCodeOption, SetupCodeCard } from "@/components/accounts/setup-code";
import { EmailHint } from "@/components/primitives/email-hint";
import { emailError } from "@/lib/login-email";
import { explainError } from "@/lib/error-codes";
import { institutionForEmail } from "@/lib/institutions";
import { useAccountRoster, useCreateOperatingAccount, useInstitutions } from "@/lib/use-api";
import type {
  AccountRole,
  AccountRosterEntry,
  CreateOperatingAccountResponse,
  OperatingAccountRole,
} from "@/types/api";

const ROLE_LABEL: Record<AccountRole, string> = {
  "sys-admin": "Sys-admin",
  admin: "Admin",
  healthworker: "Healthworker",
  doctor: "Doctor",
};

/** A role offered in the create form's dropdown. "doctor" is a UI-only
 *  member: picking it swaps the modal to the doctor invite, which posts to
 *  /doctors/invites. POST /accounts still only ever receives an operating
 *  role. */
export type CreatableRole = OperatingAccountRole | "doctor";

/** What this caller may see and create.
 *
 * The roster itself is already scoped server-side by the caller's role
 * (GET /accounts withholds rows an admin may not touch), so these props
 * only shape the UI: which roles the create form offers, and whether the
 * role column and filter are worth showing at all. They are NOT the
 * security boundary — the API is. */
export type AccountsSurfaceProps = {
  header: { label: string; title: string; subtitle: string };
  /** Roles this caller may create, in display order. */
  creatableRoles: CreatableRole[];
  addButtonLabel: string;
  createTitle: string;
  createDescription: string;
  emptyTitle: string;
  emptyDescription: string;
  /** Where "type the full profile yourself" goes when Doctor is picked.
   *  Required if `creatableRoles` includes "doctor" — the full §1.7 form
   *  is far too tall for the modal, so that path opens its own page. */
  manualDoctorHref?: string;
};

type SortKey = "account" | "role" | "institution" | "status";

/** What a row is listed and sorted by: the login email. Doctors created
 *  before migration 0020, and rejected doctors' tombstones, have none. */
function loginOf(a: AccountRosterEntry): string {
  return a.email ?? a.username;
}
type SortDir = "asc" | "desc";

// Normalised status, unifying the account-level `disabled_at` flag (admins,
// healthworkers) with the doctor.active mirror. `active` drives the pill
// colour and the status filter; `label` is the display string. An
// operating account given a setup code is "awaiting setup" until it has
// chosen a password, and "setup expired" once the code has lapsed.
type Tone = "active" | "pending" | "inactive";

function deriveStatus(a: AccountRosterEntry): { active: boolean; label: string; tone: Tone } {
  if (a.role === "doctor") {
    const active = a.doctorActive !== false;
    return { active, label: active ? "Active" : "Inactive", tone: active ? "active" : "inactive" };
  }
  if (a.disabledAt !== null) return { active: false, label: "Disabled", tone: "inactive" };
  if (a.setupCodeExpiresAt) {
    const expired = new Date(a.setupCodeExpiresAt).getTime() <= Date.now();
    return { active: true, label: expired ? "Setup expired" : "Awaiting setup", tone: "pending" };
  }
  return { active: true, label: "Active", tone: "active" };
}

export function AccountsSurface({
  header,
  creatableRoles,
  addButtonLabel,
  createTitle,
  createDescription,
  emptyTitle,
  emptyDescription,
  manualDoctorHref,
}: AccountsSurfaceProps) {
  const { data, error, isLoading, refetch } = useAccountRoster();
  const [createOpen, setCreateOpen] = useState(false);
  // The drawer tracks a username, not a row snapshot, so it always reflects
  // fresh roster data after an edit/disable (and auto-closes on delete).
  const [openUsername, setOpenUsername] = useState<string | null>(null);

  const [query, setQuery] = useState("");
  const [roleFilter, setRoleFilter] = useState<"all" | AccountRole>("all");
  const [statusFilter, setStatusFilter] = useState<"all" | "active" | "inactive">("all");
  const [sortKey, setSortKey] = useState<SortKey>("role");
  const [sortDir, setSortDir] = useState<SortDir>("asc");

  const accounts = useMemo(() => data ?? [], [data]);
  const selected = accounts.find((a) => a.username === openUsername) ?? null;

  // A role column and role filter only earn their space when the roster
  // actually mixes roles. An admin's roster is healthworkers only, so both
  // would be dead weight there.
  const rolesPresent = useMemo(() => [...new Set(accounts.map((a) => a.role))], [accounts]);
  const showRole = rolesPresent.length > 1;
  // Likewise the institution column: only once some account has one.
  const showInstitution = useMemo(() => accounts.some((a) => a.institution), [accounts]);

  const stats = useMemo(() => {
    let active = 0;
    let inactive = 0;
    for (const a of accounts) deriveStatus(a).active ? active++ : inactive++;
    return { total: accounts.length, active, inactive };
  }, [accounts]);

  const rows = useMemo(() => {
    const q = query.trim().toLowerCase();
    const filtered = accounts.filter((a) => {
      if (
        q &&
        !a.username.toLowerCase().includes(q) &&
        !(a.email ?? "").includes(q) &&
        !(a.fullName ?? "").toLowerCase().includes(q) &&
        !(a.institution?.name ?? "").toLowerCase().includes(q)
      )
        return false;
      if (roleFilter !== "all" && a.role !== roleFilter) return false;
      if (statusFilter !== "all") {
        const active = deriveStatus(a).active;
        if (statusFilter === "active" && !active) return false;
        if (statusFilter === "inactive" && active) return false;
      }
      return true;
    });
    const dir = sortDir === "asc" ? 1 : -1;
    const cmp = (a: AccountRosterEntry, b: AccountRosterEntry): number => {
      const byLogin = loginOf(a).localeCompare(loginOf(b));
      if (sortKey === "account") return byLogin * dir;
      if (sortKey === "role")
        return (ROLE_LABEL[a.role].localeCompare(ROLE_LABEL[b.role]) || byLogin) * dir;
      if (sortKey === "institution") {
        // Accounts with none go last, whichever way.
        const ia = a.institution?.name;
        const ib = b.institution?.name;
        if (!ia || !ib) return ia ? -1 : ib ? 1 : byLogin * dir;
        return (ia.localeCompare(ib) || byLogin) * dir;
      }
      const sa = deriveStatus(a).active ? 0 : 1;
      const sb = deriveStatus(b).active ? 0 : 1;
      return (sa - sb || byLogin) * dir;
    };
    return [...filtered].sort(cmp);
  }, [accounts, query, roleFilter, statusFilter, sortKey, sortDir]);

  const toggleSort = (key: SortKey) => {
    if (key === sortKey) {
      setSortDir((d) => (d === "asc" ? "desc" : "asc"));
    } else {
      setSortKey(key);
      setSortDir("asc");
    }
  };

  const filtersActive = query.trim() !== "" || roleFilter !== "all" || statusFilter !== "all";

  return (
    <div className="mx-auto flex max-w-7xl flex-col gap-8 px-6 py-12">
      <div className="flex flex-wrap items-end justify-between gap-4">
        <PageHeader label={header.label} title={header.title} subtitle={header.subtitle} />
        <Button onClick={() => setCreateOpen(true)}>
          <Plus className="h-4 w-4" />
          {addButtonLabel}
        </Button>
      </div>

      {error ? <ApiErrorBanner error={error} onRetry={() => refetch()} /> : null}

      <div className="flex flex-wrap gap-3">
        <StatChip label="Total" value={stats.total} />
        <StatChip label="Active" value={stats.active} tone="positive" />
        <StatChip label="Inactive" value={stats.inactive} tone="negative" />
      </div>

      <div className="flex flex-col gap-6 lg:flex-row lg:items-start">
        <div className="flex min-w-0 flex-1 flex-col gap-3">
          <Card variant="flat" className="flex flex-col">
            <div className="flex flex-col gap-3 border-b border-[var(--border)] p-4 sm:flex-row sm:items-center">
              <div className="relative flex-1">
                <Search className="pointer-events-none absolute left-3.5 top-1/2 h-4 w-4 -translate-y-1/2 text-[var(--muted-foreground)]" />
                <Input
                  value={query}
                  onChange={(e) => setQuery(e.target.value)}
                  placeholder="Search by email, name or username…"
                  className="h-11 pl-10"
                  aria-label="Search accounts"
                />
              </div>
              <div className="flex gap-3">
                {showRole ? (
                  <Select
                    value={roleFilter}
                    onChange={(e) => setRoleFilter(e.target.value as "all" | AccountRole)}
                    className="h-11 w-full sm:w-44"
                    aria-label="Filter by role"
                  >
                    <option value="all">All roles</option>
                    {rolesPresent.map((r) => (
                      <option key={r} value={r}>
                        {ROLE_LABEL[r]}
                      </option>
                    ))}
                  </Select>
                ) : null}
                <Select
                  value={statusFilter}
                  onChange={(e) => setStatusFilter(e.target.value as "all" | "active" | "inactive")}
                  className="h-11 w-full sm:w-40"
                  aria-label="Filter by status"
                >
                  <option value="all">All statuses</option>
                  <option value="active">Active</option>
                  <option value="inactive">Inactive</option>
                </Select>
              </div>
            </div>

            {isLoading || !data ? (
              <div className="p-10 text-center text-sm text-[var(--muted-foreground)]">
                Loading…
              </div>
            ) : rows.length === 0 ? (
              <div className="p-6">
                <EmptyState
                  Icon={Users}
                  title={filtersActive ? "No accounts match these filters" : emptyTitle}
                  description={
                    filtersActive
                      ? "Try a different search term or clear the role/status filters."
                      : emptyDescription
                  }
                  action={
                    filtersActive ? (
                      <Button
                        variant="secondary"
                        onClick={() => {
                          setQuery("");
                          setRoleFilter("all");
                          setStatusFilter("all");
                        }}
                      >
                        Clear filters
                      </Button>
                    ) : (
                      <Button onClick={() => setCreateOpen(true)}>
                        <Plus className="h-4 w-4" />
                        {addButtonLabel}
                      </Button>
                    )
                  }
                />
              </div>
            ) : (
              <table className="w-full text-sm">
                <thead>
                  <tr className="border-b border-[var(--border)] text-left">
                    <SortableTh
                      label="Account"
                      sortKey="account"
                      active={sortKey}
                      dir={sortDir}
                      onSort={toggleSort}
                    />
                    {showRole ? (
                      <SortableTh
                        label="Role"
                        sortKey="role"
                        active={sortKey}
                        dir={sortDir}
                        onSort={toggleSort}
                      />
                    ) : null}
                    {showInstitution ? (
                      <SortableTh
                        label="Institution"
                        sortKey="institution"
                        active={sortKey}
                        dir={sortDir}
                        onSort={toggleSort}
                      />
                    ) : null}
                    <SortableTh
                      label="Status"
                      sortKey="status"
                      active={sortKey}
                      dir={sortDir}
                      onSort={toggleSort}
                    />
                    <th className="px-5 py-3" />
                  </tr>
                </thead>
                <tbody>
                  {rows.map((account) => (
                    <AccountRow
                      key={account.username}
                      account={account}
                      showRole={showRole}
                      showInstitution={showInstitution}
                      selected={account.username === openUsername}
                      onOpen={() => setOpenUsername(account.username)}
                    />
                  ))}
                </tbody>
              </table>
            )}
          </Card>

          {data && rows.length > 0 ? (
            <p className="text-xs tabular-nums text-[var(--muted-foreground)]">
              Showing {rows.length} of {accounts.length}{" "}
              {accounts.length === 1 ? "account" : "accounts"}.
            </p>
          ) : null}
        </div>

        {selected ? (
          <AccountPanel account={selected} onClose={() => setOpenUsername(null)} />
        ) : null}
      </div>

      <CreateAccountModal
        open={createOpen}
        onClose={() => setCreateOpen(false)}
        roles={creatableRoles}
        title={createTitle}
        description={createDescription}
        manualDoctorHref={manualDoctorHref}
      />
    </div>
  );
}

// ── grid pieces ─────────────────────────────────────────────────────────

function StatChip({
  label,
  value,
  tone = "neutral",
}: {
  label: string;
  value: number;
  tone?: "neutral" | "positive" | "negative";
}) {
  const dot =
    tone === "positive"
      ? "bg-emerald-500"
      : tone === "negative"
        ? "bg-rose-500"
        : "bg-[var(--muted-foreground)]";
  return (
    <div className="inline-flex items-center gap-2 rounded-xl border border-[var(--border)] bg-[var(--card)] px-3.5 py-2">
      <span className={cn("h-1.5 w-1.5 rounded-full", dot)} aria-hidden />
      <span className="text-section-heading tabular-nums">{value}</span>
      <span className="text-xs text-[var(--muted-foreground)]">{label}</span>
    </div>
  );
}

function SortableTh({
  label,
  sortKey,
  active,
  dir,
  onSort,
}: {
  label: string;
  sortKey: SortKey;
  active: SortKey;
  dir: SortDir;
  onSort: (key: SortKey) => void;
}) {
  const isActive = active === sortKey;
  return (
    <th className="px-5 py-3">
      <button
        type="button"
        onClick={() => onSort(sortKey)}
        className="group inline-flex items-center gap-1.5 text-field-label text-[var(--muted-foreground)] transition-colors hover:text-[var(--foreground)]"
      >
        {label}
        {isActive ? (
          dir === "asc" ? (
            <ArrowUp className="h-3 w-3 text-[var(--accent)]" />
          ) : (
            <ArrowDown className="h-3 w-3 text-[var(--accent)]" />
          )
        ) : (
          <ChevronsUpDown className="h-3 w-3 opacity-0 transition-opacity group-hover:opacity-60" />
        )}
      </button>
    </th>
  );
}

function RoleBadge({ role }: { role: AccountRole }) {
  return (
    <span className="inline-flex items-center rounded-full border border-[var(--border)] bg-[var(--muted)]/50 px-2.5 py-0.5 text-xs font-medium text-[var(--muted-foreground)]">
      {ROLE_LABEL[role]}
    </span>
  );
}

const TONE_CLASSES: Record<Tone, { pill: string; dot: string }> = {
  active: { pill: "border-emerald-200 bg-emerald-50 text-emerald-700", dot: "bg-emerald-500" },
  pending: { pill: "border-amber-200 bg-amber-50 text-amber-800", dot: "bg-amber-500" },
  inactive: { pill: "border-rose-200 bg-rose-50 text-rose-700", dot: "bg-rose-500" },
};

function StatePill({ tone, label }: { tone: Tone; label: string }) {
  return (
    <span
      className={cn(
        "inline-flex items-center gap-1.5 rounded-full border px-2.5 py-0.5 text-xs font-medium",
        TONE_CLASSES[tone].pill,
      )}
    >
      <span className={cn("h-1.5 w-1.5 rounded-full", TONE_CLASSES[tone].dot)} aria-hidden />
      {label}
    </span>
  );
}

function AccountRow({
  account,
  showRole,
  showInstitution,
  selected,
  onOpen,
}: {
  account: AccountRosterEntry;
  showRole: boolean;
  showInstitution: boolean;
  selected: boolean;
  onOpen: () => void;
}) {
  const status = deriveStatus(account);
  const isDoctor = account.role === "doctor";
  const Icon = isDoctor ? Stethoscope : account.role === "sys-admin" ? ShieldCheck : UserCog;

  return (
    // biome-ignore lint/a11y/useSemanticElements: table row acting as a button — HTML forbids <button> inside <tr>; role/tabIndex/aria-pressed + key handler replicate it.
    <tr
      onClick={onOpen}
      tabIndex={0}
      role="button"
      aria-pressed={selected}
      onKeyDown={(e) => {
        if (e.key === "Enter" || e.key === " ") {
          e.preventDefault();
          onOpen();
        }
      }}
      className={cn(
        "cursor-pointer border-b border-[var(--border)] outline-none transition-colors last:border-0 hover:bg-[var(--muted)]/40 focus-visible:bg-[var(--muted)]/40",
        selected && "bg-[var(--accent)]/5 hover:bg-[var(--accent)]/5",
      )}
    >
      <td className="px-5 py-3.5">
        <div className="flex items-center gap-3">
          <div className="flex h-9 w-9 shrink-0 items-center justify-center rounded-xl bg-[var(--muted)]">
            <Icon className="h-4 w-4 text-[var(--muted-foreground)]" />
          </div>
          <div className="min-w-0">
            <p className="truncate font-medium text-[var(--foreground)]">{loginOf(account)}</p>
            {/* The username is how they sign in until #221 moves sign-in
                to the email, so it stays visible. */}
            <p className="truncate text-xs text-[var(--muted-foreground)]">
              {[account.fullName, account.email ? account.username : null]
                .filter(Boolean)
                .join(" · ")}
            </p>
          </div>
        </div>
      </td>
      {showRole ? (
        <td className="px-5 py-3.5">
          <RoleBadge role={account.role} />
        </td>
      ) : null}
      {showInstitution ? (
        <td className="px-5 py-3.5 text-sm text-[var(--muted-foreground)]">
          {account.institution?.name ?? "—"}
        </td>
      ) : null}
      <td className="px-5 py-3.5">
        <StatePill tone={status.tone} label={status.label} />
      </td>
      <td className="px-5 py-3.5 text-right">
        <ChevronRight className="ml-auto h-4 w-4 text-[var(--muted-foreground)]" />
      </td>
    </tr>
  );
}

// ── create ─────────────────────────────────────────────────────────────

function CreateAccountModal({
  open,
  onClose,
  roles,
  title,
  description,
  manualDoctorHref,
}: {
  open: boolean;
  onClose: () => void;
  roles: CreatableRole[];
  title: string;
  description: string;
  manualDoctorHref?: string;
}) {
  const create = useCreateOperatingAccount();
  const institutions = useInstitutions();
  const [email, setEmail] = useState("");
  const [fullName, setFullName] = useState("");
  const [contact, setContact] = useState("");
  const [emailSetupCode, setEmailSetupCode] = useState(false);
  const [role, setRole] = useState<CreatableRole>(roles[0]);
  // The institution picked: undefined follows the email's domain, as the
  // server does when none is named; "" is none.
  const [institutionPick, setInstitutionPick] = useState<string | undefined>(undefined);
  const matched = institutionForEmail(institutions.data, email);
  const [localError, setLocalError] = useState<string | null>(null);
  // The account just created, whose setup code is on screen. The code is
  // shown once, so the modal stays open on it until the admin closes it.
  const [created, setCreated] = useState<CreateOperatingAccountResponse | null>(null);

  const reset = () => {
    setEmail("");
    setFullName("");
    setContact("");
    setEmailSetupCode(false);
    setRole(roles[0]);
    setInstitutionPick(undefined);
    setLocalError(null);
    setCreated(null);
    create.reset();
  };

  const close = () => {
    reset();
    onClose();
  };

  const submit = (e: React.FormEvent) => {
    e.preventDefault();
    setLocalError(null);
    // Doctors never reach here — that branch renders the invite panel, which
    // owns its own submit. Guarding also narrows `role` for POST /accounts.
    if (role === "doctor") return;
    const emailErr = emailError(email);
    if (emailErr) return setLocalError(emailErr);
    create.mutate(
      {
        // The server trims and lowercases the email, and derives the
        // username from it (D23). No password: the person chooses one
        // with the setup code (D28).
        email: email.trim(),
        role,
        fullName: fullName.trim() || undefined,
        contact: contact.trim() || undefined,
        emailSetupCode,
        // Omitted unless picked: the server then uses the email's domain.
        ...(institutionPick !== undefined ? { institutionId: institutionPick || null } : {}),
      },
      { onSuccess: setCreated },
    );
  };

  const ids = useId();

  return (
    <Modal open={open} onClose={close} title={title} description={description}>
      {/* The role picker sits ABOVE the body rather than inside it: it
          decides which body you get, and a doctor's invite form is its own
          <form>, which can't legally nest inside the operating-account one. */}
      <div className="flex flex-col gap-4">
        {/* With one creatable role there is nothing to choose — the role is
            fixed and stated in the modal description instead. */}
        {created ? (
          <CreatedAccount account={created} onDone={close} />
        ) : roles.length > 1 ? (
          <Field label="Role" htmlFor={`${ids}-role`}>
            <Select
              id={`${ids}-role`}
              value={role}
              onChange={(e) => setRole(e.target.value as CreatableRole)}
            >
              {roles.map((r) => (
                <option key={r} value={r}>
                  {ROLE_LABEL[r]}
                </option>
              ))}
            </Select>
          </Field>
        ) : null}

        {created ? null : role === "doctor" ? (
          <InvitePanel
            showHeading={false}
            onDone={close}
            extra={
              <div className="flex flex-col gap-2 border-t border-[var(--border)] pt-4">
                <p className="text-xs text-[var(--muted-foreground)]">
                  They fill in their own clinical profile and you approve it before they can log in
                  — so they&rsquo;ll appear in this list once they&rsquo;ve finished setting up, not
                  straight away.
                </p>
                {manualDoctorHref ? (
                  <Link
                    href={manualDoctorHref}
                    onClick={close}
                    className="w-fit text-xs font-medium text-[var(--accent)] underline-offset-4 hover:underline"
                  >
                    Need to type the full profile yourself?
                  </Link>
                ) : null}
              </div>
            }
          />
        ) : (
          <form onSubmit={submit} className="flex flex-col gap-4">
            <Field label="Email" htmlFor={`${ids}-email`}>
              <Input
                id={`${ids}-email`}
                type="email"
                value={email}
                onChange={(e) => setEmail(e.target.value)}
                placeholder="name@clinic.lk"
                autoComplete="off"
                autoFocus
              />
              <EmailHint email={email} />
            </Field>
            {/* Only once there are institutions: before then it's "None". */}
            {institutions.data && institutions.data.length > 0 ? (
              <Field label="Institution" htmlFor={`${ids}-institution`}>
                <Select
                  id={`${ids}-institution`}
                  value={institutionPick ?? matched?.id ?? ""}
                  onChange={(e) => setInstitutionPick(e.target.value)}
                >
                  <option value="">None</option>
                  {institutions.data.map((institution) => (
                    <option key={institution.id} value={institution.id}>
                      {institution.name}
                    </option>
                  ))}
                </Select>
                {institutionPick === undefined && matched ? (
                  <p className="text-xs text-[var(--muted-foreground)]">
                    Chosen from the email address. You can change it.
                  </p>
                ) : null}
              </Field>
            ) : null}
            <Field label="Full name (optional)" htmlFor={`${ids}-name`}>
              <Input
                id={`${ids}-name`}
                value={fullName}
                onChange={(e) => setFullName(e.target.value)}
                placeholder="e.g. Alice Adams"
              />
            </Field>
            <Field label="Phone / contact (optional)" htmlFor={`${ids}-contact`}>
              <Input
                id={`${ids}-contact`}
                value={contact}
                onChange={(e) => setContact(e.target.value)}
                placeholder="e.g. +94 77 123 4567"
              />
            </Field>
            <p className="text-xs text-[var(--muted-foreground)]">
              They choose their own password with a one-time setup code, which you get once the
              account exists.
            </p>
            <EmailSetupCodeOption
              accountRole={role}
              email={email}
              checked={emailSetupCode}
              onChange={setEmailSetupCode}
            />

            {localError ? <ErrorBanner>{localError}</ErrorBanner> : null}
            {create.error ? <ErrorBanner>{explainError(create.error.error)}</ErrorBanner> : null}

            <div className="mt-2 flex justify-end gap-2">
              <Button type="button" variant="ghost" onClick={close}>
                Cancel
              </Button>
              <Button type="submit" disabled={create.isPending}>
                {create.isPending ? "Creating…" : "Create account"}
              </Button>
            </div>
          </form>
        )}
      </div>
    </Modal>
  );
}

function CreatedAccount({
  account,
  onDone,
}: {
  account: CreateOperatingAccountResponse;
  onDone: () => void;
}) {
  return (
    <div className="flex flex-col gap-4">
      <p className="text-sm">
        <span className="font-medium">{account.email}</span> can sign in once they&rsquo;ve chosen a
        password. Their username is <span className="font-mono">{account.username}</span>.
        {account.institution ? (
          <>
            {" "}
            They belong to <span className="font-medium">{account.institution.name}</span>.
          </>
        ) : null}
      </p>
      {account.setup ? (
        <SetupCodeCard setup={account.setup} />
      ) : (
        <ErrorBanner>
          The account was created, but its setup code couldn&rsquo;t be issued. Open the account and
          reset its password to issue one.
        </ErrorBanner>
      )}
      <div className="flex justify-end">
        <Button onClick={onDone}>Done</Button>
      </div>
    </div>
  );
}

function Field({
  label,
  htmlFor,
  children,
  error,
}: {
  label: string;
  htmlFor?: string;
  children: React.ReactNode;
  error?: string;
}) {
  return (
    <div className="flex flex-col gap-1.5">
      <Label htmlFor={htmlFor}>{label}</Label>
      {children}
      {error ? <p className="text-xs text-rose-600">{error}</p> : null}
    </div>
  );
}
