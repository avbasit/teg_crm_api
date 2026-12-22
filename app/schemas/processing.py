"""Processing & Tracking: stage lists, processing files, applicants and the file timeline."""

import uuid
from datetime import date, datetime
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator

from app.schemas.common import ApiModel
from app.schemas.processing_renewals import CompanyRef, RenewalInfo
from app.schemas.users import UserRef

FileStatus = Literal[
    "draft",
    "active",
    "on_hold_client",
    "on_hold_compliance",
    "submitted",
    "decision_received",
    "completed",
    "withdrawn",
    "refused",
    "cancelled",
]
Priority = Literal["normal", "high", "urgent"]
Relationship = Literal["main", "spouse", "child", "parent", "sibling"]
ReferenceKind = Literal[
    "receipt", "ciu_file_number", "i526e_receipt", "visa_application_number", "other"
]
Visibility = Literal["internal", "partner", "client"]
PartnerMilestone = Literal[
    "stage_1", "stage_2", "stage_3", "stage_4", "stage_5", "stage_6", "stage_7", "stage_8"
]
StageState = Literal["done", "current", "upcoming", "skipped"]
NotifyWho = Literal["case_manager", "sales_owner", "head_of_processing"]
ExpectedUnit = Literal["days", "weeks"]
ClockLevel = Literal["none", "green", "amber", "red", "paused"]


def _clean(value: str | None) -> str | None:
    value = (value or "").strip()
    return value or None


# --- Stage lists (Settings › Processing Stages) -------------------------------------------


class StageIn(BaseModel):
    """One stage as the Super Admin edits it."""

    name: str = Field(min_length=1, max_length=120)
    expected_days: int | None = Field(default=None, ge=0, le=3650)
    """Calendar days (weeks are sent as days x 7, with ``expected_unit`` "weeks")."""
    expected_unit: ExpectedUnit = "days"
    is_mandatory: bool = True
    client_label: str | None = Field(default=None, max_length=500)
    exit_criteria: list[str] = Field(default_factory=list, max_length=12)
    partner_milestone: PartnerMilestone | None = None
    task_title: str | None = Field(default=None, max_length=200)
    """Stage rule: a task created when a file enters the stage."""
    task_due_days: int | None = Field(default=None, ge=0, le=365)
    """Days after entering the stage the task is due (empty = the stage's expected days)."""
    notify: list[NotifyWho] = Field(default_factory=list, max_length=3)
    """Stage rule: who is notified when a file enters the stage."""
    documents_verified: bool = False
    """Stage rule: all required documents must be verified before a file enters the stage."""

    @field_validator("task_title")
    @classmethod
    def _task(cls, value: str | None) -> str | None:
        return _clean(value)

    @field_validator("notify")
    @classmethod
    def _notify(cls, value: list[NotifyWho]) -> list[NotifyWho]:
        return list(dict.fromkeys(value))

    @field_validator("name")
    @classmethod
    def _name(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("Give the stage a name.")
        return value

    @field_validator("client_label")
    @classmethod
    def _label(cls, value: str | None) -> str | None:
        return _clean(value)

    @field_validator("exit_criteria")
    @classmethod
    def _criteria(cls, value: list[str]) -> list[str]:
        items = [item.strip() for item in value if item.strip()]
        if any(len(item) > 200 for item in items):
            raise ValueError("Keep each exit criterion under 200 characters.")
        return list(dict.fromkeys(items))


class StageListSave(BaseModel):
    """The whole stage list of a programme, in order."""

    stages: list[StageIn] = Field(min_length=1, max_length=40)

    @field_validator("stages")
    @classmethod
    def _unique(cls, value: list[StageIn]) -> list[StageIn]:
        names = [s.name.casefold() for s in value]
        if len(set(names)) != len(names):
            raise ValueError("Two stages have the same name.")
        return value


class StageOut(ApiModel):
    """A stage in a stage list."""

    id: uuid.UUID
    position: int
    name: str
    expected_days: int | None
    expected_unit: ExpectedUnit
    is_mandatory: bool
    client_label: str | None
    exit_criteria: list[str]
    partner_milestone: PartnerMilestone | None
    task_title: str | None
    task_due_days: int | None
    notify: list[NotifyWho]
    documents_verified: bool


class ProgramRef(ApiModel):
    """A programme, briefly."""

    id: uuid.UUID
    name: str
    code: str
    category: str | None = None


class StageListSummary(BaseModel):
    """One row of Settings › Processing Stages."""

    program: ProgramRef
    is_active: bool
    version: int | None
    stage_count: int
    open_files: int


class StageListOut(BaseModel):
    """A programme's current stage list."""

    program: ProgramRef
    template_id: uuid.UUID | None
    version: int | None
    stages: list[StageOut]
    files_on_version: int
    """Files opened on this version (saving then makes a new version)."""


# --- Files ---------------------------------------------------------------------------------


class NamedRef(ApiModel):
    """Something with an id and a name."""

    id: uuid.UUID
    name: str


class OfficeRef(ApiModel):
    """A TEG office."""

    id: uuid.UUID
    name: str
    letter: str


class StageRef(BaseModel):
    """The file's current stage."""

    id: uuid.UUID
    name: str
    position: int
    expected_days: int | None
    expected_unit: ExpectedUnit
    client_label: str | None


class LeadBrief(BaseModel):
    """The lead a file was opened from."""

    id: uuid.UUID
    full_name: str


class StageClock(BaseModel):
    """The stage clock: calendar days in the stage against its expected days (P4)."""

    level: ClockLevel
    """green / amber (from 80%) / red (from 100%); paused while On hold (client)."""
    percent: int | None
    days_used: int
    expected_days: int | None


class FileListItem(BaseModel):
    """A file in a list."""

    id: uuid.UUID
    file_number: str
    client_name: str
    program: ProgramRef
    route: NamedRef | None
    office: OfficeRef | None
    status: FileStatus
    priority: Priority
    current_stage: StageRef | None
    stage_count: int
    stage_entered_at: datetime
    days_in_stage: int
    stage_due_on: date | None
    """When the current stage should be finished (entered + expected days)."""
    overdue: bool
    """Past the current stage's due date."""
    clock: StageClock
    case_manager: UserRef | None
    sales_owner: UserRef | None
    partner: NamedRef | None
    lead: LeadBrief | None
    opened_at: datetime
    target_submission_date: date | None
    closed_at: datetime | None


class FileStage(BaseModel):
    """A stage of the file's stage list, with where the file is."""

    id: uuid.UUID
    position: int
    name: str
    expected_days: int | None
    is_mandatory: bool
    client_label: str | None
    exit_criteria: list[str]
    documents_verified: bool = False
    state: StageState
    entered_at: datetime | None


class ApplicantOut(BaseModel):
    """An applicant on a file."""

    id: uuid.UUID
    contact_id: uuid.UUID | None
    full_name: str
    relationship: Relationship
    date_of_birth: date | None
    nationality: str | None
    passport_number: str | None
    passport_expiry: date | None
    passport_warning: bool
    """The passport expires sooner than the programme's minimum validity."""
    is_included: bool
    valid_until: date | None = None
    """When the visa, residence card or passport issued to them expires (renewals)."""


class ReferenceOut(BaseModel):
    """A government number on a file."""

    id: uuid.UUID
    kind: ReferenceKind
    value: str
    issued_on: date | None
    notes: str | None
    created_at: datetime


class QueryOut(BaseModel):
    """A request for evidence (RFE) or other query from the authority."""

    id: uuid.UUID
    received_on: date
    description: str
    response_due_on: date | None
    responded_on: date | None
    outcome: str | None
    days_left: int | None
    """Days to the response deadline (negative = overdue); none once answered or undated."""
    created_at: datetime


class PaymentGate(BaseModel):
    """Payments not received yet that a stage needs before the file enters it (P5)."""

    stage: str
    payments: list[str]


class FileAllowed(BaseModel):
    """What the signed-in user may do on this file."""

    edit: bool
    assign: bool
    override: bool
    override_payments: bool
    """Override a payment gate (Finance and up)."""
    verify: bool = False
    """Mark documents verified or needing correction (case manager and support staff on
    their files, Head of Processing and up on all)."""
    statuses: list[FileStatus]
    kyc: bool = False
    """See the KYC tab (``processing.kyc`` view)."""
    archive: bool = False
    """Archive offline (P8): a completed, refused or withdrawn file, by those who close files."""
    valid_until: bool = False
    """Set applicants' valid-until dates (also on a completed file)."""
    renewal: bool = False
    """Open a renewal file (completed, or at a Renewal due stage; none open yet)."""
    company: bool = False
    """Link the file to a company from Business Formation."""


ConsentMethod = Literal["signed_form", "email", "portal", "other"]


class ConsentOut(BaseModel):
    """The client's recorded consent (PR-DP2)."""

    on: date
    version: int
    method: ConsentMethod
    notes: str | None
    recorded_by: UserRef | None
    recorded_at: datetime | None


class KycSummary(BaseModel):
    """KYC progress on a file (counts only; the records are on the KYC tab)."""

    required: int
    """Adult applicants included on the file: each needs an approved KYC record."""
    approved: int
    waiting: int
    """With the Compliance Officer or a Super Admin."""
    blockers: list[str]
    """What stops the file going to Submitted."""
    consent: ConsentOut | None
    consent_form_version: int | None
    """The newest published consent form (None while there is only a draft)."""


class DocumentProgress(BaseModel):
    """Required documents verified (or submitted) out of all required documents."""

    required: int
    done: int
    percent: int


class FileDetail(FileListItem):
    """File 360."""

    template_version: int
    agent_of_record: str | None
    agent_of_record_required: bool
    close_reason: str | None
    archived_at: datetime | None = None
    archived_documents: int | None = None
    contact_id: uuid.UUID | None
    support_staff: list[UserRef]
    stages: list[FileStage]
    applicants: list[ApplicantOut]
    references: list[ReferenceOut]
    tasks: list["FileTaskOut"]
    deal_won_at: datetime | None
    handover_days: int | None
    """Days from the deal being won to the file being opened."""
    legacy_ref: str | None
    """Where an imported file came from (e.g. "Portugal D2 #1")."""
    documents: DocumentProgress
    queries: list[QueryOut]
    payment_gates: list[PaymentGate]
    """Stages waiting for payments (labels only; amounts are on the Payments tab)."""
    kyc: KycSummary
    renewal: RenewalInfo | None = None
    needs_company: bool = False
    """The programme needs a company (Business Formation)."""
    company: CompanyRef | None = None
    allowed: FileAllowed


class FileFields(BaseModel):
    """Fields shared by opening a file from a lead and creating one by hand."""

    program_id: uuid.UUID | None = None
    route_id: uuid.UUID | None = None
    office_id: uuid.UUID | None = None
    case_manager_user_id: uuid.UUID | None = None
    support_user_ids: list[uuid.UUID] = Field(default_factory=list, max_length=10)
    priority: Priority = "normal"
    target_submission_date: date | None = None
    agent_of_record: str | None = Field(default=None, max_length=200)

    @field_validator("agent_of_record")
    @classmethod
    def _agent(cls, value: str | None) -> str | None:
        return _clean(value)


class FileOpen(FileFields):
    """Open a processing file from a won lead (programme defaults to the lead's)."""


class FileCreate(FileFields):
    """New file for a client without a won lead."""

    program_id: uuid.UUID | None = None
    client_name: str = Field(min_length=2, max_length=200)
    phone: str | None = Field(default=None, max_length=40)
    email: str | None = Field(default=None, max_length=200)

    @field_validator("client_name")
    @classmethod
    def _client(cls, value: str) -> str:
        return " ".join(value.split())


class FileUpdate(BaseModel):
    """Change a file's details (only the fields sent)."""

    client_name: str | None = Field(default=None, min_length=2, max_length=200)
    route_id: uuid.UUID | None = None
    office_id: uuid.UUID | None = None
    priority: Priority | None = None
    target_submission_date: date | None = None
    agent_of_record: str | None = Field(default=None, max_length=200)


class AssignIn(BaseModel):
    """Who runs and supports a file."""

    case_manager_user_id: uuid.UUID | None
    support_user_ids: list[uuid.UUID] = Field(default_factory=list, max_length=10)


class StageMoveIn(BaseModel):
    """Move a file to another stage of its list."""

    to_stage_id: uuid.UUID
    checked: list[str] = Field(default_factory=list, max_length=12)
    comment: str | None = Field(default=None, max_length=2000)
    override_reason: str | None = Field(default=None, max_length=1000)

    @field_validator("comment", "override_reason")
    @classmethod
    def _text(cls, value: str | None) -> str | None:
        return _clean(value)


class StatusIn(BaseModel):
    """Change a file's status."""

    status: FileStatus
    reason: str | None = Field(default=None, max_length=1000)

    @field_validator("reason")
    @classmethod
    def _reason(cls, value: str | None) -> str | None:
        return _clean(value)


class ApplicantIn(BaseModel):
    """Add an applicant."""

    full_name: str = Field(min_length=2, max_length=200)
    relationship: Relationship
    date_of_birth: date | None = None
    nationality: str | None = Field(default=None, min_length=2, max_length=2)
    passport_number: str | None = Field(default=None, max_length=40)
    passport_expiry: date | None = None
    is_included: bool = True

    @field_validator("nationality")
    @classmethod
    def _country(cls, value: str | None) -> str | None:
        return value.upper() if value else None

    @field_validator("passport_number")
    @classmethod
    def _passport(cls, value: str | None) -> str | None:
        return _clean(value.upper() if value else value)


class ApplicantUpdate(BaseModel):
    """Change an applicant (only the fields sent)."""

    full_name: str | None = Field(default=None, min_length=2, max_length=200)
    relationship: Relationship | None = None
    date_of_birth: date | None = None
    nationality: str | None = Field(default=None, min_length=2, max_length=2)
    passport_number: str | None = Field(default=None, max_length=40)
    passport_expiry: date | None = None
    is_included: bool | None = None

    @field_validator("nationality")
    @classmethod
    def _country(cls, value: str | None) -> str | None:
        return value.upper() if value else None

    @field_validator("passport_number")
    @classmethod
    def _passport(cls, value: str | None) -> str | None:
        return _clean(value.upper() if value else value)


class ReferenceIn(BaseModel):
    """Add a government number."""

    kind: ReferenceKind
    value: str = Field(min_length=1, max_length=120)
    issued_on: date | None = None
    notes: str | None = Field(default=None, max_length=500)

    @field_validator("value")
    @classmethod
    def _value(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("Enter the number.")
        return value

    @field_validator("notes")
    @classmethod
    def _notes(cls, value: str | None) -> str | None:
        return _clean(value)


class QueryIn(BaseModel):
    """Log a query (RFE) from the authority."""

    received_on: date
    description: str = Field(min_length=1, max_length=2000)
    response_due_on: date | None = None

    @field_validator("description")
    @classmethod
    def _description(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("Say what the authority asked for.")
        return value


class QueryUpdate(BaseModel):
    """Change a query, or record the answer (responded on, outcome)."""

    received_on: date | None = None
    description: str | None = Field(default=None, min_length=1, max_length=2000)
    response_due_on: date | None = None
    responded_on: date | None = None
    outcome: str | None = Field(default=None, max_length=2000)

    @field_validator("outcome")
    @classmethod
    def _outcome(cls, value: str | None) -> str | None:
        return _clean(value)


class NoteIn(BaseModel):
    """A note on the file timeline."""

    body: str = Field(min_length=1, max_length=5000)
    visibility: Visibility = "internal"

    @field_validator("body")
    @classmethod
    def _body(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("Write the note.")
        return value


class TimelineEntry(BaseModel):
    """One entry on the file timeline."""

    id: uuid.UUID
    type: str
    body: str | None
    meta: dict[str, Any]
    visibility: Visibility
    user: UserRef | None
    occurred_at: datetime


class RouteOption(BaseModel):
    """An investment route offered when opening a file."""

    id: uuid.UUID
    name: str


class ProgramOption(BaseModel):
    """A programme a file can be opened on."""

    id: uuid.UUID
    name: str
    code: str
    category: str | None
    has_stages: bool
    agent_of_record_required: bool
    routes: list[RouteOption]


class StaffOption(BaseModel):
    """Someone who can be named on a file."""

    id: uuid.UUID
    full_name: str
    username: str
    role: str
    office_id: uuid.UUID | None


class ProcessingOptions(BaseModel):
    """Choices for opening and assigning files."""

    programs: list[ProgramOption]
    offices: list[OfficeRef]
    staff: list[StaffOption]
    default_office_id: uuid.UUID | None


# --- File tasks (P2) -----------------------------------------------------------------------


class FileTaskOut(BaseModel):
    """A task on a processing file."""

    id: uuid.UUID
    title: str
    due_at: datetime
    completed_at: datetime | None
    is_overdue: bool
    created_from: Literal["manual", "stage_rule"]
    assignee: UserRef | None


class FileTaskIn(BaseModel):
    """`POST /processing/files/{id}/tasks`: a task on the file."""

    title: str = Field(min_length=1, max_length=200)
    due_on: date
    assigned_to_user_id: uuid.UUID | None = None
    """Empty = the case manager (or you, when the file has none)."""

    @field_validator("title")
    @classmethod
    def _title(cls, value: str) -> str:
        value = " ".join(value.split())
        if not value:
            raise ValueError("Say what needs doing.")
        return value


class FileTaskUpdate(BaseModel):
    """`PATCH /processing/tasks/{id}`: complete, reopen or move a file task."""

    completed: bool | None = None
    due_on: date | None = None


# --- Pipeline board (P2) -------------------------------------------------------------------


class BoardProgram(BaseModel):
    """A programme the board can show."""

    id: uuid.UUID
    name: str
    code: str
    open_files: int


class BoardColumn(BaseModel):
    """A stage column (the programme's current stage list)."""

    key: str
    """The stage name, lower-cased (older lists match by name); ``__other`` for the rest."""
    name: str
    position: int
    expected_days: int | None
    is_mandatory: bool
    count: int
    overdue: int


class BoardStage(BaseModel):
    """A stage of one stage-list version, for moving cards."""

    id: uuid.UUID
    name: str
    position: int
    is_mandatory: bool
    exit_criteria: list[str]
    documents_verified: bool = False


class BoardCard(BaseModel):
    """A file on the board."""

    id: uuid.UUID
    file_number: str
    client_name: str
    status: FileStatus
    priority: Priority
    column: str
    template_id: uuid.UUID
    current_stage_id: uuid.UUID | None
    days_in_stage: int
    stage_due_on: date | None
    overdue: bool
    clock: StageClock
    case_manager: UserRef | None
    open_tasks: int


class Handover(BaseModel):
    """Deal won → file opened, over the last 12 months."""

    files: int
    average_days: float | None
    longest_days: int | None


class BoardOut(BaseModel):
    """`GET /processing/board`."""

    programs: list[BoardProgram]
    program: ProgramRef | None
    columns: list[BoardColumn]
    stages: dict[str, list[BoardStage]]
    """Stage-list version id → its stages (a card moves within its own version)."""
    cards: list[BoardCard]
    handover: Handover
    can_move: bool
    can_override: bool


FileDetail.model_rebuild()
