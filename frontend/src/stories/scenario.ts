import { delay, http, HttpResponse, type RequestHandler } from "msw";
import type { Role } from "@/lib/auth";
import type {
  AppointmentStatus,
  Doctor,
  DoctorInvite,
  ConsultationDraftResponse,
  Patient,
  QueueEntry,
  Availability,
  AttachmentMeta,
  AccountRosterEntry,
  Institution,
  InstitutionReadiness,
  InstitutionRef,
  InstitutionSignInState,
} from "@/types/api";
import * as fixtures from "./fixtures";
import { demoMedicationsXlsx, demoPdf, demoPrescriptionZip } from "./downloads";

export type ScenarioOptions = {
  role?: Role | null;
  path?: string;
  signedOut?: boolean;
  empty?: boolean;
  error?: boolean;
  loading?: boolean;
  appointmentStatus?: AppointmentStatus;
  needsReconsent?: boolean;
  doctorStatus?: NonNullable<Doctor["onboardingStatus"]>;
  inviteMode?: "new" | "expired";
  // First-run setup (§3.8). `initialized: false` is the same as unclaimed.
  initialized?: boolean;
  setupState?: "unclaimed" | "claimed" | "ready";
  // Kratos and Hydra still starting: the wizard waits before a claim.
  servicesStarting?: boolean;
  sessionConsent?: boolean;
  livekitUnavailable?: boolean;
  captureExpired?: boolean;
  // Account security's institution (#263): the account whose Kratos session the
  // browser holds belongs to this one (by slug), whose "SSO required" may be
  // set. None by default.
  // `providerIds` overrides the institution's own (one with two providers).
  kratosInstitution?: { slug: string; ssoRequired?: boolean; providerIds?: string[] };
  // Whether each person (by username) has linked their institution account
  // (#273); "linked" unless named. A reset leaves them "not_linked".
  signInStates?: Record<string, InstitutionSignInState>;
  // Asking for someone's (by username) fails with this status and error code
  // instead: a refusal (403, 404), or the server failing (5xx).
  signInErrors?: Record<string, { status: number; code: string }>;
};

// A setup code as the API returns it (#220): shown, unless the request asked
// for it to be emailed. Synthetic values; the link opens the recovery screen.
const setupCode = (email?: unknown, emailIt?: unknown) => {
  const expiresAt = new Date(Date.now() + 24 * 3600 * 1000).toISOString();
  return emailIt === true && typeof email === "string" && !email.endsWith("@haputele.local")
    ? { delivery: "emailed", code: null, link: null, emailedTo: email, expiresAt }
    : {
        delivery: "shown",
        code: "482913",
        link: "/recovery?flow=00000000-0000-4000-8000-000000000001",
        emailedTo: null,
        expiresAt,
      };
};

const errorResponse = (code: string, status = 422) =>
  HttpResponse.json(
    { detail: { error: code, requestId: "storybook-synthetic-reference" } },
    { status, headers: { "X-Request-ID": "storybook-synthetic-reference" } },
  );
// The server derives a username from the login email (D23); the mock keeps
// the local part, without the collision suffixes.
const derivedUsername = (email: string) =>
  email
    .split("@")[0]
    .toLowerCase()
    .replace(/[^a-z0-9._-]+/g, "");

const imageResponse = (image: string) =>
  new HttpResponse(image, { headers: { "Content-Type": "image/svg+xml" } });
const binaryResponse = (bytes: Uint8Array, type: string, filename: string) =>
  new HttpResponse(new Blob([bytes as Uint8Array<ArrayBuffer>], { type }), {
    headers: { "Content-Type": type, "Content-Disposition": `attachment; filename="${filename}"` },
  });

// UI simulation only: the production backend remains the authority for ACLs,
// database constraints, signatures, conflict handling and all clinical rules.
export function createHandlers(options: ScenarioOptions = {}) {
  let role: Role | null = options.signedOut
    ? null
    : options.role === undefined
      ? "healthworker"
      : options.role;
  let setupState = options.setupState ?? (options.initialized === false ? "unclaimed" : "ready");
  const state = structuredClone({
    patients: options.empty ? ([] as Patient[]) : [fixtures.patient],
    profile: fixtures.profile,
    appointments: options.empty
      ? []
      : [
          {
            ...fixtures.appointment,
            status: options.appointmentStatus ?? fixtures.appointment.status,
          },
        ],
    consultation: {
      ...fixtures.consultation,
      status:
        options.appointmentStatus === "completed" ? ("completed" as const) : ("draft" as const),
      signedAt: options.appointmentStatus === "completed" ? fixtures.timestamp : null,
    },
    preconsult:
      options.appointmentStatus === "scheduled" || options.appointmentStatus === "consent_pending"
        ? null
        : fixtures.preconsult,
    sessionConsent:
      options.sessionConsent === false || options.appointmentStatus === "scheduled"
        ? null
        : fixtures.consent,
    masterConsentStatus: options.needsReconsent ? ("needs_reconsent" as const) : ("ok" as const),
    queue: options.empty
      ? ([] as QueueEntry[])
      : [
          fixtures.queueEntry,
          {
            ...fixtures.queueEntry,
            id: 2,
            source: "walk_in" as const,
            priority: "urgent" as const,
            notes: "Synthetic urgent walk-in",
          },
        ],
    doctors: options.empty
      ? ([] as Doctor[])
      : [
          {
            ...fixtures.doctor,
            onboardingStatus: options.doctorStatus ?? "active",
            active: !options.doctorStatus || options.doctorStatus === "active",
          },
          {
            ...fixtures.doctor,
            id: 2,
            username: "demo.applicant",
            givenName: "Kamala",
            familyName: "Fernando",
            email: "applicant@example.test",
            active: false,
            onboardingStatus: "awaiting_approval" as const,
            approvedAt: null,
          },
          {
            ...fixtures.doctor,
            id: 3,
            username: "demo.invited",
            givenName: "Sunil",
            familyName: "Jayasinghe",
            email: "invited@example.test",
            active: false,
            onboardingStatus: "awaiting_setup" as const,
          },
          {
            ...fixtures.doctor,
            id: 4,
            username: "demo.rejected",
            givenName: "Ruwan",
            familyName: "De Silva",
            email: "rejected@example.test",
            active: false,
            onboardingStatus: "rejected" as const,
            rejectedReason: "Synthetic application requires updated credentials",
          },
        ],
    availability: options.empty ? ([] as Availability[]) : [fixtures.availability],
    attachments: options.empty ? ([] as AttachmentMeta[]) : [fixtures.attachment],
    accounts: options.empty ? ([] as AccountRosterEntry[]) : fixtures.accounts,
    institutions: options.empty ? ([] as Institution[]) : fixtures.institutions,
    config: fixtures.systemConfig,
    invites: options.empty
      ? ([] as DoctorInvite[])
      : [
          {
            inviteId: 1,
            email: "new.doctor@example.test",
            familyName: "Fernando",
            createdAt: fixtures.timestamp,
            expiresAt: new Date(Date.now() + 86400000).toISOString(),
            status: "invited" as const,
          },
        ],
  });
  // The institutions /login offers (GET /auth/sso/institutions), by name.
  const signInChoices = () =>
    state.institutions
      .flatMap((i) => {
        const provider = i.kratosProviders.find((p) => p.status === "configured");
        return provider ? [{ name: i.name, slug: i.slug, providerId: provider.id }] : [];
      })
      .sort((a, b) => a.name.localeCompare(b.name));
  // "Reset institution sign-in" (#262): the demo's linked accounts are to
  // their institution's first provider.
  const institutionSignInReset = (id: unknown) => ({
    removedProviders: (state.institutions.find((i) => i.id === id)?.kratosProviders ?? [])
      .slice(0, 1)
      .map((p) => p.id),
  });
  // Whether someone has linked their institution account (#273): null for no
  // institution, like the server.
  const signInStates = new Map(Object.entries(options.signInStates ?? {}));
  const signInState = (entry: AccountRosterEntry | undefined) =>
    entry?.institution ? (signInStates.get(entry.username) ?? "linked") : null;
  const signInAnswer = (entry: AccountRosterEntry | undefined) => {
    const failure = entry ? options.signInErrors?.[entry.username] : undefined;
    return failure
      ? errorResponse(failure.code, failure.status)
      : HttpResponse.json({ state: signInState(entry) });
  };
  const resetSignIn = (entry: AccountRosterEntry | undefined) => {
    if (entry) signInStates.set(entry.username, "not_linked");
    return institutionSignInReset(entry?.institution?.id);
  };
  // How many of an institution's people have linked (#273). Like the
  // server, those who can't sign in (disabled, a deactivated doctor, or not
  // set up yet) are counted apart.
  const readiness = (institution: Institution): InstitutionReadiness => {
    const members = state.accounts.filter((a) => a.institution?.id === institution.id);
    const states = members
      .filter((a) => !a.disabledAt && a.doctorActive !== false)
      .map((a) => signInState(a))
      .filter((s) => s !== "not_set_up");
    const count = (s: InstitutionSignInState) => states.filter((x) => x === s).length;
    return {
      people: states.length,
      checked: states.length,
      linked: count("linked"),
      notLinked: count("not_linked"),
      needsReset: count("needs_reset"),
      unknown: count("unknown"),
      notCounted: members.length - states.length,
      partial: count("unknown") > 0,
    };
  };
  // An account's institution as the roster shows it, or none.
  const institutionRef = (id: unknown): InstitutionRef | null => {
    const institution = state.institutions.find((i) => i.id === id);
    return institution ? { id: institution.id, name: institution.name } : null;
  };
  let capturePurpose = "appointment_attachment";
  let captureClosed = false;
  let uploadCount = 0;
  const attachmentBytes = new Map<number, Blob>();
  const appointmentDetail = (id: number) => {
    const appointment = state.appointments.find((item) => item.id === id);
    if (!appointment) return null;
    return {
      appointment,
      patient: state.patients.find((p) => p.id === appointment.patientId) ?? fixtures.patient,
      profile: state.profile,
      preconsult: state.preconsult?.appointmentId === id ? state.preconsult : null,
      consultation:
        state.consultation.appointmentId === id &&
        ["awaiting_notes", "completed", "in_progress"].includes(appointment.status)
          ? state.consultation
          : null,
      masterConsentStatus: state.masterConsentStatus,
      attachments: state.attachments.filter((attachment) => attachment.appointmentId === id),
    };
  };

  return [
    http.all("/api/*", async ({ request }) => {
      const url = new URL(request.url);
      const path = url.pathname.slice(4);
      const method = request.method;
      const json = HttpResponse.json;
      const body = async () => (await request.json()) as Record<string, unknown>;
      const isBootstrap =
        path.startsWith("/auth/") || path.startsWith("/setup/") || path === "/health";
      if (!isBootstrap && options.loading) await delay("infinite");
      if (!isBootstrap && options.error) return errorResponse("request_failed", 503);

      if (path === "/health" && method === "GET")
        return json({
          status: "ok",
          uptime: 3600,
          version: "storybook",
          build_date: fixtures.timestamp,
          hostname: "isolated-preview",
          commit: "synthetic",
        });
      if (path === "/setup/status" && method === "GET")
        return json({
          state: setupState,
          initialized: setupState !== "unclaimed",
          // Checked only until setup is complete (§3.8).
          kratosReady: setupState === "ready" ? null : !options.servicesStarting,
          oidcClientReady: setupState === "ready" ? null : !options.servicesStarting,
        });
      // The setup token is the only credential, in each body (§3.8).
      if (path === "/setup/verify-token" && method === "POST") {
        if (setupState === "ready") return errorResponse("setup_already_completed", 409);
        if ((await body()).token !== "storybook-setup-token")
          return errorResponse("setup_token_invalid", 401);
        return json({ state: setupState });
      }
      if (path === "/setup/claim" && method === "POST") {
        const input = await body();
        if (setupState !== "unclaimed") return errorResponse("setup_already_claimed", 409);
        if (input.token !== "storybook-setup-token")
          return errorResponse("setup_token_invalid", 401);
        setupState = "claimed";
        const email = (input.sysAdmin as { email: string }).email.trim().toLowerCase();
        const institute = input.instituteIdentity as {
          name: string;
          addressLines: string[];
          contactPhone: string;
          contactEmail: string;
        };
        Object.assign(state.config, {
          instituteName: institute.name,
          instituteAddressLines: institute.addressLines,
          instituteContactPhone: institute.contactPhone,
          instituteContactEmail: institute.contactEmail,
          appTimezone: input.appTimezone,
          exportTimezone: input.exportTimezone,
          masterConsentVersion: input.masterConsentVersion,
        });
        // The sys-admin's code is shown, never emailed (D25).
        return json(
          { username: derivedUsername(email), email, setup: setupCode() },
          { status: 201 },
        );
      }
      if (path === "/setup/reissue" && method === "POST") {
        const input = await body();
        if (setupState !== "claimed") return errorResponse("setup_not_claimed", 409);
        if (input.token !== "storybook-setup-token")
          return errorResponse("setup_token_invalid", 401);
        const email =
          typeof input.email === "string" ? input.email.trim().toLowerCase() : "ops@example.test";
        return json({ username: "ops", email, setup: setupCode() });
      }
      if (path === "/auth/me" && method === "GET")
        return role
          ? json({ username: `demo.${role.replace("-", "")}`, role })
          : errorResponse("unauthorized", 401);
      // Sign-in goes through Kratos and Hydra (#221), outside the preview; see
      // the login stories. Logout has no Hydra ID token to hand back here,
      // so the app ends the Kratos session through the API instead.
      if (path === "/auth/logout" && method === "POST") {
        role = null;
        return json({ redirectTo: null });
      }
      if (path === "/auth/kratos/sign-out" && method === "POST")
        return new HttpResponse(null, { status: 204 });
      // Account security's institution (#263): the Kratos session's account's,
      // with every provider it has; the page offers those the flow lists.
      if (path === "/auth/kratos/institution" && method === "GET") {
        const own = options.kratosInstitution;
        const institution = own && state.institutions.find((i) => i.slug === own.slug);
        return json({
          institution: institution
            ? {
                name: institution.name,
                slug: institution.slug,
                providerIds: own?.providerIds ?? institution.kratosProviders.map((p) => p.id),
                ssoRequired: own?.ssoRequired ?? institution.ssoRequired,
              }
            : null,
        });
      }
      // Signing in with an institution (#262): public, and only institutions
      // whose provider the server has ("configured"), each with the first one.
      if (path === "/auth/sso/institutions" && method === "GET") return json(signInChoices());
      if (path === "/auth/sso/discover" && method === "GET") {
        // Only the email's domain is sent, never the address.
        const domain = (url.searchParams.get("domain") ?? "").trim().toLowerCase();
        if (domain.includes("@") || !domain.includes(".")) return errorResponse("domain_invalid");
        const owner = state.institutions.find((i) => i.emailDomains.includes(domain));
        const choice = signInChoices().find((c) => c.slug === owner?.slug);
        return json(
          choice
            ? {
                institution: { name: choice.name, slug: choice.slug },
                providerId: choice.providerId,
              }
            : { institution: null, providerId: null },
        );
      }

      if (path === "/patients" && method === "GET") {
        const search = (url.searchParams.get("search") ?? "").toLowerCase();
        const patients = state.patients.filter((p) =>
          `${p.given} ${p.family} ${p.contact ?? ""} ${p.screeningRef ?? ""}`
            .toLowerCase()
            .includes(search),
        );
        return json({
          patients: url.searchParams.get("page") === "2" ? [] : patients,
          page: Number(url.searchParams.get("page") ?? 1),
        });
      }
      if (path === "/patients" && method === "POST") {
        const input = await body();
        const patient = { ...fixtures.patient, ...input, id: state.patients.length + 2 } as Patient;
        state.patients.push(patient);
        return json({
          patient,
          masterConsent: {
            ...fixtures.consent,
            scope: "master",
            patientId: patient.id,
            appointmentId: null,
          },
        });
      }
      const patientMatch = path.match(
        /^\/patients\/(\d+)(?:\/(profile|history|consultations|consents)(?:\/(revoke))?)?$/,
      );
      if (patientMatch) {
        const id = Number(patientMatch[1]);
        const patient = state.patients.find((p) => p.id === id);
        if (!patient) return errorResponse("patient_not_found", 404);
        const section = patientMatch[2];
        if (!section && method === "GET") return json({ patient, profile: state.profile });
        if (!section && method === "PATCH") {
          Object.assign(patient, await body());
          return json(patient);
        }
        if (!section && method === "DELETE") {
          state.patients = state.patients.filter((p) => p.id !== id);
          return new HttpResponse(null, { status: 204 });
        }
        if (section === "profile" && method === "PUT") {
          Object.assign(state.profile, await body());
          return json(state.profile);
        }
        if (section === "history" && method === "GET")
          return json(options.empty ? { appointments: [], consultations: [] } : fixtures.history);
        if (section === "consultations" && method === "GET") return json([state.consultation]);
        if (section === "consents" && method === "POST") {
          state.masterConsentStatus = patientMatch[3] ? "needs_reconsent" : "ok";
          return json({
            patient,
            consent: {
              ...fixtures.consent,
              scope: "master",
              appointmentId: null,
              ...(await body()),
            },
          });
        }
      }

      if (path === "/doctors/summary" && method === "GET")
        return json({
          awaitingApproval: state.doctors.filter((d) => d.onboardingStatus === "awaiting_approval")
            .length,
          awaitingSetup: state.doctors.filter((d) => d.onboardingStatus === "awaiting_setup")
            .length,
          active: state.doctors.filter((d) => d.active).length,
          rejected: state.doctors.filter((d) => d.onboardingStatus === "rejected").length,
          invited: state.invites.length,
          total: state.doctors.length,
        });
      if (path === "/doctors/invites" && method === "GET") return json(state.invites);
      if (path === "/doctors/invites" && method === "POST") {
        const input = await body();
        const invite: DoctorInvite = {
          inviteId: state.invites.length + 1,
          email: String(input.email),
          familyName: typeof input.familyName === "string" ? input.familyName : null,
          createdAt: fixtures.timestamp,
          expiresAt: new Date(Date.now() + 86400000).toISOString(),
          status: "invited",
        };
        state.invites.push(invite);
        return json({ inviteId: invite.inviteId, email: invite.email });
      }
      const openInvite = path.match(/^\/doctors\/invites\/(\d+)(\/resend)?$/);
      if (openInvite && method === "DELETE") {
        state.invites = state.invites.filter((i) => i.inviteId !== Number(openInvite[1]));
        return new HttpResponse(null, { status: 204 });
      }
      if (openInvite && method === "POST")
        return json(state.invites.find((i) => i.inviteId === Number(openInvite[1])));
      if (path === "/doctors" && method === "GET")
        return json(
          state.doctors.filter(
            (d) =>
              (!url.searchParams.has("active") ||
                d.active === (url.searchParams.get("active") === "true")) &&
              (!url.searchParams.has("status") ||
                d.onboardingStatus === url.searchParams.get("status")),
          ),
        );
      if (path === "/doctors" && method === "POST") {
        const input = await body();
        const { emailSetupCode, ...fields } = input;
        const created = {
          ...fixtures.doctor,
          ...fields,
          username: derivedUsername(String(input.email)),
          id: state.doctors.length + 1,
          onboardingStatus: "awaiting_setup",
        } as Doctor;
        state.doctors.push(created);
        return json({ ...created, setup: setupCode(created.email, emailSetupCode) });
      }
      if ((path === "/doctors/me/signature" || path === "/doctors/me/stamp") && method === "GET")
        return imageResponse(fixtures.demoSignature);
      const doctorMatch = path.match(
        /^\/doctors\/(\d+|me)(?:\/(approve|reject|invites|reset-password|reset-institution-sign-in|institution-sign-in|reinvite-reapply|purge))?$/,
      );
      if (doctorMatch) {
        const id = doctorMatch[1] === "me" ? 1 : Number(doctorMatch[1]);
        const doctor =
          state.doctors.find((d) => d.id === id) ??
          (doctorMatch[1] === "me" ? fixtures.doctor : null);
        if (!doctor) return errorResponse("doctor_not_found", 404);
        const action = doctorMatch[2];
        // The doctor's institution is their account's (#261).
        const doctorAccount = state.accounts.find((a) => a.username === doctor.username);
        if (!action && method === "GET")
          return json({
            ...doctor,
            rubberStampImage: `data:image/svg+xml;base64,${btoa(fixtures.demoSignature)}`,
            institution: doctorAccount?.institution ?? null,
          });
        if (!action && method === "PATCH") {
          const { institutionId, ...input } = await body();
          Object.assign(doctor, input);
          if (input.defaultSignatureImage) doctor.hasDefaultSignature = true;
          if (input.clearDefaultSignature) doctor.hasDefaultSignature = false;
          if (institutionId !== undefined && doctorAccount)
            doctorAccount.institution = institutionRef(institutionId);
          return json(doctor);
        }
        if (action === "approve" && method === "POST") {
          Object.assign(doctor, {
            active: true,
            onboardingStatus: "active",
            approvedAt: new Date().toISOString(),
          });
          return json(doctor);
        }
        if (action === "reject" && method === "POST") {
          Object.assign(doctor, {
            active: false,
            onboardingStatus: "rejected",
            rejectedReason: (await body()).reason,
          });
          // A rejected doctor's record belongs to no institution.
          if (doctorAccount) doctorAccount.institution = null;
          return json(doctor);
        }
        if (["invites", "reset-password"].includes(action ?? "") && method === "POST")
          return json(setupCode(doctor.email, (await body()).emailSetupCode));
        if (action === "reset-institution-sign-in" && method === "POST")
          return json(resetSignIn(doctorAccount));
        if (action === "institution-sign-in" && method === "GET")
          return signInAnswer(doctorAccount);
        if (action === "reinvite-reapply" && method === "POST")
          return new HttpResponse(null, { status: 204 });
        if (method === "DELETE") {
          state.doctors = state.doctors.filter((d) => d.id !== id);
          return new HttpResponse(null, { status: 204 });
        }
      }
      if (path.startsWith("/doctor-onboarding/")) {
        if (options.inviteMode === "expired") return errorResponse("invite_not_found", 404);
        if (method === "GET")
          return json({
            mode: "new",
            email: fixtures.doctor.email,
            familyName: fixtures.doctor.familyName,
          });
        if (method === "POST") return json({ setup: setupCode() });
      }

      const doctorAvailability = path.match(/^\/doctors\/(\d+)\/availability(\/bulk)?$/);
      if (
        (path === "/availability" && method === "GET") ||
        (doctorAvailability && method === "GET")
      )
        return json(
          state.availability.filter(
            (a) => !doctorAvailability || a.doctorId === Number(doctorAvailability[1]),
          ),
        );
      if (doctorAvailability && method === "DELETE") {
        state.availability = [];
        return new HttpResponse(null, { status: 204 });
      }
      if (doctorAvailability && method === "POST") {
        const input = await body();
        const windows = doctorAvailability[2]
          ? (input.windows as Record<string, unknown>[])
          : [input];
        const created = windows.map(
          (w, i) =>
            ({
              ...fixtures.availability,
              ...w,
              id: state.availability.length + i + 1,
              doctorId: Number(doctorAvailability[1]),
            }) as Availability,
        );
        state.availability.push(...created);
        return json(doctorAvailability[2] ? created : created[0]);
      }
      const availabilityMatch = path.match(/^\/availability\/(\d+)$/);
      if (availabilityMatch && method === "PATCH") {
        const entry = state.availability.find((a) => a.id === Number(availabilityMatch[1]));
        if (!entry) return errorResponse("availability_not_found", 404);
        Object.assign(entry, await body());
        return json(entry);
      }
      if (availabilityMatch && method === "DELETE") {
        state.availability = state.availability.filter(
          (a) => a.id !== Number(availabilityMatch[1]),
        );
        return new HttpResponse(null, { status: 204 });
      }

      if (path === "/appointments" && method === "GET")
        return json(
          state.appointments
            .filter(
              (a) =>
                !url.searchParams.has("doctorId") ||
                a.doctorId === Number(url.searchParams.get("doctorId")),
            )
            .map((a) => ({
              ...a,
              patientName: `${state.patients.find((p) => p.id === a.patientId)?.given ?? "Nimal"} Perera`,
              doctorName: "Anjali Silva",
            })),
        );
      if (path === "/appointments" && method === "POST") {
        const created = {
          ...fixtures.appointment,
          ...(await body()),
          id: state.appointments.length + 2,
          status: "scheduled" as const,
        };
        state.appointments.push(created);
        return json(created);
      }
      const appointmentMatch = path.match(
        /^\/appointments\/(\d+)(?:\/(consent|preconsult|start-meeting|end-meeting|meeting-token|cancel|summary\.pdf|consultation\/draft))?$/,
      );
      if (appointmentMatch) {
        const id = Number(appointmentMatch[1]);
        const appointment = state.appointments.find((a) => a.id === id);
        if (!appointment) return errorResponse("appointment_not_found", 404);
        const action = appointmentMatch[2];
        if (!action && method === "GET") return json(appointmentDetail(id));
        if (!action && method === "PATCH") {
          Object.assign(appointment, await body());
          return json(appointment);
        }
        if (action === "consent" && method === "GET")
          return json(state.sessionConsent?.appointmentId === id ? state.sessionConsent : null);
        if (action === "consent" && method === "POST") {
          const input = await body();
          state.sessionConsent = { ...fixtures.consent, ...input, appointmentId: id };
          appointment.status = input.agreed ? "consent_pending" : "cancelled";
          return json({ consent: state.sessionConsent, appointment });
        }
        if (action === "preconsult" && method === "GET") return json(state.preconsult);
        if (action === "preconsult" && method === "PUT") {
          state.preconsult = { ...fixtures.preconsult, ...(await body()), appointmentId: id };
          appointment.status = "data_collection";
          return json({ preconsult: state.preconsult, appointment });
        }
        // Never issue a fabricated LiveKit token or connect to a real clinical room.
        if (action === "meeting-token" || action === "start-meeting")
          return errorResponse("livekit_not_configured");
        if (action === "end-meeting" && method === "POST") {
          appointment.status = "awaiting_notes";
          return json(appointment);
        }
        if (action === "cancel" && method === "POST") {
          const input = await body();
          appointment.status = "cancelled";
          appointment.cancellationReason = String(input.reason ?? "");
          if (input.requeue) {
            const queueEntry = {
              ...fixtures.queueEntry,
              id: state.queue.length + 1,
              patientId: appointment.patientId,
            };
            state.queue.push(queueEntry);
            return json({ appointment, queueEntry });
          }
          return json({ appointment });
        }
        if (action === "summary.pdf" && method === "GET")
          return binaryResponse(demoPdf(), "application/pdf", "synthetic-prescription.pdf");
        if (action === "consultation/draft" && method === "POST")
          return json({
            consultationId: state.consultation.id,
            draft: state.consultation,
          } satisfies ConsultationDraftResponse);
      }
      const attachmentsMatch = path.match(/^\/appointments\/(\d+)\/attachments(?:\/(\d+))?$/);
      if (attachmentsMatch) {
        const id = Number(attachmentsMatch[2]);
        if (!attachmentsMatch[2] && method === "GET") return json(state.attachments);
        if (!attachmentsMatch[2] && method === "POST") {
          const data = await request.formData();
          const file = data.get("file");
          if (!(file instanceof File)) return errorResponse("validation_failed");
          const attachment = {
            ...fixtures.attachment,
            id: state.attachments.length + 1,
            filename: file.name,
            mimeType: file.type,
            byteSize: file.size,
            caption: String(data.get("caption") ?? ""),
          };
          state.attachments.push(attachment);
          attachmentBytes.set(attachment.id, file);
          return json(attachment);
        }
        if (method === "GET")
          return attachmentBytes.has(id)
            ? new HttpResponse(attachmentBytes.get(id), {
                headers: { "Content-Type": attachmentBytes.get(id)?.type ?? "image/png" },
              })
            : imageResponse(fixtures.demoImage);
        if (method === "PATCH") {
          const attachment = state.attachments.find((a) => a.id === id);
          if (!attachment) return errorResponse("attachment_not_found", 404);
          Object.assign(attachment, await body());
          return json(attachment);
        }
        if (method === "DELETE") {
          state.attachments = state.attachments.filter((a) => a.id !== id);
          return new HttpResponse(null, { status: 204 });
        }
      }
      const consultationMatch = path.match(/^\/consultations\/(\d+)(\/submit)?$/);
      if (consultationMatch) {
        if (method === "GET") return json(state.consultation);
        if (method === "PATCH") {
          Object.assign(state.consultation, await body());
          return json(state.consultation);
        }
        if (method === "POST" && consultationMatch[2]) {
          const input = await body();
          state.consultation.status = "completed";
          state.consultation.signedAt = new Date().toISOString();
          const appointment = state.appointments.find(
            (a) => a.id === state.consultation.appointmentId,
          );
          if (appointment) appointment.status = "completed";
          const followUp = input.followUp as
            | { kind?: string; scheduledAt?: string; weeks?: number }
            | undefined;
          if (followUp?.kind === "appointment") {
            const followUpAppointment = {
              ...fixtures.appointment,
              id: state.appointments.length + 2,
              status: "scheduled" as const,
              scheduledAt: followUp.scheduledAt ?? fixtures.scheduledAt,
            };
            state.appointments.push(followUpAppointment);
            state.consultation.followUpAppointmentId = followUpAppointment.id;
            state.consultation.followUpDate = followUpAppointment.scheduledAt.slice(0, 10);
            state.consultation.followUpWeeks = null;
            return json({ consultation: state.consultation, appointment, followUpAppointment });
          }
          if (followUp?.kind === "weeks") {
            const weeks = followUp.weeks ?? 4;
            const target = new Date(state.consultation.signedAt);
            target.setUTCDate(target.getUTCDate() + weeks * 7 - ((target.getUTCDay() + 6) % 7));
            const targetDate = target.toISOString().slice(0, 10);
            state.consultation.followUpWeeks = weeks;
            state.consultation.followUpDate = targetDate;
            state.consultation.followUpAppointmentId = null;
            const followUpQueueEntry = {
              ...fixtures.queueEntry,
              id: state.queue.length + 1,
              source: "follow_up" as const,
              patientId: appointment?.patientId ?? fixtures.patient.id,
              preferredDoctorId: appointment?.doctorId ?? fixtures.doctor.id,
              targetDate,
              notes: null,
              sourceMeta: { sourceConsultationId: state.consultation.id, followUpWeeks: weeks },
            };
            state.queue.push(followUpQueueEntry);
            return json({ consultation: state.consultation, appointment, followUpQueueEntry });
          }
          return json({ consultation: state.consultation, appointment });
        }
      }

      if (path === "/queue" && method === "GET")
        return json(
          state.queue.filter((q) =>
            ["status", "source", "priority", "patientId", "preferredDoctorId"].every(
              (key) =>
                !url.searchParams.has(key) ||
                String(q[key as keyof QueueEntry]) === url.searchParams.get(key),
            ),
          ),
        );
      if (path === "/queue" && method === "POST") {
        const entry = {
          ...fixtures.queueEntry,
          ...(await body()),
          id: state.queue.length + 1,
        } as QueueEntry;
        state.queue.push(entry);
        return json(entry);
      }
      const queueMatch = path.match(/^\/queue\/(\d+)(?:\/(book|cancel))?$/);
      if (queueMatch) {
        const entry = state.queue.find((q) => q.id === Number(queueMatch[1]));
        if (!entry) return errorResponse("queue_entry_not_found", 404);
        if (method === "GET") return json(entry);
        if (method === "PATCH") {
          Object.assign(entry, await body());
          return json(entry);
        }
        if (method === "POST" && queueMatch[2] === "book") {
          const appointment = {
            ...fixtures.appointment,
            ...(await body()),
            id: state.appointments.length + 2,
            patientId: entry.patientId,
            status: "scheduled" as const,
          };
          state.appointments.push(appointment);
          Object.assign(entry, { status: "booked", appointmentId: appointment.id });
          return json({ appointment, queueEntry: entry });
        }
        if (method === "POST" && queueMatch[2] === "cancel") {
          Object.assign(entry, { status: "cancelled", cancellationReason: (await body()).reason });
          return json(entry);
        }
      }

      if (path === "/sysadmin/system-config" && method === "GET") return json(state.config);
      if (path === "/sysadmin/system-config" && method === "PATCH") {
        Object.assign(state.config, await body());
        return json(state.config);
      }
      if (path === "/sysadmin/me" && method === "GET")
        return json({
          username: "demo.sysadmin",
          email: "demo.sysadmin@example.test",
          role: "sys-admin",
          fullName: "Demo Operator",
          contact: "0700000000",
        });
      if (path === "/sysadmin/me" && method === "PATCH")
        return json({
          username: "demo.sysadmin",
          email: "demo.sysadmin@example.test",
          role: "sys-admin",
          ...(await body()),
        });
      if (path === "/accounts" && method === "GET")
        return json(
          state.accounts
            .filter((a) => role !== "admin" || a.role === "healthworker" || a.role === "doctor")
            .map((a) => ({
              ...a,
              manageable:
                role === "sys-admin"
                  ? ["admin", "healthworker"].includes(a.role)
                  : a.role === "healthworker",
            })),
        );
      if (path === "/accounts" && method === "POST") {
        const { emailSetupCode, institutionId, ...input } = await body();
        const setup = setupCode(input.email, emailSetupCode);
        const entry = {
          ...state.accounts[0],
          ...input,
          username: derivedUsername(String(input.email)),
          disabledAt: null,
          setupCodeExpiresAt: setup.expiresAt,
          manageable: true,
          doctorId: null,
          doctorActive: null,
          // Named, or the one whose domains include the email's (#261).
          institution:
            institutionId !== undefined
              ? institutionRef(institutionId)
              : institutionRef(
                  state.institutions.find((i) =>
                    i.emailDomains.includes(String(input.email).split("@")[1]?.toLowerCase()),
                  )?.id,
                ),
        } as AccountRosterEntry;
        state.accounts.push(entry);
        return json({ ...entry, setup });
      }
      const accountMatch = path.match(
        /^\/accounts\/([^/]+)(?:\/(disable|enable|reset-password|reset-institution-sign-in|institution-sign-in))?$/,
      );
      if (accountMatch) {
        const entry = state.accounts.find(
          (a) => a.username === decodeURIComponent(accountMatch[1]),
        );
        if (!entry) return errorResponse("account_not_found", 404);
        if (method === "PATCH") {
          const { institutionId, ...changes } = await body();
          Object.assign(entry, changes);
          if (institutionId !== undefined) entry.institution = institutionRef(institutionId);
          return json(entry);
        }
        if (method === "DELETE") {
          state.accounts = state.accounts.filter((a) => a !== entry);
          return new HttpResponse(null, { status: 204 });
        }
        if (method === "POST" && accountMatch[2] === "reset-password")
          return json(setupCode(entry.email, (await body()).emailSetupCode));
        if (method === "POST" && accountMatch[2] === "reset-institution-sign-in")
          return json(resetSignIn(entry));
        if (method === "GET" && accountMatch[2] === "institution-sign-in")
          return signInAnswer(entry);
        if (method === "POST") {
          entry.disabledAt = accountMatch[2] === "disable" ? new Date().toISOString() : null;
          return json(entry);
        }
      }
      // Institutions (#261). Synthetic statuses: a provider added here is
      // "not on the server yet".
      const counted = () =>
        state.institutions.map((i) => ({
          ...i,
          accountCount: state.accounts.filter((a) => a.institution?.id === i.id).length,
        }));
      const providersOf = (ids: unknown, before: Institution | undefined) =>
        (Array.isArray(ids) ? ids.map(String) : []).map(
          (id) =>
            before?.kratosProviders.find((p) => p.id === id) ?? {
              id,
              status: "not_configured" as const,
            },
        );
      if (path === "/institutions" && method === "GET") return json(counted());
      if (path === "/institutions" && method === "POST") {
        const input = await body();
        const name = String(input.name ?? "").trim();
        if (!name) return errorResponse("institution_name_required");
        const institution: Institution = {
          id: crypto.randomUUID(),
          name,
          slug: name.toLowerCase().replace(/[^a-z0-9]+/g, "-"),
          emailDomains: (input.emailDomains as string[] | undefined) ?? [],
          kratosProviders: providersOf(input.kratosProviderIds, undefined),
          ssoRequired: input.ssoRequired === true,
          accountCount: 0,
          createdAt: new Date().toISOString(),
          updatedAt: new Date().toISOString(),
        };
        state.institutions.push(institution);
        return json(institution, { status: 201 });
      }
      const readinessMatch = path.match(/^\/institutions\/([^/]+)\/readiness$/);
      if (readinessMatch && method === "GET") {
        const institution = state.institutions.find((i) => i.id === readinessMatch[1]);
        if (!institution) return errorResponse("institution_not_found", 404);
        return json(readiness(institution));
      }
      const institutionMatch = path.match(/^\/institutions\/([^/]+)$/);
      if (institutionMatch) {
        const institution = state.institutions.find((i) => i.id === institutionMatch[1]);
        if (!institution) return errorResponse("institution_not_found", 404);
        if (method === "PATCH") {
          const input = await body();
          if (input.name !== undefined) institution.name = String(input.name);
          if (input.emailDomains !== undefined)
            institution.emailDomains = (input.emailDomains as string[] | null) ?? [];
          if (input.kratosProviderIds !== undefined)
            institution.kratosProviders = providersOf(input.kratosProviderIds, institution);
          if (typeof input.ssoRequired === "boolean") institution.ssoRequired = input.ssoRequired;
          institution.updatedAt = new Date().toISOString();
          for (const account of state.accounts)
            if (account.institution?.id === institution.id)
              account.institution = { id: institution.id, name: institution.name };
          return json(counted().find((i) => i.id === institution.id));
        }
        if (method === "DELETE") {
          const accounts = state.accounts.filter((a) => a.institution?.id === institution.id);
          if (accounts.length > 0)
            return HttpResponse.json(
              {
                detail: {
                  error: "institution_in_use",
                  accounts: accounts.length,
                  requestId: "storybook-synthetic-reference",
                },
              },
              { status: 409 },
            );
          state.institutions = state.institutions.filter((i) => i !== institution);
          return new HttpResponse(null, { status: 204 });
        }
      }
      if (path === "/exports/medications.xlsx" && method === "GET")
        return binaryResponse(
          demoMedicationsXlsx(),
          "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
          "synthetic-medications.xlsx",
        );
      if (path === "/exports/prescriptions.zip" && method === "GET")
        return binaryResponse(
          demoPrescriptionZip(),
          "application/zip",
          "synthetic-prescriptions.zip",
        );
      if (path === "/capture/sessions" && method === "POST") {
        capturePurpose = String((await body()).purpose);
        captureClosed = false;
        return json({
          id: 1,
          token: "storybook-capture",
          purpose: capturePurpose,
          expiresAt: new Date(Date.now() + 600000).toISOString(),
        });
      }
      const captureSessionMatch = path.match(/^\/capture\/sessions\/(\d+)(\/relay)?$/);
      if (captureSessionMatch && method === "DELETE") {
        captureClosed = true;
        return new HttpResponse(null, { status: 204 });
      }
      if (captureSessionMatch && method === "GET") {
        if (captureSessionMatch[2]) return errorResponse("capture_relay_not_ready", 404);
        return json({
          id: 1,
          purpose: capturePurpose,
          expiresAt: new Date(Date.now() + 600000).toISOString(),
          closed: captureClosed,
          uploadCount,
          relayReady: false,
        });
      }
      if (path.startsWith("/capture/") && !captureSessionMatch) {
        if (options.captureExpired) return errorResponse("capture_session_expired", 410);
        if (method === "GET")
          return json({
            purpose: capturePurpose,
            expiresAt: new Date(Date.now() + 600000).toISOString(),
          });
        if (method === "POST") {
          uploadCount += 1;
          return json({ ok: true, uploadCount, attachment: fixtures.attachment });
        }
      }
      console.error(`[Storybook] Unimplemented API scenario: ${method} ${path}`);
      return errorResponse("storybook_unimplemented_endpoint", 501);
    }),
  ];
}

export function scenario(options: ScenarioOptions = {}) {
  const path = options.path ?? "/healthworker/appointments";
  const segments = path
    .split("/")
    .filter(Boolean)
    .map((segment) =>
      /^\d+$/.test(segment)
        ? ["id", segment]
        : segment === "storybook-capture" || segment === "storybook-invite"
          ? ["token", segment]
          : segment,
    );
  return {
    nextjs: { appDirectory: true, navigation: { pathname: path, segments } },
    haputele: options,
    msw: { handlers: [] as RequestHandler[] },
    docs: {
      description: {
        story:
          "Real HapuTele UI with synthetic, isolated API responses. Backend security and external services are not exercised by this story.",
      },
    },
  };
}
