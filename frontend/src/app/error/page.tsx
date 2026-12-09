"use client";

import { Suspense, useEffect, useState } from "react";
import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { ArrowRight } from "lucide-react";

import { IdentityLoading, IdentityScreen, QuietLink } from "@/components/ory/identity-screen";
import { buttonVariants } from "@/components/primitives/button";
import { explainError } from "@/lib/error-codes";
import { kratos, kratosErrorText, kratosFailure } from "@/lib/ory";

// The identity error page. This route segment (app/error/page.tsx, URL /error)
// is not app/error.tsx, Next's error boundary for the root segment; the two
// coexist. Both Ory services send the browser here:
//   - Kratos (`selfservice.flows.error.ui_url`) with ?id=<flow error id>, whose
//     details we fetch from Kratos;
//   - Hydra (`urls.error`) with OAuth2's ?error=&error_description=.
// Neither carries anything secret, but both are shown as plain text only.

type Details = { title: string; detail?: string; code?: number | string };

const GENERIC = "Something went wrong while signing you in. Start again from the sign-in page.";

export default function ErrorPage() {
  return (
    <Suspense fallback={<IdentityLoading />}>
      <IdentityError />
    </Suspense>
  );
}

function IdentityError() {
  const search = useSearchParams();
  const errorId = search.get("id");
  const oauthError = search.get("error");
  const oauthDescription = search.get("error_description");
  const [details, setDetails] = useState<Details | null>(null);

  useEffect(() => {
    if (!errorId) {
      setDetails(
        oauthError
          ? {
              title: GENERIC,
              detail: oauthDescription ?? undefined,
              code: oauthError,
            }
          : { title: GENERIC },
      );
      return;
    }
    let cancelled = false;
    (async () => {
      try {
        const flowError = await kratos.getFlowError({ id: errorId });
        const error = (flowError.error ?? {}) as {
          id?: string;
          code?: number;
          reason?: string;
          message?: string;
        };
        if (!cancelled)
          setDetails({
            title: kratosErrorText(error.id, GENERIC),
            detail: error.reason ?? error.message,
            code: error.code,
          });
      } catch (err) {
        const { status } = await kratosFailure(err);
        if (cancelled) return;
        // Kratos keeps error records only briefly; an old link finds nothing.
        setDetails(
          status === 404
            ? { title: "This error has expired. Start again from the sign-in page." }
            : { title: explainError("network_error") },
        );
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [errorId, oauthError, oauthDescription]);

  if (!details) return <IdentityLoading />;
  return (
    <IdentityScreen
      eyebrow="Sign-in problem"
      title="Something went wrong"
      description={details.title}
      footer={
        <>
          Forgot your password? <QuietLink href="/recovery">Reset it</QuietLink>
        </>
      }
    >
      {(details.detail || details.code) && (
        // Ops handle, like the root error boundary's: quote it in a bug report.
        <p className="break-words rounded-lg border border-[var(--border)] bg-[var(--muted)]/40 px-3 py-2 text-xs text-[var(--muted-foreground)]">
          {details.detail}
          {details.code && <span className="font-mono opacity-70"> · {details.code}</span>}
        </p>
      )}
      <Link href="/login" className={buttonVariants({ size: "lg", className: "w-full sm:w-fit" })}>
        Go to sign-in
        <ArrowRight
          className="h-4 w-4 transition-transform group-hover:translate-x-1"
          aria-hidden
        />
      </Link>
    </IdentityScreen>
  );
}
