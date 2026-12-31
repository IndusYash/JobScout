"""JobScout ORM models and Pydantic domain contracts."""

from datetime import datetime
from enum import Enum
from typing import Any
from uuid import uuid4

from pydantic import BaseModel, Field
from sqlalchemy import (
    JSON,
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from framework.state.models import Base, utc_now


def _new_id() -> str:
    return str(uuid4())


class VerificationStatus(str, Enum):
    VERIFIED_OPEN = "VERIFIED_OPEN"
    PARTIALLY_VERIFIED = "PARTIALLY_VERIFIED"
    UNVERIFIED = "UNVERIFIED"
    CLOSED = "CLOSED"
    EXPIRED = "EXPIRED"


class UserOpportunityStatus(str, Enum):
    NEW = "NEW"
    SAVED = "SAVED"
    APPLIED = "APPLIED"
    INTERVIEWING = "INTERVIEWING"
    REJECTED = "REJECTED"
    ARCHIVED = "ARCHIVED"
    DELETED = "DELETED"


class EligibilityStatus(str, Enum):
    ELIGIBLE = "ELIGIBLE"
    MAYBE = "MAYBE"
    INELIGIBLE = "INELIGIBLE"


class SourceType(str, Enum):
    JOB_BOARD = "JOB_BOARD"
    CAREER_PAGE = "CAREER_PAGE"
    ARTICLE = "ARTICLE"
    RSS = "RSS"


class ApplicationStatus(str, Enum):
    DRAFTED = "DRAFTED"
    AWAITING_APPROVAL = "AWAITING_APPROVAL"
    SUBMITTED = "SUBMITTED"
    HANDOFF_REQUIRED = "HANDOFF_REQUIRED"
    FAILED = "FAILED"
    SKIPPED = "SKIPPED"


# --- SQLAlchemy ORM Models ---


class CandidateProfileORM(Base):
    """Per-user configurable candidate profile."""

    __tablename__ = "candidate_profiles"

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=_new_id)
    user_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("users.id", ondelete="CASCADE"), unique=True, nullable=False
    )
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    college: Mapped[str] = mapped_column(String(200), default="", nullable=False)
    degree: Mapped[str] = mapped_column(String(100), default="B.Tech", nullable=False)
    branch: Mapped[str] = mapped_column(String(100), default="CSE", nullable=False)
    graduation_year: Mapped[int] = mapped_column(Integer, nullable=False)
    experience_years: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    skills: Mapped[list[str]] = mapped_column(JSON, default=list, nullable=False)
    projects: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list, nullable=False)
    target_roles: Mapped[list[str]] = mapped_column(JSON, default=list, nullable=False)
    preferred_locations: Mapped[list[str]] = mapped_column(JSON, default=list, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, onupdate=utc_now
    )


class DiscoverySourceORM(Base):
    """Registered public discovery source (job board, career page, RSS, news)."""

    __tablename__ = "discovery_sources"

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=_new_id)
    name: Mapped[str] = mapped_column(String(120), unique=True, nullable=False)
    source_type: Mapped[str] = mapped_column(String(32), nullable=False)
    adapter_name: Mapped[str] = mapped_column(String(64), nullable=False)
    base_url: Mapped[str] = mapped_column(String(512), nullable=False)
    config_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    poll_interval_hours: Mapped[int] = mapped_column(Integer, default=24, nullable=False)
    last_polled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)


class OpportunityORM(Base):
    """Canonical deduplicated employment opportunity shared across users."""

    __tablename__ = "opportunities"

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=_new_id)
    canonical_url: Mapped[str] = mapped_column(String(1024), unique=True, nullable=False)
    content_hash: Mapped[str] = mapped_column(String(64), index=True, nullable=False)
    company: Mapped[str] = mapped_column(String(200), index=True, nullable=False)
    title: Mapped[str] = mapped_column(String(300), index=True, nullable=False)
    description: Mapped[str] = mapped_column(Text, default="", nullable=False)
    location: Mapped[str] = mapped_column(String(200), default="Unspecified", nullable=False)
    work_mode: Mapped[str] = mapped_column(String(64), default="unspecified", nullable=False)
    experience_req: Mapped[str] = mapped_column(String(120), default="unspecified", nullable=False)
    grad_eligibility: Mapped[list[int]] = mapped_column(JSON, default=list, nullable=False)
    skills_required: Mapped[list[str]] = mapped_column(JSON, default=list, nullable=False)
    skills_preferred: Mapped[list[str]] = mapped_column(JSON, default=list, nullable=False)
    salary_info: Mapped[str | None] = mapped_column(String(200), nullable=True)
    employment_type: Mapped[str] = mapped_column(String(64), default="full_time", nullable=False)
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    first_discovered_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, nullable=False
    )
    last_verified_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    deadline_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    verification_status: Mapped[str] = mapped_column(
        String(32), default=VerificationStatus.UNVERIFIED.value, nullable=False, index=True
    )
    raw_metadata: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)


class OpportunitySourceORM(Base):
    """Provenance linking an Opportunity to every board/article that mentioned it."""

    __tablename__ = "opportunity_sources"

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=_new_id)
    opportunity_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("opportunities.id", ondelete="CASCADE"), nullable=False, index=True
    )
    source_id: Mapped[str | None] = mapped_column(
        String(64), ForeignKey("discovery_sources.id", ondelete="SET NULL"), nullable=True
    )
    source_url: Mapped[str] = mapped_column(String(1024), nullable=False)
    source_type: Mapped[str] = mapped_column(String(32), nullable=False)
    article_published_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    discovered_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, nullable=False
    )


class UserOpportunityStateORM(Base):
    """Per-user persistent job inbox, eligibility explanation, and application tracker."""

    __tablename__ = "user_opportunity_states"
    __table_args__ = (UniqueConstraint("user_id", "opportunity_id", name="uq_user_opportunity"),)

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=_new_id)
    user_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    opportunity_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("opportunities.id", ondelete="CASCADE"), nullable=False, index=True
    )
    match_score: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    eligibility_status: Mapped[str] = mapped_column(String(32), nullable=False)
    explanation: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    user_status: Mapped[str] = mapped_column(
        String(32), default=UserOpportunityStatus.NEW.value, nullable=False, index=True
    )
    notes: Mapped[str] = mapped_column(Text, default="", nullable=False)
    first_matched_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, nullable=False
    )
    applied_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class DailyDigestORM(Base):
    """Persisted daily digest summary per user."""

    __tablename__ = "daily_digests"

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=_new_id)
    user_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    session_id: Mapped[str | None] = mapped_column(
        String(64), ForeignKey("execution_sessions.id", ondelete="SET NULL"), nullable=True
    )
    digest_date: Mapped[str] = mapped_column(String(16), nullable=False, index=True)
    new_discovered_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    newly_published_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    still_open_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    summary_markdown: Mapped[str] = mapped_column(Text, default="", nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)


class ApplicationVaultORM(Base):
    """Per-user structured fact bank, resume snapshot, and auto-apply guardrails."""

    __tablename__ = "application_vaults"

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=_new_id)
    user_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("users.id", ondelete="CASCADE"), unique=True, nullable=False
    )
    full_name: Mapped[str] = mapped_column(String(150), default="", nullable=False)
    email: Mapped[str] = mapped_column(String(200), default="", nullable=False)
    phone: Mapped[str] = mapped_column(String(50), default="", nullable=False)
    location: Mapped[str] = mapped_column(String(200), default="India", nullable=False)
    linkedin_url: Mapped[str] = mapped_column(String(500), default="", nullable=False)
    github_url: Mapped[str] = mapped_column(String(500), default="", nullable=False)
    portfolio_url: Mapped[str] = mapped_column(String(500), default="", nullable=False)
    work_authorization: Mapped[str] = mapped_column(
        String(120), default="Authorized to work in India", nullable=False
    )
    needs_sponsorship: Mapped[str] = mapped_column(String(64), default="", nullable=False)
    willing_to_relocate: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    notice_period: Mapped[str] = mapped_column(String(100), default="Immediate", nullable=False)
    availability_date: Mapped[str] = mapped_column(String(100), default="", nullable=False)
    expected_ctc: Mapped[str] = mapped_column(String(100), default="", nullable=False)
    cgpa: Mapped[str] = mapped_column(String(32), default="", nullable=False)
    resume_filename: Mapped[str] = mapped_column(String(255), default="", nullable=False)
    resume_text: Mapped[str] = mapped_column(Text, default="", nullable=False)
    resume_path: Mapped[str] = mapped_column(String(500), default="", nullable=False)
    resume_content_b64: Mapped[str] = mapped_column(Text, default="", nullable=False)
    custom_qa: Mapped[dict[str, str]] = mapped_column(JSON, default=dict, nullable=False)
    auto_apply_enabled: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    auto_apply_min_score: Mapped[float] = mapped_column(Float, default=75.0, nullable=False)
    auto_apply_daily_limit: Mapped[int] = mapped_column(Integer, default=10, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, onupdate=utc_now
    )


class JobApplicationORM(Base):
    """Persisted application draft, Q&A audit trail, and submission status."""

    __tablename__ = "job_applications"
    __table_args__ = (UniqueConstraint("user_id", "opportunity_id", name="uq_user_job_app"),)

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=_new_id)
    user_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    opportunity_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("opportunities.id", ondelete="CASCADE"), nullable=False, index=True
    )
    status: Mapped[str] = mapped_column(
        String(32), default=ApplicationStatus.DRAFTED.value, nullable=False, index=True
    )
    adapter_used: Mapped[str] = mapped_column(String(64), default="generic", nullable=False)
    application_url: Mapped[str] = mapped_column(String(1024), default="", nullable=False)
    answers_json: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list, nullable=False)
    cover_note: Mapped[str] = mapped_column(Text, default="", nullable=False)
    requires_manual_reason: Mapped[str | None] = mapped_column(String(200), nullable=True)
    external_confirmation: Mapped[str | None] = mapped_column(String(500), nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    submitted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, onupdate=utc_now
    )


class ColdEmailLogORM(Base):
    """Persisted record of cold application emails sent to recruiters."""

    __tablename__ = "cold_email_logs"

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=_new_id)
    user_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    to_email: Mapped[str] = mapped_column(String(255), nullable=False, index=True)
    subject: Mapped[str] = mapped_column(String(500), nullable=False)
    body: Mapped[str] = mapped_column(Text, default="", nullable=False)
    resume_filename: Mapped[str | None] = mapped_column(String(255), nullable=True)
    status: Mapped[str] = mapped_column(String(32), default="SENT", nullable=False)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    sent_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)


# --- Pydantic Domain Schemas ---


class CandidateProfile(BaseModel):
    """Configurable candidate profile used for eligibility and ranking."""

    user_id: str = "local-default-user"
    name: str
    college: str = ""
    degree: str = "B.Tech"
    branch: str = "CSE"
    graduation_year: int
    experience_years: int = 0
    skills: list[str] = Field(default_factory=list)
    projects: list[dict[str, Any]] = Field(default_factory=list)
    target_roles: list[str] = Field(default_factory=list)
    preferred_locations: list[str] = Field(default_factory=list)


class RawDiscoveredItem(BaseModel):
    """Unnormalized item returned by a discovery source adapter."""

    source_name: str
    source_type: SourceType
    source_url: str
    application_url: str | None = None
    company: str = ""
    title: str = ""
    raw_text: str = ""
    raw_html: str | None = None
    location: str = "Unspecified"
    work_mode: str = "unspecified"
    employment_type: str = "full_time"
    salary_info: str | None = None
    published_at: datetime | None = None
    article_published_at: datetime | None = None
    deadline_at: datetime | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)


class NormalizedOpportunity(BaseModel):
    """Normalized, deduplicable job opportunity."""

    canonical_url: str
    content_hash: str
    company: str
    title: str
    description: str
    location: str = "Unspecified"
    work_mode: str = "unspecified"
    experience_req: str = "unspecified"
    grad_eligibility: list[int] = Field(default_factory=list)
    skills_required: list[str] = Field(default_factory=list)
    skills_preferred: list[str] = Field(default_factory=list)
    salary_info: str | None = None
    employment_type: str = "full_time"
    published_at: datetime | None = None
    deadline_at: datetime | None = None
    source_url: str
    source_type: SourceType
    article_published_at: datetime | None = None
    raw_metadata: dict[str, Any] = Field(default_factory=dict)


class EligibilityAssessment(BaseModel):
    """Explainable eligibility and match score for a candidate."""

    eligibility_status: EligibilityStatus
    match_score: float
    matched_required_skills: list[str] = Field(default_factory=list)
    missing_required_skills: list[str] = Field(default_factory=list)
    matched_preferred_skills: list[str] = Field(default_factory=list)
    reasons: list[str] = Field(default_factory=list)
    needs_llm_clarification: bool = False


class VerificationResult(BaseModel):
    """Result of independent URL and deadline verification."""

    status: VerificationStatus
    http_status: int | None = None
    final_url: str | None = None
    reason: str


class ApplicationVault(BaseModel):
    """Per-user structured fact bank and auto-apply configuration."""

    user_id: str = "local-default-user"
    full_name: str = ""
    email: str = ""
    phone: str = ""
    location: str = "India"
    linkedin_url: str = ""
    github_url: str = ""
    portfolio_url: str = ""
    work_authorization: str = "Authorized to work in India"
    needs_sponsorship: str = ""
    willing_to_relocate: bool = True
    notice_period: str = "Immediate"
    availability_date: str = ""
    expected_ctc: str = ""
    cgpa: str = ""
    resume_filename: str = ""
    resume_text: str = ""
    resume_path: str = ""
    has_stored_resume: bool = False
    custom_qa: dict[str, str] = Field(default_factory=dict)
    auto_apply_enabled: bool = False
    auto_apply_min_score: float = 75.0
    auto_apply_daily_limit: int = 10


class ApplicationFormField(BaseModel):
    """Single form field extracted from a job application page or ATS schema."""

    field_name: str
    question: str
    field_type: str = "text"  # text, textarea, email, tel, url, select, radio, checkbox, file
    required: bool = False
    options: list[str] = Field(default_factory=list)


class ApplicationAnswer(BaseModel):
    """Answer produced for a single recruiter question with provenance."""

    field_name: str
    question: str
    answer: str = ""
    source: str = "vault"  # vault, custom_qa, llm_grounded, resume_file, needs_user_input
    confidence: float = 1.0
    needs_user_input: bool = False


class JobApplicationRecord(BaseModel):
    """Serializable view of a prepared or submitted job application."""

    id: str | None = None
    user_id: str
    opportunity_id: str
    status: ApplicationStatus = ApplicationStatus.DRAFTED
    adapter_used: str = "generic"
    application_url: str = ""
    answers: list[ApplicationAnswer] = Field(default_factory=list)
    cover_note: str = ""
    requires_manual_reason: str | None = None
    external_confirmation: str | None = None
    error_message: str | None = None
    submitted_at: str | None = None
