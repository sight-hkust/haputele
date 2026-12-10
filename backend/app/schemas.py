import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Annotated, Any, Literal, Optional, Union

from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator, model_validator

from .services.credentials import NewEmail


class ApiErrorDetail(BaseModel):
    """Stable minimum error payload; domain-specific fields remain allowed."""

    model_config = ConfigDict(extra="allow")

    error: str
    requestId: str


class ApiErrorResponse(BaseModel):
    detail: ApiErrorDetail


class HealthDependencyOut(BaseModel):
    status: Literal["ok", "error", "not_configured"]
    error: str | None = None
    latency_ms: float | None = None


class HealthOut(BaseModel):
    status: Literal["ok", "degraded"]
    uptime: float
    version: str
    build_date: str
    hostname: str
    commit: str
    dependencies: dict[str, HealthDependencyOut] | None = None


# ── Auth ──────────────────────────────────────────────────────────────

# POST /auth/logout response (plan §2.4). `redirectTo` is Hydra's logout
# URL, which also ends the Kratos session; the browser navigates there.
# Null when this browser holds no ID token to name the session with: the
# frontend then ends the Kratos session itself (lib/auth.tsx).
class LogoutOut(BaseModel):
    redirectTo: Optional[str]


# GET /auth/me response. Returned only when the session cookie still
# decodes — the frontend uses this on mount to rehydrate state it can no
# longer keep in localStorage.
class MeOut(BaseModel):
    username: str
    role: Literal["admin", "doctor", "healthworker", "sys-admin"]


# ── Setup codes ───────────────────────────────────────────────────────


class SetupCodeIn(BaseModel):
    """How to hand over a setup code (plan §3.3, D25)."""
    # Email it to the account's address instead of showing it. Ignored, and
    # the code shown, for admin accounts, placeholder addresses, or when
    # email isn't configured, or if sending fails: `delivery` says which.
    emailSetupCode: bool = False


class ReissueSetupCodeIn(SetupCodeIn):
    """A doctor's new setup code is emailed unless the request says not
    to, with or without a body."""
    emailSetupCode: bool = True


class SetupCodeOut(BaseModel):
    """A setup code: a Kratos recovery code the user redeems to choose a
    password (D28). Shown once; the app keeps no copy."""
    # "shown": `code` and `link` are here, to hand over in person.
    # "emailed": they went to `emailedTo` and are not in this response.
    delivery: Literal["shown", "emailed"]
    code: str | None = None
    # The frontend page that takes the code, relative to its origin:
    # `/recovery?flow=<id>`. The code only works in that flow.
    link: str | None = None
    emailedTo: str | None = None
    expiresAt: datetime


class InstitutionRef(BaseModel):
    """The institution an account belongs to (#261), as the account forms
    and roster show it."""
    id: uuid.UUID
    name: str


class InstitutionSignInResetOut(BaseModel):
    """What "Reset institution sign-in" removed (#262): the providers whose
    links the identity held. Empty if it held none."""
    removedProviders: list[str]


class InstitutionSignInOut(BaseModel):
    """Whether a person has linked their institution account (#273), for
    whoever manages their account, by the rule the sign-in check uses
    (plan §9.3), from the links their sign-in holds now in Kratos:
    - `linked`: exactly one, to one of the institution's providers, the
      one accepted, or nothing accepted yet (their first institution
      sign-in accepts it). They can sign in with their institution.
    - `not_linked`: none. They link it themselves in Account security.
    - `needs_reset`: anything else: another provider's, two or more, or
      one that isn't the accepted one. Where the institution requires
      its sign-in, they can't sign in until "Reset institution sign-in".
    - `unknown`: Kratos didn't answer.
    - `not_set_up`: they haven't set up their account yet (no sign-in to
      link from); they can link once they have.
    null when they belong to no institution."""
    state: Literal["linked", "not_linked", "needs_reset", "unknown", "not_set_up"] | None


# ── Doctors ───────────────────────────────────────────────────────────

class DoctorBase(BaseModel):
    givenName: str
    familyName: str
    contact: str
    # The login email. The username is derived from it (D23).
    email: NewEmail
    slmcRegistrationNumber: str
    qualifications: str
    practitionerAddress: str
    instituteName: str
    # Institute phone is optional (§1.7 prescriptions are valid without it).
    instituteContact: Optional[str] = None
    rubberStampImage: str  # base64


class DoctorCreate(DoctorBase):
    # The doctor chooses their password with a setup code: shown to the
    # admin, or emailed when this is set and the address can receive mail
    # (SetupCodeIn).
    emailSetupCode: bool = False
    # Optional saved e-signature, base64 data URL (same shape as the rubber
    # stamp). When present the doctor can finalise consultations without
    # drawing a signature each time.
    defaultSignatureImage: Optional[str] = None


class DoctorOnboardingPeek(BaseModel):
    """Public view returned when a doctor visits an invite link.

    `mode` distinguishes the two invite shapes:
      - "new"      → the doctor is onboarding fresh. Frontend renders the
                     full profile form; email + familyName are shown read-only
                     as part of the welcome.
      - "rotation" → an existing doctor is just setting a new password.
                     Frontend renders the slim password-only form.
    """
    # Only new-doctor invites have this page. An existing doctor sets a
    # password with a setup code on /recovery instead.
    mode: Literal["new"] = "new"
    email: str
    # The family-name hint the admin supplied at invite time, if any.
    familyName: str | None = None


class DoctorOnboardingSubmit(BaseModel):
    """New-doctor payload — the full profile. No password: the response
    carries a setup code, and the doctor chooses one in Kratos (D28).

    Note: there is deliberately NO email field. The invite already binds
    an email address; the server uses that value when creating the
    Account + Doctor row (and derives the username from it, D23) and
    ignores anything the client might send.
    This makes the "doctor submitted a different email" case
    unrepresentable rather than something we'd need to validate against.

    Server validates §1.7 mandatory fields are present. RubberStampImage
    is a base64 data URL (the same shape the admin form already uses).
    """
    givenName: str
    familyName: str
    contact: str
    slmcRegistrationNumber: str
    qualifications: str
    practitionerAddress: str
    instituteName: str
    # Institute phone is optional (§1.7 prescriptions are valid without it).
    instituteContact: Optional[str] = None
    rubberStampImage: str  # base64
    # Optional saved e-signature, base64 data URL. Lets the doctor skip
    # drawing a signature on every consultation.
    defaultSignatureImage: Optional[str] = None


class DoctorInviteCreate(BaseModel):
    """Admin's invite-by-email request. Only the email is required.

    `familyName` is an optional hint solely for the invite email's
    greeting — the doctor's real family name is captured during
    onboarding. Not echoed in any later API response.
    """
    email: EmailStr
    familyName: str | None = None


class DoctorInviteOut(BaseModel):
    """An open email-only invite (the doctor hasn't onboarded yet),
    surfaced in the admin queue's 'Invited' tab so it's visible — and
    resendable / revocable — before any Doctor row exists.

    `status` is computed in the router from expiry, not stored:
      "invited"        → live, the onboarding link still works.
      "invite_expired" → unconsumed but past expires_at; resend to refresh.
    """
    model_config = ConfigDict(from_attributes=True, populate_by_name=True)

    inviteId: int = Field(validation_alias="id")
    email: str
    familyName: Optional[str] = Field(default=None, validation_alias="family_name")
    createdAt: datetime = Field(validation_alias="created_at")
    expiresAt: datetime = Field(validation_alias="expires_at")
    status: Literal["invited", "invite_expired"] = "invited"


class DoctorRejectIn(BaseModel):
    """Admin's reject payload. `reason` is shown to the doctor on a
    pending/rejected screen and stored on the Doctor row for audit."""
    reason: str | None = None


class DoctorUpdate(BaseModel):
    givenName: Optional[str] = None
    familyName: Optional[str] = None
    contact: Optional[str] = None
    # Changing a live doctor's email changes their login too (D22).
    email: Optional[NewEmail] = None
    slmcRegistrationNumber: Optional[str] = None
    qualifications: Optional[str] = None
    practitionerAddress: Optional[str] = None
    instituteName: Optional[str] = None
    instituteContact: Optional[str] = None
    rubberStampImage: Optional[str] = None
    defaultSignatureImage: Optional[str] = None
    clearDefaultSignature: bool = False
    active: Optional[bool] = None
    # The doctor's institution (#261); null for none. A rejected doctor
    # can't be given one (409 `doctor_rejected`). A change unlinks their
    # institution sign-in, as for an operating account (#262).
    institutionId: Optional[uuid.UUID] = None


class DoctorSelfUpdate(BaseModel):
    """Partial self-service profile update (PATCH /doctors/me).

    Only the practice-profile fields a doctor may change themselves —
    identity/credential fields (name, email, SLMC number) stay admin-only.
    A field is applied only when explicitly present in the payload
    (tracked via model_fields_set), so omission leaves it unchanged.

    Image fields carry a base64 data URL to set/replace. To remove the
    saved e-signature send clearDefaultSignature=true (a bare null on
    defaultSignatureImage is treated as "unchanged", not "clear").
    """
    contact: Optional[str] = None
    qualifications: Optional[str] = None
    practitionerAddress: Optional[str] = None
    instituteName: Optional[str] = None
    instituteContact: Optional[str] = None
    rubberStampImage: Optional[str] = None
    defaultSignatureImage: Optional[str] = None
    clearDefaultSignature: bool = False


class DoctorOut(BaseModel):
    model_config = ConfigDict(from_attributes=True, populate_by_name=True)

    id: int = Field(validation_alias="doctor_id")
    username: str
    givenName: str = Field(validation_alias="given_name")
    familyName: str = Field(validation_alias="family_name")
    contact: str
    email: str
    slmcRegistrationNumber: str = Field(validation_alias="slmc_registration_number")
    qualifications: str
    practitionerAddress: str = Field(validation_alias="practitioner_address")
    instituteName: str = Field(validation_alias="institute_name")
    instituteContact: Optional[str] = Field(default=None, validation_alias="institute_contact")
    # True when the doctor has saved a default e-signature. Derived from
    # default_signature_key; the key itself is never exposed in JSON.
    hasDefaultSignature: bool = Field(default=False, validation_alias="default_signature_key")
    active: bool

    @field_validator("hasDefaultSignature", mode="before")
    @classmethod
    def _signature_key_to_bool(cls, v: Any) -> bool:
        return bool(v)
    # Three-state lifecycle:
    #   "awaiting_setup"    → live unconsumed invite, doctor hasn't filled
    #                         out the form yet (or has filled it out and
    #                         submitted but their row hasn't been created
    #                         yet — only possible in the legacy mode).
    #   "awaiting_approval" → doctor has submitted their profile; admin
    #                         hasn't approved yet. Account exists but
    #                         can't log in.
    #   "rejected"          → admin reviewed + rejected. active is also
    #                         false; rejected_at + rejected_reason are
    #                         populated on the Doctor row.
    #   "active"            → approved + onboarded. Normal state.
    onboardingStatus: Literal["awaiting_setup", "awaiting_approval", "rejected", "active"] = "active"
    # Lifecycle audit, surfaced so the admin queue can show "submitted N
    # ago", who acted, and link reapplications back to the rejected
    # attempt they supersede. submittedAt is non-null (created_at is NOT
    # NULL on the row); the rest are null until the relevant transition.
    submittedAt: datetime = Field(validation_alias="created_at")
    approvedAt: Optional[datetime] = Field(default=None, validation_alias="approved_at")
    rejectedAt: Optional[datetime] = Field(default=None, validation_alias="rejected_at")
    rejectedReason: Optional[str] = Field(default=None, validation_alias="rejected_reason")
    approvedBy: Optional[str] = Field(default=None, validation_alias="approved_by")
    rejectedBy: Optional[str] = Field(default=None, validation_alias="rejected_by")
    previousDoctorId: Optional[int] = Field(default=None, validation_alias="previous_doctor_id")


class DoctorCreatedOut(DoctorOut):
    """`POST /doctors`: the new doctor, and the setup code for their
    password. `setup` is None when the doctor was created but Kratos
    couldn't issue the code; reset the password to issue one."""
    setup: SetupCodeOut | None = None


class DoctorOnboardingDone(BaseModel):
    """The submitting browser continues to /recovery with this code to
    choose a password. None if it couldn't be issued: an administrator can
    send a setup link once the profile is approved."""
    setup: SetupCodeOut | None = None


class DoctorSummaryOut(BaseModel):
    """Per-status counts for the admin approval queue's tab badges.

    `awaitingApproval` is the actionable bucket — doctors who submitted
    and are blocked on the admin. Computed in one pass over the doctor
    table plus the batched live-invite lookup the list endpoint already
    uses.
    """
    awaitingApproval: int = 0
    awaitingSetup: int = 0
    # Open email-only invites whose doctor hasn't onboarded yet (live +
    # expired). Drives the "Invited" tab badge.
    invited: int = 0
    active: int = 0
    rejected: int = 0
    total: int = 0


class DoctorDetailOut(DoctorOut):
    """Singular `GET /doctors/{id}` response — adds the rubber stamp as a
    base64 data URL so the admin edit page can re-display the existing image.
    The list endpoint deliberately uses `DoctorOut` to keep payloads lean.
    """
    rubberStampImage: Optional[str] = None
    # The institution the doctor's account belongs to (#261), if any.
    institution: Optional[InstitutionRef] = None


# ── Master consent (in-line on POST /patients) ────────────────────────

def _require_aware(v: Optional[datetime]) -> Optional[datetime]:
    """Reject naive client-supplied timestamps so storage stays UTC-normalised.

    The DB column is TIMESTAMPTZ; a naive datetime would be interpreted as the
    server's local time, which is not what any honest client means. Clients
    should send ISO 8601 with an explicit offset (or `Z`), or omit the field
    and let the server stamp it with `datetime.now(timezone.utc)`.
    """
    if v is not None and v.tzinfo is None:
        raise ValueError("capturedAt must include a timezone offset (e.g. ...Z)")
    return v


class MasterConsentIn(BaseModel):
    agreed: bool
    version: Optional[str] = None  # default applied server-side
    capturedAt: Optional[datetime] = None
    signatureImage: Optional[str] = None  # base64 PNG; required server-side when agreed=true

    _aware_capturedAt = field_validator("capturedAt")(_require_aware)


class ConsentOut(BaseModel):
    model_config = ConfigDict(from_attributes=True, populate_by_name=True)

    id: int = Field(validation_alias="consent_id")
    patientId: int = Field(validation_alias="patient_id")
    scope: Literal["master", "session"]
    version: Optional[str]
    agreed: bool
    appointmentId: Optional[int] = Field(default=None, validation_alias="appointment_id")
    capturedAt: datetime = Field(validation_alias="captured_at")
    revokedAt: Optional[datetime] = Field(default=None, validation_alias="revoked_at")
    reason: Optional[str]
    # signatureMethod is exposed so the doctor view can render "signed" vs
    # legacy "click-only" consents differently. The bytes themselves stay
    # server-side — surface a hasSignature boolean instead.
    hasSignature: bool = Field(default=False)
    signatureMethod: Optional[str] = Field(default=None, validation_alias="signature_method")

    @model_validator(mode="before")
    @classmethod
    def _hassig(cls, value: Any) -> Any:
        if isinstance(value, dict) or value is None:
            return value
        # ORM row → derive hasSignature from signature key presence (the bytes
        # live in S3; the key column is non-null iff a signature was captured).
        as_dict = {
            "consent_id": value.consent_id,
            "patient_id": value.patient_id,
            "scope": value.scope,
            "version": value.version,
            "agreed": value.agreed,
            "appointment_id": value.appointment_id,
            "captured_at": value.captured_at,
            "revoked_at": value.revoked_at,
            "reason": value.reason,
            "signature_method": value.signature_method,
            "hasSignature": value.signature_key is not None,
        }
        return as_dict


class ReConsentIn(BaseModel):
    scope: Literal["master"] = "master"
    agreed: bool
    version: Optional[str] = None
    capturedAt: Optional[datetime] = None
    signatureImage: Optional[str] = None

    _aware_capturedAt = field_validator("capturedAt")(_require_aware)


class RevokeConsentIn(BaseModel):
    reason: Optional[str] = None


# ── Patients ──────────────────────────────────────────────────────────

class PatientCreate(BaseModel):
    masterConsent: MasterConsentIn
    given: str
    family: str
    gender: str
    # Required: §1.7 makes the patient's age mandatory on every prescription
    # and age is derived from dob. Patients predating this rule may still have
    # a NULL dob (the column stays nullable); signing is blocked for them until
    # someone backfills it via PatientUpdate.
    dob: date
    language: Optional[Literal["en", "ta", "si"]] = None
    screeningRef: Optional[str] = None
    nationalId: Optional[str] = None
    contact: Optional[str] = None
    address: Optional[str] = None

    @field_validator("nationalId")
    @classmethod
    def _check_nid(cls, v: Optional[str]) -> Optional[str]:
        if v is not None and len(v) not in (10, 12):
            raise ValueError("nationalId must be 10 or 12 chars")
        return v


class PatientUpdate(BaseModel):
    given: Optional[str] = None
    family: Optional[str] = None
    # Stays optional unlike PatientCreate: this is a partial update, where
    # omitting a field means "leave it alone", not "clear it". This is also the
    # path that backfills dob on a pre-§1.7 patient record.
    dob: Optional[date] = None
    gender: Optional[str] = None
    language: Optional[Literal["en", "ta", "si"]] = None
    screeningRef: Optional[str] = None
    nationalId: Optional[str] = None
    contact: Optional[str] = None
    address: Optional[str] = None

    @field_validator("nationalId")
    @classmethod
    def _check_nid(cls, v: Optional[str]) -> Optional[str]:
        if v is not None and len(v) not in (10, 12):
            raise ValueError("nationalId must be 10 or 12 chars")
        return v


class PatientOut(BaseModel):
    model_config = ConfigDict(from_attributes=True, populate_by_name=True)

    id: int = Field(validation_alias="patient_id")
    given: str = Field(validation_alias="given_name")
    family: str = Field(validation_alias="family_name")
    gender: str
    dob: Optional[date] = None
    language: Optional[str] = Field(default=None, validation_alias="plang")
    screeningRef: Optional[str] = Field(default=None, validation_alias="screening_ref")
    nationalId: Optional[str] = Field(default=None, validation_alias="n_id")
    contact: Optional[str] = None
    address: Optional[str] = None
    masterConsentId: Optional[int] = Field(default=None, validation_alias="master_consent_id")
    createdAt: datetime = Field(validation_alias="created_at")


# ── Profile JSONB entries ─────────────────────────────────────────────

# 9 patient-history disease codes (userStories §Patient profile)
DiseaseCode = Literal[
    "diabetes", "hypertension", "ihd", "asthma_copd", "kidney",
    "thyroid", "cancer", "mental_health", "other",
]


class DiseaseEntry(BaseModel):
    code: DiseaseCode
    text: Optional[str] = None

    @model_validator(mode="after")
    def _other_needs_text(self) -> "DiseaseEntry":
        if self.code == "other" and not (self.text and self.text.strip()):
            raise ValueError("text required when code='other'")
        return self


class SurgeryEntry(BaseModel):
    description: str


AllergyType = Literal["food", "medication", "other"]


class AllergyEntry(BaseModel):
    type: AllergyType
    name: str
    medication: Optional[str] = None
    treatedWhere: Optional[str] = None


class ExistingMedicationEntry(BaseModel):
    drug: str
    dosage: Optional[str] = None
    frequency: Optional[str] = None
    notes: Optional[str] = None


# ── Lifestyle (typed enums per dataModel CHECK constraints) ──────────

SmokingStatus = Literal["never", "current", "prior"]
AlcoholStatus = Literal["none", "occasional", "regular"]
# Betel quid / areca nut chewing. Shaped like smoking rather than alcohol:
# "prior" stays clinically meaningful for oral-cancer risk long after someone
# stops, which a frequency scale (none/occasional/regular) cannot express.
BetelArecaStatus = Literal["never", "current", "prior"]


class Lifestyle(BaseModel):
    smoking: Optional[SmokingStatus] = None
    alcohol: Optional[AlcoholStatus] = None
    betelAreca: Optional[BetelArecaStatus] = None
    occupation: Optional[str] = None
    physicalActivity: Optional[str] = None


# ── Profile ──────────────────────────────────────────────────────────

class ProfileIn(BaseModel):
    diseaseHistory: list[DiseaseEntry] = Field(default_factory=list)
    surgicalHistory: list[SurgeryEntry] = Field(default_factory=list)
    allergies: list[AllergyEntry] = Field(default_factory=list)
    medications: list[ExistingMedicationEntry] = Field(default_factory=list)
    lifestyle: Lifestyle = Field(default_factory=Lifestyle)


class ProfileOut(BaseModel):
    patientId: int
    diseaseHistory: list[DiseaseEntry] = Field(default_factory=list)
    surgicalHistory: list[SurgeryEntry] = Field(default_factory=list)
    allergies: list[AllergyEntry] = Field(default_factory=list)
    medications: list[ExistingMedicationEntry] = Field(default_factory=list)
    lifestyle: Lifestyle = Field(default_factory=Lifestyle)
    updatedAt: datetime

    @model_validator(mode="before")
    @classmethod
    def _from_orm(cls, value: Any) -> Any:
        if isinstance(value, dict) or value is None:
            return value
        return {
            "patientId": value.patient_id,
            "diseaseHistory": value.diseases or [],
            "surgicalHistory": value.surgeries or [],
            "allergies": value.allergies or [],
            "medications": value.existing_medications or [],
            "lifestyle": {
                "smoking": value.smoking,
                "alcohol": value.alcohol,
                "betelAreca": value.betel_areca,
                "occupation": value.occupation,
                "physicalActivity": value.physical_activity,
            },
            "updatedAt": value.updated_at,
        }


# ── Appointments ──────────────────────────────────────────────────────

class AppointmentCreate(BaseModel):
    patientId: int
    doctorId: int
    scheduledAt: datetime

    _aware = field_validator("scheduledAt")(_require_aware)


class AppointmentUpdate(BaseModel):
    doctorId: Optional[int] = None
    scheduledAt: Optional[datetime] = None

    _aware = field_validator("scheduledAt")(_require_aware)


class RequeueOnCancel(BaseModel):
    """Optional requeue block on appointment cancel.

    Mirrors `QueueEntryCreate` minus `patientId` (taken from the cancelled
    appointment) and `force` (an explicit HW action at cancel time bypasses
    the soft duplicate check).
    """
    source: Literal["screening", "walk_in"] = "walk_in"
    priority: Literal["urgent", "routine"] = "routine"
    preferredDoctorId: Optional[int] = None
    targetDate: Optional[date] = None
    notes: Optional[str] = None
    sourceMeta: dict = Field(default_factory=dict)


class AppointmentCancelIn(BaseModel):
    reason: Optional[str] = None
    requeue: Optional[RequeueOnCancel] = None


class AppointmentOut(BaseModel):
    model_config = ConfigDict(from_attributes=True, populate_by_name=True)

    id: int = Field(validation_alias="appointment_id")
    patientId: int = Field(validation_alias="patient_id")
    doctorId: int = Field(validation_alias="doctor_id")
    scheduledAt: datetime = Field(validation_alias="scheduled_at")
    status: Literal[
        "scheduled",
        "consent_pending",
        "data_collection",
        "in_progress",
        "awaiting_notes",
        "completed",
        "cancelled",
    ]
    cancellationReason: Optional[str] = Field(default=None, validation_alias="cancellation_reason")
    createdAt: datetime = Field(validation_alias="created_at")


class CalendarAppointmentOut(AppointmentOut):
    """Calendar list item — adds denormalised display fields per §6."""
    patientName: str
    doctorName: str


# ── Doctor availability ───────────────────────────────────────────────

class AvailabilityCreate(BaseModel):
    startAt: datetime
    endAt: datetime
    note: Optional[str] = None

    _aware_startAt = field_validator("startAt")(_require_aware)
    _aware_endAt = field_validator("endAt")(_require_aware)


class AvailabilityUpdate(BaseModel):
    startAt: Optional[datetime] = None
    endAt: Optional[datetime] = None
    note: Optional[str] = None

    _aware_startAt = field_validator("startAt")(_require_aware)
    _aware_endAt = field_validator("endAt")(_require_aware)


class AvailabilityBulkCreate(BaseModel):
    windows: list[AvailabilityCreate] = Field(min_length=1, max_length=200)


class AvailabilityOut(BaseModel):
    model_config = ConfigDict(from_attributes=True, populate_by_name=True)

    id: int = Field(validation_alias="availability_id")
    doctorId: int = Field(validation_alias="doctor_id")
    startAt: datetime = Field(validation_alias="start_at")
    endAt: datetime = Field(validation_alias="end_at")
    note: Optional[str] = None
    createdBy: str = Field(validation_alias="created_by")
    createdAt: datetime = Field(validation_alias="created_at")


# ── Session consent ───────────────────────────────────────────────────

class SessionConsentIn(BaseModel):
    scope: Literal["session"] = "session"
    agreed: bool
    capturedAt: Optional[datetime] = None
    signatureImage: Optional[str] = None

    _aware_capturedAt = field_validator("capturedAt")(_require_aware)


# ── Preconsult ────────────────────────────────────────────────────────

class PreconsultIn(BaseModel):
    # Plausibility bounds — reject obvious typos (BP 1200, temp 400 °C) so a
    # doctor never opens the call to nonsense vitals. Ranges are deliberately
    # generous: they catch fat-finger errors, not genuine clinical outliers.
    # Every bound mirrors VITALS_BOUNDS in frontend/src/lib/vitals.ts — keep
    # the two in sync. A failed bound surfaces as a 422 whose `loc` ends in the
    # field name, which the client maps back onto the offending input.
    height: Optional[int] = Field(default=None, ge=30, le=250)          # cm
    weight: Optional[int] = Field(default=None, ge=1, le=400)           # kg
    sysBp: Optional[int] = Field(default=None, ge=50, le=300)           # mmHg
    diaBp: Optional[int] = Field(default=None, ge=30, le=200)           # mmHg
    pulse: Optional[int] = Field(default=None, ge=20, le=300)           # bpm
    temperature: Optional[Decimal] = Field(
        default=None, ge=30, le=45, decimal_places=1
    )  # °C
    primaryComplaint: Optional[str] = Field(default=None, max_length=2000)

    @model_validator(mode="after")
    def _diastolic_below_systolic(self) -> "PreconsultIn":
        # Only meaningful when both halves of the reading are present. The
        # message text carries the field name so the client can attach the
        # error to the diastolic input rather than the whole form.
        if self.sysBp is not None and self.diaBp is not None and self.diaBp >= self.sysBp:
            raise ValueError("diaBp_must_be_below_sysBp")
        return self


class PreconsultOut(BaseModel):
    # Pydantic v2 serializes Decimal as a JSON string by default. The frontend's
    # TS type declares `temperature: number | null`, so we emit float on the wire
    # to keep the contract honest. Internal handling stays Decimal — the float
    # cast happens only at response-serialisation time.
    model_config = ConfigDict(from_attributes=True, populate_by_name=True)

    appointmentId: int = Field(validation_alias="appointment_id")
    height: Optional[int]
    weight: Optional[int]
    sysBp: Optional[int] = Field(default=None, validation_alias="systolic")
    diaBp: Optional[int] = Field(default=None, validation_alias="diastolic")
    pulse: Optional[int]
    temperature: Optional[float] = None
    primaryComplaint: Optional[str] = Field(default=None, validation_alias="primary_complaint")
    submittedAt: datetime = Field(validation_alias="submitted_at")

    @field_validator("temperature", mode="before")
    @classmethod
    def _decimal_to_float(cls, v: Any) -> Any:
        return float(v) if v is not None else None


# ── Consultation JSONB entries ────────────────────────────────────────

# 23 dropdown diagnosis codes (apiSequenceFlows §"JSONB schemas")
DiagnosisCode = Literal[
    "allergy", "alzheimers", "arthritis", "asthma", "autoimmune", "cancer",
    "ckd", "chronic_liver", "chronic_pain", "common_cold", "copd", "covid19",
    "diabetes", "heart_disease", "hiv_aids", "hypertension", "influenza",
    "mental_health", "obesity", "osteoporosis", "stroke", "thyroid", "others",
]


class DiagnosisEntry(BaseModel):
    code: DiagnosisCode
    text: Optional[str] = None

    @model_validator(mode="after")
    def _others_needs_text(self) -> "DiagnosisEntry":
        if self.code == "others" and not (self.text and self.text.strip()):
            raise ValueError("text required when code='others'")
        return self


class MedicationEntry(BaseModel):
    genericName: str
    tradeName: Optional[str] = None
    dose: Optional[str] = None
    frequency: Optional[str] = None
    duration: Optional[str] = None
    instructions: Optional[str] = None


class LabEntry(BaseModel):
    testName: Optional[str] = None
    instructions: Optional[str] = None


class ReferralEntry(BaseModel):
    specialistOrDepartment: Optional[str] = None
    instructions: Optional[str] = None


# ── Consultations ─────────────────────────────────────────────────────

class NotesPatch(BaseModel):
    complaint: Optional[str] = None
    onset: Optional[str] = None
    symptoms: Optional[str] = None
    observations: Optional[str] = None


class ConsultationPatch(BaseModel):
    notes: Optional[NotesPatch] = None
    diagnoses: Optional[list[DiagnosisEntry]] = None
    medications: Optional[list[MedicationEntry]] = None
    labs: Optional[list[LabEntry]] = None
    referrals: Optional[list[ReferralEntry]] = None


class FollowUpAppointment(BaseModel):
    kind: Literal["appointment"]
    scheduledAt: datetime  # doctor is implicitly self — server uses parent appointment's doctor

    _aware = field_validator("scheduledAt")(_require_aware)


class FollowUpWeeks(BaseModel):
    kind: Literal["weeks"]
    weeks: int = Field(ge=1, le=52)


FollowUp = Annotated[
    Union[FollowUpAppointment, FollowUpWeeks],
    Field(discriminator="kind"),
]


class ConsultationSubmitIn(BaseModel):
    # Optional: when omitted, the doctor's saved default e-signature is
    # applied (a copy of its bytes). Required only if the doctor has none.
    signature: Optional[str] = None  # base64 / data url
    followUp: Optional[FollowUp] = None


class ConsultationOut(BaseModel):
    id: int
    appointmentId: int
    status: Literal["draft", "completed"]
    notes: NotesPatch
    diagnoses: list[DiagnosisEntry] = Field(default_factory=list)
    medications: list[MedicationEntry] = Field(default_factory=list)
    labs: list[LabEntry] = Field(default_factory=list)
    referrals: list[ReferralEntry] = Field(default_factory=list)
    followUpDate: Optional[date] = None
    followUpWeeks: Optional[int] = None
    followUpAppointmentId: Optional[int] = None
    signedAt: Optional[datetime] = None

    @classmethod
    def from_row(cls, c: Any) -> "ConsultationOut":
        return cls(
            id=c.consultation_id,
            appointmentId=c.appointment_id,
            status=c.status,
            notes=NotesPatch(
                complaint=c.notes_complaint,
                onset=c.notes_onset,
                symptoms=c.notes_symptoms,
                observations=c.notes_observations,
            ),
            diagnoses=c.diagnoses or [],
            medications=c.medications or [],  # Pydantic reads via aliases
            labs=c.labs or [],
            referrals=c.referrals or [],
            followUpDate=c.follow_up_date,
            followUpWeeks=c.follow_up_weeks,
            followUpAppointmentId=c.follow_up_appointment_id,
            signedAt=c.signed_at,
        )


# ── History ───────────────────────────────────────────────────────────

class HistoryConsultationItem(BaseModel):
    consultationId: int
    appointmentId: int
    date: datetime
    diagnoses: list[DiagnosisEntry] = Field(default_factory=list)
    prescription: list[MedicationEntry] = Field(default_factory=list)
    notes: NotesPatch


class PatientHistoryOut(BaseModel):
    appointments: list[AppointmentOut]
    consultations: list[HistoryConsultationItem]


# ── Attachments (HW-uploaded photos for an appointment) ─────────────

class AttachmentMetaOut(BaseModel):
    """Metadata for an appointment attachment. The raw bytes are fetched via
    the singular `GET /appointments/{id}/attachments/{aid}` endpoint so the
    JSON payload stays small."""

    model_config = ConfigDict(from_attributes=True, populate_by_name=True)

    id: int = Field(validation_alias="attachment_id")
    appointmentId: int = Field(validation_alias="appointment_id")
    filename: str
    mimeType: str = Field(validation_alias="mime_type")
    byteSize: int = Field(validation_alias="byte_size")
    caption: Optional[str] = None
    uploadedBy: str = Field(validation_alias="uploaded_by")
    uploadedAt: datetime = Field(validation_alias="uploaded_at")


class AttachmentUpdateIn(BaseModel):
    caption: Optional[str] = None


# ── Appointment detail (§7, §9, §10) ──────────────────────────────────

class AppointmentDetailOut(BaseModel):
    """Composite payload for `GET /appointments/{id}` covering §7, §9, §10.1.

    `profile` is included so the doctor "Begin consultation" view (§9) gets the
    patient health profile. `consultation` is the full consultation record (§10.1
    needs the locked, complete version when the appointment is `completed`).
    `attachments` carries metadata only — clients fetch bytes per id.
    """
    appointment: AppointmentOut
    patient: Optional[PatientOut] = None
    profile: Optional[ProfileOut] = None
    preconsult: Optional[PreconsultOut] = None
    consultation: Optional[ConsultationOut] = None
    masterConsentStatus: Literal["ok", "needs_reconsent"]
    attachments: list[AttachmentMetaOut] = Field(default_factory=list)


# ── Queue ─────────────────────────────────────────────────────────────

QueueSource = Literal["screening", "walk_in", "follow_up"]
QueueStatus = Literal["pending", "booked", "cancelled"]
QueuePriority = Literal["urgent", "routine"]
QueueCreateSource = Literal["screening", "walk_in"]


class QueueEntryCreate(BaseModel):
    patientId: int
    source: QueueCreateSource
    priority: QueuePriority = "routine"
    preferredDoctorId: Optional[int] = None
    targetDate: Optional[date] = None
    notes: Optional[str] = None
    sourceMeta: dict = Field(default_factory=dict)
    force: bool = False  # bypass duplicate-pending warning


class QueueEntryUpdate(BaseModel):
    priority: Optional[QueuePriority] = None
    preferredDoctorId: Optional[int] = None
    targetDate: Optional[date] = None
    notes: Optional[str] = None
    sourceMeta: Optional[dict] = None


class QueueBookIn(BaseModel):
    doctorId: int
    scheduledAt: datetime

    _aware = field_validator("scheduledAt")(_require_aware)


class QueueCancelIn(BaseModel):
    reason: Optional[str] = None


class QueueEntryOut(BaseModel):
    model_config = ConfigDict(from_attributes=True, populate_by_name=True)

    id: int = Field(validation_alias="queue_id")
    patientId: int = Field(validation_alias="patient_id")
    source: QueueSource
    status: QueueStatus
    priority: QueuePriority
    preferredDoctorId: Optional[int] = Field(default=None, validation_alias="preferred_doctor_id")
    targetDate: Optional[date] = Field(default=None, validation_alias="target_date")
    notes: Optional[str] = None
    sourceMeta: dict = Field(default_factory=dict, validation_alias="source_meta")
    appointmentId: Optional[int] = Field(default=None, validation_alias="appointment_id")
    createdBy: str = Field(validation_alias="created_by")
    createdAt: datetime = Field(validation_alias="created_at")
    bookedAt: Optional[datetime] = Field(default=None, validation_alias="booked_at")
    cancelledAt: Optional[datetime] = Field(default=None, validation_alias="cancelled_at")
    cancellationReason: Optional[str] = Field(default=None, validation_alias="cancellation_reason")


# ── Capture sessions (phone-as-camera via QR) ─────────────────────────

class CaptureSessionCreateIn(BaseModel):
    """Desktop → server: mint a capture session.

    `appointmentId` is required when purpose is appointment_attachment
    (that's where the phone's photos land) and ignored otherwise. The
    server re-validates the appointment exists and is writeable.
    """
    purpose: Literal["appointment_attachment", "rubber_stamp"]
    appointmentId: Optional[int] = None


class CaptureSessionOut(BaseModel):
    """Creation response. `token` is the raw secret — returned exactly once
    here so the desktop can build the QR; never re-fetchable afterwards."""
    id: int
    token: str
    purpose: Literal["appointment_attachment", "rubber_stamp"]
    expiresAt: datetime = Field(validation_alias="expires_at")

    model_config = ConfigDict(from_attributes=True, populate_by_name=True)


class CaptureSessionStatusOut(BaseModel):
    """Desktop poll response — never carries the token. `relayReady` flags
    that a rubber_stamp photo is parked and waiting to be pulled."""
    model_config = ConfigDict(from_attributes=True, populate_by_name=True)

    id: int
    purpose: Literal["appointment_attachment", "rubber_stamp"]
    expiresAt: datetime = Field(validation_alias="expires_at")
    closed: bool
    uploadCount: int = Field(validation_alias="upload_count")
    relayReady: bool


class CapturePeekOut(BaseModel):
    """Phone → server peek: just enough for the capture page to render the
    right UI. No appointment/patient detail — the scanner is unauthenticated
    beyond holding the token, so we leak nothing identifying."""
    purpose: Literal["appointment_attachment", "rubber_stamp"]
    expiresAt: datetime


# ── Composite endpoint responses ─────────────────────────────────────
# Named response models for endpoints that previously declared
# `response_model=dict` (or a bare `-> dict` return). The OpenAPI spec —
# and the frontend codegen it feeds — needs declared shapes; a bare dict
# comes out as an untyped object on the TS side. Wire output is unchanged:
# these only declare what the handlers already return.
# Multi-entity wrappers take *Response; single-concept payloads keep the *Out suffix.


class PatientCreateResponse(BaseModel):
    """POST /patients — the new patient plus its signed master consent."""

    patient: PatientOut
    masterConsent: ConsentOut


class PatientListResponse(BaseModel):
    """GET /patients — one search page."""

    patients: list[PatientOut]
    page: int


class PatientDetailResponse(BaseModel):
    """GET /patients/{id} — profile is null until the first intake save."""

    patient: PatientOut
    profile: ProfileOut | None


class MasterConsentResponse(BaseModel):
    """POST /patients/{id}/consents (and .../revoke)."""

    masterConsent: ConsentOut


class SessionConsentResponse(BaseModel):
    """POST /appointments/{id}/consent."""

    consent: ConsentOut
    appointment: AppointmentOut


class PreconsultGetResponse(BaseModel):
    """GET /appointments/{id}/preconsult — `editable` mirrors the backend
    state gate (consent_pending / data_collection)."""

    preconsult: PreconsultOut | None
    appointment: AppointmentOut
    editable: bool


class PreconsultUpsertResponse(BaseModel):
    """PUT /appointments/{id}/preconsult."""

    preconsult: PreconsultOut
    appointment: AppointmentOut


class MeetingTokenResponse(BaseModel):
    """LiveKit join credentials, minted per role."""

    room: str
    token: str
    serverUrl: str


class StartMeetingResponse(MeetingTokenResponse):
    """POST /appointments/{id}/start-meeting — token payload plus the
    appointment flipped to in_progress."""

    appointment: AppointmentOut


class ConsultationDraftResponse(BaseModel):
    """POST /appointments/{id}/consultation/draft."""

    consultationId: int
    draft: ConsultationOut


class SubmitConsultationResponse(BaseModel):
    """POST /consultations/{id}/submit without a follow-up."""

    consultation: ConsultationOut
    appointment: AppointmentOut


class SubmitConsultationWithAppointmentResponse(SubmitConsultationResponse):
    followUpAppointment: AppointmentOut


class SubmitConsultationWithQueueResponse(SubmitConsultationResponse):
    followUpQueueEntry: QueueEntryOut


class AppointmentCancelResponse(BaseModel):
    """POST /appointments/{id}/cancel without re-queueing."""

    appointment: AppointmentOut


class AppointmentCancelRequeueResponse(AppointmentCancelResponse):
    queueEntry: QueueEntryOut


class QueueBookResponse(BaseModel):
    """POST /queue/{id}/book."""

    queueEntry: QueueEntryOut
    appointment: AppointmentOut


class CaptureUploadOut(BaseModel):
    """POST /capture/{token} — upload acknowledgement from the phone relay."""

    ok: bool
    purpose: Literal["appointment_attachment", "rubber_stamp"]


class DoctorInviteCreateOut(BaseModel):
    """POST /doctors/invites and POST /doctors/{id}/reinvite-reapply."""

    inviteId: int
    email: str


class SysadminMeOut(BaseModel):
    """GET /sysadmin/me."""

    username: str
    # The login email; None only on a sys-admin created before Alembic 0020.
    email: str | None = None
    role: Literal["sys-admin"]
    fullName: str | None = None
    contact: str | None = None


class SystemConfigOut(BaseModel):
    """GET/PATCH /sysadmin/system-config."""

    # Keys are always emitted (possibly null); PATCH responses carry the full row.
    initializedAt: datetime | None
    instituteName: str | None
    instituteAddressLines: list[str] | None
    instituteContactPhone: str | None
    instituteContactEmail: str | None
    appTimezone: str | None
    exportTimezone: str | None
    masterConsentVersion: str | None
