"use client";

import { useQueryClient } from "@tanstack/react-query";

import { Card } from "@/components/primitives/card";
import { ApiErrorBanner } from "@/components/primitives/error-banner";
import {
  ProfileSection,
  SelfPasswordSection,
  StatusHeader,
} from "@/components/sysadmin/account-sections";
import { useSysadminMe } from "@/lib/use-api";

// The signed-in ops account managing itself: edit its login email and
// profile; its password changes on the Account security page (Kratos).
// Deliberately no disable/delete — the singleton ops account can't lock
// itself out. Lives on the System page; everyone else is on /accounts.
export function SelfAccountSettings() {
  const qc = useQueryClient();
  const me = useSysadminMe();

  if (me.error) {
    return <ApiErrorBanner error={me.error} onRetry={() => me.refetch()} />;
  }
  if (!me.data) {
    return <Card className="p-8 text-center text-sm text-[var(--muted-foreground)]">Loading…</Card>;
  }

  return (
    <Card variant="elevated" className="flex flex-col gap-8 p-6">
      <StatusHeader active label="Active" sub="The ops super user — that's you" />
      <ProfileSection
        account={me.data}
        self
        onSaved={() => qc.invalidateQueries({ queryKey: ["sysadmin", "me"] })}
      />
      <SelfPasswordSection />
    </Card>
  );
}
