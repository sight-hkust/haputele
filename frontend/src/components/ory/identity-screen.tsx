"use client";

import type { ReactNode } from "react";
import Link from "next/link";
import { motion } from "framer-motion";

import { BrandLogo } from "@/components/brand/brand-logo";
import { Card } from "@/components/primitives/card";
import { SectionLabel } from "@/components/primitives/section-label";
import { AppVersion } from "@/components/shell/app-version";
import { fadeInUp } from "@/lib/motion";

/**
 * Page shell for the Kratos screens (recovery, settings, error). They sit outside
 * the (app) layout: someone redeeming a setup code has a Kratos session but no
 * app session yet, and must not be bounced to /login. Same brand strip, ambient
 * glows and version footer as the login page; one narrow column.
 */
export function IdentityScreen({
  eyebrow,
  title,
  description,
  children,
  footer,
}: {
  eyebrow: string;
  title: string;
  description?: ReactNode;
  /** The card's content: a flow form, or the actions for a state with no form. */
  children?: ReactNode;
  /** Quiet links under the card (back to sign-in…). */
  footer?: ReactNode;
}) {
  return (
    <main className="relative flex min-h-screen flex-col overflow-hidden">
      <div className="pointer-events-none absolute inset-0 -z-10">
        <div className="absolute -left-32 top-0 h-[520px] w-[520px] rounded-full bg-[var(--accent)]/[0.04] blur-[150px]" />
        <div className="absolute -right-32 bottom-0 h-[520px] w-[520px] rounded-full bg-[var(--accent-secondary)]/[0.05] blur-[150px]" />
      </div>

      <div className="px-6 py-6 sm:px-8">
        <div className="mx-auto flex max-w-6xl items-center justify-between">
          <Link href="/" aria-label="HapuTele home">
            <BrandLogo />
          </Link>
          <span className="hidden text-xs text-[var(--muted-foreground)] sm:block">
            Telemedicine · Sri Lanka
          </span>
        </div>
      </div>

      <motion.div
        initial="hidden"
        animate="visible"
        variants={fadeInUp}
        className="mx-auto flex w-full max-w-md flex-1 flex-col justify-center gap-6 px-6 pb-16 sm:px-0"
      >
        <div className="flex flex-col gap-3">
          <SectionLabel>{eyebrow}</SectionLabel>
          <h1 className="text-page-heading">{title}</h1>
          {description && (
            <div className="text-clinical-value text-[var(--muted-foreground)]">{description}</div>
          )}
        </div>
        {children && <Card className="flex flex-col gap-4 p-6">{children}</Card>}
        {footer && <div className="text-sm text-[var(--muted-foreground)]">{footer}</div>}
      </motion.div>

      <footer className="px-6 py-3 text-right">
        <AppVersion />
      </footer>
    </main>
  );
}

/** The minimal "Loading…" every guard in the app shows. */
export function IdentityLoading({ label = "Loading…" }: { label?: string }) {
  return (
    <main className="flex min-h-screen items-center justify-center">
      <span role="status" className="text-sm text-[var(--muted-foreground)]">
        {label}
      </span>
    </main>
  );
}

/** An inline text link in the screen's footer or description. */
export function QuietLink({ href, children }: { href: string; children: ReactNode }) {
  return (
    <Link
      href={href}
      className="font-medium text-[var(--foreground)] underline decoration-[var(--border)] underline-offset-4 transition-colors hover:decoration-[var(--accent)]"
    >
      {children}
    </Link>
  );
}
