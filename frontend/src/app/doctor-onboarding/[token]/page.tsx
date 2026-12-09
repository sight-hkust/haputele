"use client";

import { useEffect, useState } from "react";
import { useParams } from "next/navigation";
import Link from "next/link";
import { motion } from "framer-motion";
import { ArrowRight, AlertCircle, CheckCircle2 } from "lucide-react";

import { BrandLogo } from "@/components/brand/brand-logo";
import { DoctorForm, type DoctorFormPayload } from "@/components/admin/doctor-form";
import { Card } from "@/components/primitives/card";
import { SectionLabel } from "@/components/primitives/section-label";
import { ApiError, api } from "@/lib/api";
import { explainError } from "@/lib/error-codes";
import { fadeIn, fadeInUp, staggerTight } from "@/lib/motion";
import { flowIdOf, stashSetupCode } from "@/lib/setup-code-handoff";
import type { SetupCode } from "@/types/api";

// Only new-doctor invites have this page (#220). An existing doctor's setup
// code is redeemed on /recovery, so their links never come here.
type PeekResponse = {
  mode: "new";
  email: string;
  familyName?: string | null;
};

type PageState =
  | { mode: "loading" }
  | { mode: "invalid"; reason: string }
  | { mode: "ready"; peek: PeekResponse }
  // `setup` is the doctor's setup code, to choose a password with; null if
  // it couldn't be issued.
  | { mode: "submitted"; setup: SetupCode | null };

export default function DoctorOnboardingPage() {
  const params = useParams<{ token: string }>();
  const token = Array.isArray(params.token) ? params.token[0] : params.token;

  const [state, setState] = useState<PageState>({ mode: "loading" });

  useEffect(() => {
    if (!token) return;
    let cancelled = false;
    (async () => {
      try {
        const peek = await api<PeekResponse>(`/doctor-onboarding/${token}`, {
          skipAuthRedirect: true,
        });
        if (!cancelled) setState({ mode: "ready", peek });
      } catch (err) {
        if (cancelled) return;
        if (err instanceof ApiError && (err.status === 404 || err.status === 409)) {
          setState({ mode: "invalid", reason: explainError(err.error) });
        } else {
          setState({
            mode: "invalid",
            reason: "Couldn't reach the server. Try again in a moment.",
          });
        }
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [token]);

  return (
    <main className="relative min-h-screen overflow-hidden">
      <div className="pointer-events-none absolute inset-0 -z-10">
        <div className="absolute -left-32 top-0 h-[520px] w-[520px] rounded-full bg-[var(--accent)]/[0.04] blur-[150px]" />
        <div className="absolute -right-32 bottom-0 h-[520px] w-[520px] rounded-full bg-[var(--accent-secondary)]/[0.05] blur-[150px]" />
      </div>

      <div className="absolute inset-x-0 top-0 z-10 px-6 py-6 sm:px-8">
        <div className="mx-auto flex max-w-6xl items-center justify-between">
          <BrandLogo />
          <span className="hidden text-xs text-[var(--muted-foreground)] sm:block">
            Practitioner onboarding
          </span>
        </div>
      </div>

      <div
        className={`mx-auto flex min-h-screen ${
          state.mode === "ready" ? "max-w-4xl items-start" : "max-w-2xl items-center"
        } justify-center px-6 py-24 sm:px-8`}
      >
        {state.mode === "loading" && <LoadingPanel />}
        {state.mode === "invalid" && <InvalidPanel reason={state.reason} />}
        {state.mode === "submitted" && <SubmittedPanel setup={state.setup} />}
        {state.mode === "ready" && (
          <NewDoctorPanel
            token={token}
            peek={state.peek}
            onDone={(setup) => setState({ mode: "submitted", setup })}
            onInvalid={(reason) => setState({ mode: "invalid", reason })}
          />
        )}
      </div>
    </main>
  );
}

/* ──────────────────────────────────────────────────────────────────
 * Loading / invalid / success
 * ────────────────────────────────────────────────────────────────── */

function LoadingPanel() {
  return <span className="text-sm text-[var(--muted-foreground)]">Checking your invitation…</span>;
}

function InvalidPanel({ reason }: { reason: string }) {
  return (
    <motion.div
      initial="hidden"
      animate="visible"
      variants={staggerTight}
      className="flex max-w-md flex-col items-start gap-6"
    >
      <motion.div variants={fadeInUp}>
        <SectionLabel className="border-rose-300/40 bg-rose-100/40">
          <span className="text-rose-700">Invite unavailable</span>
        </SectionLabel>
      </motion.div>
      <motion.div variants={fadeInUp} className="flex items-start gap-3">
        <AlertCircle className="mt-1 h-6 w-6 flex-shrink-0 text-rose-600" />
        <h1 className="text-page-heading">This link can&rsquo;t be used.</h1>
      </motion.div>
      <motion.p
        variants={fadeIn}
        className="text-base leading-relaxed text-[var(--muted-foreground)]"
      >
        {reason}
      </motion.p>
    </motion.div>
  );
}

/** Submitted: the profile waits for approval, and the doctor chooses a
 *  password now, with the setup code the submit returned. */
function SubmittedPanel({ setup }: { setup: SetupCode | null }) {
  // Hand the code to /recovery in this tab, so the doctor doesn't retype it.
  const flowId = setup?.link ? flowIdOf(setup.link) : null;
  useEffect(() => {
    if (flowId && setup?.code) stashSetupCode(flowId, setup.code);
  }, [flowId, setup?.code]);

  return (
    <motion.div
      initial="hidden"
      animate="visible"
      variants={staggerTight}
      className="flex max-w-md flex-col items-start gap-6"
    >
      <motion.div variants={fadeInUp}>
        <SectionLabel pulse>Submitted</SectionLabel>
      </motion.div>
      <motion.div variants={fadeInUp} className="flex items-start gap-3">
        <CheckCircle2 className="mt-1 h-6 w-6 flex-shrink-0 text-emerald-600" />
        <h1 className="text-page-heading">Submitted for review.</h1>
      </motion.div>
      {setup?.link ? (
        <>
          <motion.p
            variants={fadeIn}
            className="text-base leading-relaxed text-[var(--muted-foreground)]"
          >
            Now choose the password you&rsquo;ll sign in with. You can sign in once an administrator
            approves your profile; we&rsquo;ll email you when they do.
          </motion.p>
          <motion.div variants={fadeIn} className="flex flex-col gap-3">
            <p className="text-sm text-[var(--muted-foreground)]">
              Your setup code is{" "}
              <span className="font-mono font-semibold tracking-widest text-[var(--foreground)]">
                {setup.code}
              </span>
              . It&rsquo;s filled in for you on the next page.
            </p>
            <Link
              href={setup.link}
              className="inline-flex h-11 w-fit items-center gap-2 rounded-xl bg-gradient-to-r from-[var(--accent)] to-[var(--accent-secondary)] px-5 text-sm font-medium text-[var(--accent-foreground)] shadow-sm"
            >
              Choose your password <ArrowRight className="h-4 w-4" />
            </Link>
          </motion.div>
        </>
      ) : (
        <motion.p
          variants={fadeIn}
          className="text-base leading-relaxed text-[var(--muted-foreground)]"
        >
          An administrator will review your profile shortly. We couldn&rsquo;t start setting your
          password just now; once your profile is approved, an administrator can send you a setup
          code.
        </motion.p>
      )}
    </motion.div>
  );
}

/* ──────────────────────────────────────────────────────────────────
 * New doctor: full §1.7 profile form
 * ────────────────────────────────────────────────────────────────── */

function NewDoctorPanel({
  token,
  peek,
  onDone,
  onInvalid,
}: {
  token: string;
  peek: PeekResponse;
  onDone: (setup: SetupCode | null) => void;
  onInvalid: (reason: string) => void;
}) {
  const [submitting, setSubmitting] = useState(false);
  const [errorMessage, setErrorMessage] = useState<string | null>(null);
  const [errorMissing, setErrorMissing] = useState<string[] | undefined>(undefined);

  const onSubmit = async (payload: DoctorFormPayload) => {
    setErrorMessage(null);
    setErrorMissing(undefined);
    if (!payload.rubberStampImage) {
      setErrorMessage("Upload your rubber-stamp image.");
      return;
    }
    setSubmitting(true);
    try {
      const done = await api<{ setup: SetupCode | null }>(`/doctor-onboarding/${token}`, {
        method: "POST",
        body: {
          // Intentionally no `email` — the invite owns that value and
          // the server uses invite.email when creating the Doctor row.
          // Sending one here would just get dropped by the schema. No
          // `username` either (the server derives it from that email,
          // D23), and no password: the response carries a setup code.
          givenName: payload.givenName,
          familyName: payload.familyName,
          contact: payload.contact,
          slmcRegistrationNumber: payload.slmcRegistrationNumber,
          qualifications: payload.qualifications,
          practitionerAddress: payload.practitionerAddress,
          instituteName: payload.instituteName,
          instituteContact: payload.instituteContact,
          rubberStampImage: payload.rubberStampImage,
          defaultSignatureImage: payload.defaultSignatureImage,
        },
        skipAuthRedirect: true,
      });
      onDone(done.setup);
    } catch (err) {
      if (err instanceof ApiError && (err.status === 404 || err.status === 409)) {
        onInvalid(explainError(err.error));
      } else if (err instanceof ApiError) {
        if (err.error === "missing_prescription_fields") {
          setErrorMissing(err.detail?.missing as string[] | undefined);
          setErrorMessage("Some §1.7 mandatory fields couldn't be validated server-side.");
        } else {
          setErrorMessage(explainError(err.error));
        }
      } else {
        setErrorMessage("Couldn't reach the server. Try again in a moment.");
      }
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <motion.div
      initial="hidden"
      animate="visible"
      variants={staggerTight}
      className="flex w-full flex-col gap-7"
    >
      <motion.div variants={fadeInUp}>
        <SectionLabel pulse>Invite verified</SectionLabel>
      </motion.div>

      <motion.h1 variants={fadeInUp} className="text-page-heading">
        {peek.familyName ? (
          <>Welcome, Dr. {peek.familyName}.</>
        ) : (
          <>Set up your HapuTele account.</>
        )}
      </motion.h1>

      <motion.p
        variants={fadeInUp}
        className="max-w-2xl text-base leading-relaxed text-[var(--muted-foreground)]"
      >
        Fill in your full profile below. Once you submit, you&rsquo;ll choose your password, and an
        administrator will review your information before activating your account. You won&rsquo;t
        be able to sign in until that approval comes through.
      </motion.p>

      {/* Email is fixed by the invite — show read-only for clarity. */}
      <motion.div variants={fadeInUp}>
        <Card className="flex flex-wrap items-center justify-between gap-3 border-[var(--accent)]/20 bg-[var(--accent)]/[0.04] p-4">
          <div className="min-w-0">
            <div className="text-field-label text-[var(--muted-foreground)]">Invitation email</div>
            <div className="mt-1 break-words text-clinical-value">{peek.email}</div>
          </div>
          <span className="rounded-full bg-[var(--accent)]/10 px-2.5 py-1 text-xs text-[var(--accent)]">
            Locked
          </span>
        </Card>
      </motion.div>

      <motion.div variants={fadeInUp}>
        <Card variant="elevated" className="p-6 sm:p-8">
          <DoctorForm
            mode="create"
            // Pass the invited email so the form's email field is pre-filled
            // (the read-only locking happens via the embedded layout below).
            initial={{
              id: 0,
              username: "",
              givenName: "",
              familyName: peek.familyName ?? "",
              contact: "",
              email: peek.email,
              slmcRegistrationNumber: "",
              qualifications: "",
              practitionerAddress: "",
              instituteName: "",
              instituteContact: "",
              active: true,
            }}
            embedded="self-onboarding"
            submitting={submitting}
            errorMessage={errorMessage}
            errorMissingFields={errorMissing}
            submitLabel="Submit for review"
            onSubmit={onSubmit}
          />
        </Card>
      </motion.div>
    </motion.div>
  );
}
