// Maps backend error codes (apiSequenceFlows.md "Error Codes") to UX-grade
// English. Per §12, the API responds in English codes and the client translates.
// Tamil/Sinhala come in Phase 5.
// There are no password codes: the app never takes a password (D28), and
// Kratos's own messages are the kratos_* entries below.

const MESSAGES: Record<string, string> = {
  master_consent_required:
    "This patient has no active master consent — capture a fresh consent before continuing.",
  master_consent_not_agreed: "Master consent must be agreed before continuing.",
  session_consent_required: "Patient session consent is required first.",
  doctor_slot_taken:
    "That doctor already has another appointment at this time. Pick a different slot.",
  appointment_in_past: "That time has already passed. Pick a later slot.",
  invalid_state: "This action isn't valid for the current appointment status.",
  livekit_not_configured:
    "Video calling isn't configured on this server — contact your administrator. The appointment is unaffected; retry once it's fixed.",
  consultation_locked: "This consultation has been signed and locked — no further edits.",
  preconsult_locked: "Preconsult is locked — the meeting has already started.",
  consultation_not_ready:
    "The consultation isn't complete yet — the prescription PDF isn't available.",
  missing_prescription_fields: "Some §1.7 mandatory prescription fields are missing.",
  national_id_taken: "A patient with that National ID already exists.",
  signature_required: "A signature is required before continuing.",
  patient_dob_required:
    "This patient has no date of birth on record. Add it to the patient details before signing — §1.7 requires the patient's age on the prescription.",
  invalid_signature_format: "The signature image couldn't be decoded. Try signing again.",
  signature_too_large: "The signature image is too large. Try a smaller drawing.",
  attachment_too_large: "That file is too large — keep attachments under 10 MB.",
  attachment_empty: "That file appeared to be empty.",
  attachment_unsupported_type: "Only JPEG, PNG, and WebP images can be attached.",
  attachment_not_found: "That attachment couldn't be found.",
  // Phone-camera capture (QR)
  capture_session_not_found: "This capture link is no longer active — generate a fresh QR code.",
  capture_relay_empty: "No photo has been received from the phone yet.",
  appointment_required: "An appointment is required to start a phone capture.",
  patient_not_found: "Patient not found.",
  doctor_not_found: "Doctor not found.",
  appointment_not_found: "Appointment not found.",
  consultation_not_found: "Consultation not found.",
  not_your_appointment: "This appointment isn't assigned to you.",
  not_your_consultation: "This consultation isn't yours.",
  medication_generic_name_required:
    "Every medication needs a generic name before signing. Your partial prescription can still be saved as a draft.",
  doctor_profile_missing: "Your doctor profile is incomplete — contact an admin.",
  rubber_stamp_required: "Upload a rubber-stamp image for the doctor.",
  invalid_rubber_stamp_image: "The rubber-stamp image couldn't be decoded.",
  rubber_stamp_too_large: "That stamp image is too large — keep it under 1 MB.",
  no_active_master_consent: "No active master consent on this patient.",
  // Availability
  invalid_time_range: "End time must be after start time.",
  range_too_wide: "That date range is too wide — please pick at most 92 days.",
  not_your_availability: "That availability window doesn't belong to you.",
  availability_not_found: "Availability window not found.",
  // Queue
  duplicate_pending: "This patient already has a pending entry from this source.",
  queue_not_pending: "This queue entry is no longer pending and can't be modified.",
  follow_up_source_reserved: "Follow-up entries are created automatically by the system.",
  queue_entry_not_found: "Queue entry not found.",
  // First-run setup (§3.8, routers/setup.py).
  setup_required: "The system hasn't been set up yet. Continue to setup.",
  setup_already_completed: "Setup has already been completed. Sign in instead.",
  setup_already_claimed:
    "Someone has already started setup. Sign in as the sys-admin, or get a new setup code with the setup token.",
  setup_not_claimed: "Setup hasn't been started yet. Start it with the setup token.",
  setup_token_invalid:
    "That setup token isn't valid. Check the api container logs for the current banner.",
  setup_email_taken: "Another account already uses that email address.",
  setup_busy: "Kratos already has an identity with that email. Try again in a moment.",
  setup_email_required: "Enter the sys-admin's sign-in email.",
  setup_sysadmin_missing:
    "The sys-admin account is missing. Run the emergency setup-code command on the server.",
  setup_timezone_invalid: "That timezone isn't recognised. Pick one from the list.",
  csrf_failed: "Your session got out of sync. Reload the page and try again.",
  setup_token_missing: "No setup token is active. Restart the api container to mint a new one.",
  // Credential policy (backend/app/services/credentials.py). The forms
  // catch these before submitting; these strings are the fallback for
  // a direct API call or a client that skipped validation.
  email_required: "Email is required.",
  email_invalid: "That doesn't look like an email address.",
  email_too_long: "That email address is too long.",
  email_taken: "Another account already uses that email address.",
  setup_address_required: "Provide at least one institute address line.",
  setup_institute_name_required: "Institute name is required.",
  setup_institute_phone_required: "Institute contact phone is required.",
  // Doctor invite / onboarding flow.
  invite_not_found:
    "This invite link isn't valid. It may have expired or already been used. Ask your administrator to resend a new one.",
  email_not_configured:
    "Email isn't set up on the server, so an invite can't be sent. Configure the email service, or create the doctor yourself and hand them their setup code.",
  email_already_used:
    "Another account, an active doctor or a pending invite already uses that email address.",
  account_pending_approval:
    "Your account hasn't been approved by an administrator yet. Please wait — you'll get an email once it's reviewed.",
  account_rejected:
    "Your onboarding submission was rejected. Contact your administrator for details.",
  doctor_rejected:
    "This doctor's submission was rejected. Use “Invite to reapply” to let them submit again.",
  // Signing in through Hydra (#221): the API's callback refuses with
  // /login?error=<code>, as do account_pending_approval, account_rejected,
  // account_disabled, account_not_found and identity_unavailable.
  sign_in_expired: "That sign-in took too long or was already used. Sign in again.",
  sign_in_failed:
    "Sign-in didn't finish. Sign in again; if it keeps happening, contact your administrator.",
  session_revoked: "You've been signed out. Sign in again to continue.",
  // The identity service (Kratos, #220) didn't answer. Nothing was changed.
  identity_unavailable:
    "The sign-in service isn't responding, so nothing was changed. Try again in a moment.",
  // Signing in with an institution (#262). The callback refuses with
  // sso_required (and the institution's slug, when the page can name it).
  sso_required:
    "Your institution asks you to sign in with your institution account, not your HapuTele password. Sign in again and choose your institution. If it keeps happening, ask your administrator.",
  // Kratos's 4000001 after an institution sign-in nobody has linked yet.
  sso_not_linked:
    "Your institution account isn't linked yet. Sign in with your email and password, then link it under Account security, or ask your administrator.",
  sso_institutions_unavailable: "Couldn't load the institutions. Try again in a moment.",
  // The callback: an institution link the app hasn't accepted (#262).
  sso_link_unrecognised:
    "Your institution sign-in has changed. Ask your administrator to reset it.",
  // The callback: the institution requires its own sign-in, and the account
  // hasn't linked its institution account yet (#263). The page names the
  // institution when it can.
  sso_link_needed:
    "Your institution asks you to sign in with your institution account, and yours isn't linked yet. To link it, enter your password once more, then sign in with your institution account.",
  // Account security couldn't find out the account's institution (#263).
  sso_institution_unavailable:
    "Couldn't load your institution sign-in. Reload the page to try again.",
  doctor_already_approved:
    "This doctor is already approved. Use deactivate instead if you want to disable them.",
  doctor_not_rejected: "This action only applies to rejected doctors.",
  invalid_status: "Unknown doctor status filter.",
  // Sys-admin system config.
  system_config_not_found:
    "System configuration is missing — the system may not have been initialized.",
  invalid_timezone:
    "That timezone isn't recognized. Use an IANA timezone name like Asia/Colombo or UTC.",
  // Sys-admin account management.
  account_disabled:
    "This account has been disabled. Contact your system administrator to re-enable it.",
  account_not_found: "That account no longer exists.",
  cannot_manage_role:
    "Only admin and healthworker accounts can be managed here. Doctors are managed from the admin console.",
  account_in_use:
    "This account has records attached to it and can't be deleted. Disable it instead to block sign-in while keeping its history.",
  // Institutions (#261, backend/app/services/institutions.py). The ones that
  // name a domain, a provider or another institution are filled in by
  // institutionErrorText in components/sysadmin/institutions.tsx.
  institution_not_found: "That institution no longer exists. Reload the page and try again.",
  institution_name_required: "Enter the institution's name.",
  institution_name_too_long: "That name is too long. Use at most 200 characters.",
  institution_name_taken: "Another institution already has that name.",
  institution_slug_invalid:
    "The short name can only use lowercase letters and numbers, with hyphens between them.",
  institution_slug_taken: "Another institution already uses that short name.",
  institution_domain_invalid: "One of the email domains isn't valid. Use a domain like clinic.lk.",
  institution_domain_taken: "One of these email domains already belongs to another institution.",
  institution_provider_invalid:
    "One of the sign-in provider IDs isn't valid. Use lowercase letters and numbers, with hyphens between them, as in the server's settings.",
  institution_provider_taken:
    "One of these sign-in providers already belongs to another institution.",
  institution_sso_needs_provider:
    "Add a sign-in provider before requiring sign-in with the institution.",
  institution_in_use:
    "Accounts still belong to this institution, so it can't be deleted. Move them to another institution, or to none, first.",
  institution_not_for_sysadmin:
    "The sys-admin account can't belong to an institution. It always signs in with its password.",
  network_error: "Couldn't reach the server. Check your connection and try again.",
  request_failed: "Something went wrong. Try again.",
  // Caddy's rate limits on sign-in, recovery and password changes (plan §3.7).
  // Not "you": a clinic shares one address, and recovery also has a limit
  // across everyone, so the attempts may not be this person's.
  too_many_attempts:
    "Too many attempts right now. Wait a minute, then try again. If it keeps happening, tell your administrator.",
  // Generic server-side errors — shown when the backend doesn't return a
  // recognisable domain code (e.g. unhandled exception or schema mismatch).
  internal_error: "Something went wrong on the server. Try again in a moment.",
  validation_failed:
    "Some entries are out of range or incomplete. Check the highlighted fields and try again.",
  forbidden: "You don't have permission to do that.",
  // ---------------------------------------------------------------------------
  // Ory Kratos (sign-in, recovery, setup codes, password settings).
  // Keys are `kratos_<id>`: a numeric UI text id (a message or a field label,
  // docs/ory-auth-migration.md §3.6) or a string error id. Looked up through
  // kratosText / kratosErrorText in lib/ory.ts, which fall back to Kratos's own
  // English for ids missing here and fill `{name}` from the message's context.
  // Ids marked [live] were seen on the dev stack (Kratos v26.2.0).
  // ---------------------------------------------------------------------------
  // Info and success messages.
  kratos_1050001: "Your new password is saved.", // [live] settings saved
  kratos_1060001:
    "Code accepted. Choose your new password now: for your security, this step times out after a few minutes.", // [live] recovered, privileged window open
  kratos_1060003:
    "If that address belongs to a HapuTele account, we've emailed it a 6-digit code. Nothing arrived? Check the spelling, or ask your administrator for a setup code.", // [live] recovery code sent
  // Field and button labels.
  kratos_1010001: "Sign in", // [live] refresh login's button
  kratos_1010022: "Sign in", // [live] login: "Sign in with password"
  kratos_1070001: "Password", // [live]
  kratos_1070002: "Email", // [live] login identifier (the schema's title)
  kratos_1070003: "Save", // [live]
  kratos_1070007: "Email", // [live]
  kratos_1070008: "Send a new code", // [live] resend
  kratos_1070009: "Continue", // [live]
  kratos_1070010: "6-digit code", // [live] recovery and setup codes
  // Validation errors.
  kratos_4000002: "Fill in this field.", // [live] required property missing
  kratos_4000006: "Incorrect email or password. Try again.", // wrong credentials (login, #221)
  kratos_4000031: "That password is too similar to your email address. Choose something different.", // [live]
  kratos_4000032: "That password is too short. Use at least {min_length} characters.", // [live]
  kratos_4000033: "That password is too long. Use at most {max_length} characters.",
  kratos_4000034:
    "That password has appeared in a known data breach, so it isn't safe to use. Choose a different one.", // [live]
  kratos_4000040: "That doesn't look like an email address.", // [live]
  kratos_4050001: "That form expired, so here's a fresh one. Enter your new password again.", // settings flow expired
  kratos_4060005:
    "That code has expired. Enter your email address to get a new one, or ask your administrator for a new setup code.", // [live] recovery flow expired
  kratos_4060006: "That code is wrong or has already been used. Check it and try again.", // [live]
  // Error ids (flow errors, the /error page, failed calls).
  kratos_security_csrf_violation:
    "This page got out of step with your browser. Start again; if it keeps happening, clear this site's cookies.",
  kratos_self_service_flow_return_to_forbidden:
    "That link tried to send you to an address HapuTele doesn't allow.",
  kratos_self_service_flow_expired: "That page expired. Start again.",
  kratos_self_service_flow_disabled:
    "That isn't available here. Accounts are created by your administrator.",
  kratos_session_already_available: "You're already signed in on this computer.",
  kratos_session_inactive: "You're signed out.",
  kratos_session_refresh_required:
    "For your security, password changes need a recent sign-in, and this one is too old.",
};

export function explainError(code: string, fallback?: string): string {
  return MESSAGES[code] ?? fallback ?? "Something went wrong. Try again.";
}

/**
 * True when the code has curated copy above. Used by error banners to decide
 * whether showing a support reference (requestId) adds anything — a message
 * like "That time has already passed" explains itself; "Something went wrong"
 * does not, and the reference lets ops find the exact server log entry.
 */
export function isKnownErrorCode(code: string): boolean {
  return code in MESSAGES;
}
