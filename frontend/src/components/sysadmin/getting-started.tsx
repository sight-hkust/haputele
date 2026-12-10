"use client";

import Link from "next/link";
import { ArrowRight, CheckCircle2, Circle } from "lucide-react";

import { Card } from "@/components/primitives/card";
import { cn } from "@/lib/cn";
import { useAccountRoster, useInstitutions } from "@/lib/use-api";

// First-run setup only names the sys-admin (plan §3.8, D29). What the old
// wizard's later stages did happens here, signed in like any later change:
// the team's accounts, each with a setup code (§3.3), and, optionally, the
// institutions whose staff sign in with their own account (§9, #261). The
// checklist reads what's done from the roster and the institutions, and
// goes once every step that isn't optional is.

type Step = {
  title: string;
  detail: string;
  done: boolean;
  optional?: boolean;
  link?: { href: string; label: string };
};

export function GettingStarted() {
  const roster = useAccountRoster();
  const institutions = useInstitutions();
  // Advice, not a gate: say nothing until both load, or if they can't.
  if (!roster.data || !institutions.data) return null;

  const has = (role: string) => roster.data.some((account) => account.role === role);
  const accounts = { href: "/sysadmin/accounts", label: "Accounts" };
  const steps: Step[] = [
    {
      title: "Choose your password and sign in",
      detail: "Setup is complete. Change your password any time from Account security.",
      done: true,
    },
    {
      title: "Add an admin",
      detail:
        "Admins invite and approve doctors and manage health workers. Each new account gets a setup code to choose a password with.",
      done: has("admin"),
      link: accounts,
    },
    {
      title: "Add a health worker",
      detail: "Health workers register patients, book appointments and run the queue.",
      done: has("healthworker"),
      link: accounts,
    },
    {
      title: "Connect institutions (optional)",
      detail:
        "If a hospital or clinic wants its staff to sign in with their own work account, add it here. Skip this if not.",
      done: institutions.data.length > 0,
      optional: true,
      link: { href: "/sysadmin/institutions", label: "Institutions" },
    },
  ];
  if (steps.every((step) => step.done || step.optional)) return null;
  const remaining = steps.filter((step) => !step.done && !step.optional).length;

  return (
    <section aria-labelledby="getting-started-heading">
      <Card className="flex flex-col gap-4 p-6">
        <div className="flex items-baseline justify-between gap-4">
          <h2 id="getting-started-heading" className="text-section-heading">
            Getting started
          </h2>
          <span className="text-xs tabular-nums text-[var(--muted-foreground)]">
            {remaining} to go
          </span>
        </div>
        <ol className="flex flex-col divide-y divide-[var(--border)]">
          {steps.map((step) => (
            <li key={step.title} className="flex items-start gap-3 py-3 first:pt-0 last:pb-0">
              {step.done ? (
                <CheckCircle2 className="mt-0.5 size-5 shrink-0 text-emerald-600" aria-hidden />
              ) : (
                <Circle
                  className={cn(
                    "mt-0.5 size-5 shrink-0 text-[var(--muted-foreground)]",
                    step.optional && "opacity-60",
                  )}
                  aria-hidden
                />
              )}
              <div className="flex min-w-0 flex-1 flex-col gap-0.5">
                <span
                  className={cn(
                    "text-sm font-medium",
                    step.done && "text-[var(--muted-foreground)] line-through decoration-1",
                  )}
                >
                  {step.title}
                  <span className="sr-only">{step.done ? " (done)" : " (to do)"}</span>
                </span>
                {!step.done && (
                  <span className="text-sm text-[var(--muted-foreground)]">{step.detail}</span>
                )}
              </div>
              {!step.done && step.link && (
                <Link
                  href={step.link.href}
                  className="inline-flex min-h-11 shrink-0 items-center gap-1 rounded-xl px-3 text-sm font-medium text-[var(--accent)] hover:bg-[var(--muted)]/60 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--ring)]"
                >
                  {step.link.label} <ArrowRight className="size-4" aria-hidden />
                </Link>
              )}
            </li>
          ))}
        </ol>
      </Card>
    </section>
  );
}
