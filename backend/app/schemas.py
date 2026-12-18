from __future__ import annotations

import re
from datetime import datetime
from typing import Any, Literal
from urllib.parse import urlparse

from pydantic import BaseModel, ConfigDict, Field, field_validator

LevelType = Literal["fatal", "error", "warning", "info", "debug"]
IssueStatusType = Literal["unresolved", "resolved", "ignored"]
KeyType = Literal["server", "browser"]
RoleType = Literal["admin", "member", "user"]

_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9\-]{1,62}[a-z0-9]$")
_EMAIL_RE = re.compile(r"^[^\s@<>\"'\\]{1,64}@[^\s@<>\"'\\]{1,120}\.[^\s@<>\"'\\]{2,32}$")


def _validate_optional_http_url(value: str | None) -> str | None:
    if value is None:
        return None
    cleaned = value.strip()
    if not cleaned:
        return ""
    if any(ch in cleaned for ch in ("\r", "\n", "\x00", " ")):
        raise ValueError("URL must not contain whitespace or control characters")
    parsed = urlparse(cleaned)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ValueError("URL must start with http:// or https:// and include a valid host")
    return cleaned.rstrip("/")


def _validate_optional_email(value: str | None) -> str | None:
    if value is None:
        return None
    cleaned = value.strip()
    if not cleaned:
        return ""
    if not _EMAIL_RE.match(cleaned):
        raise ValueError("Invalid email address format")
    return cleaned


# --- Ingest ---

class StackFrame(BaseModel):
    filename: str = Field(..., max_length=512)
    function: str | None = Field(default=None, max_length=256)
    lineno: int | None = Field(default=None, ge=0)
    colno: int | None = Field(default=None, ge=0)
    context_line: str | None = Field(default=None, max_length=1024)
    in_app: bool = True


class Breadcrumb(BaseModel):
    timestamp: datetime | None = None
    category: str = Field(default="default", max_length=64)
    message: str | None = Field(default=None, max_length=1024)
    level: LevelType = "info"
    data: dict[str, Any] | None = None


class IngestEventRequest(BaseModel):
    event_id: str | None = Field(default=None, max_length=36)
    timestamp: datetime | None = None
    level: LevelType = "error"
    environment: str = Field(default="production", max_length=64)
    release: str | None = Field(default=None, max_length=64)
    platform: str = Field(default="other", max_length=32)

    exception_type: str | None = Field(default=None, max_length=128)
    message: str = Field(..., min_length=1, max_length=8192)
    culprit: str | None = Field(default=None, max_length=255)
    fingerprint: list[str] | None = Field(default=None, max_length=10)

    stacktrace: list[StackFrame] | None = Field(default=None, max_length=150)
    request: dict[str, Any] | None = None
    user: dict[str, Any] | None = None
    tags: dict[str, str] | None = None
    extra: dict[str, Any] | None = None
    breadcrumbs: list[Breadcrumb] | None = Field(default=None, max_length=50)

    @field_validator("environment", "platform")
    @classmethod
    def _strip_lower(cls, value: str) -> str:
        cleaned = value.strip().lower()
        return cleaned or "unknown"


class IngestEventResponse(BaseModel):
    event_id: str
    issue_id: int
    status: str = "accepted"


# --- Auth & Users ---

class LoginRequest(BaseModel):
    username: str = Field(..., min_length=1, max_length=160)
    password: str = Field(..., min_length=1, max_length=128)
    remember_me: bool = False


class RegisterRequest(BaseModel):
    username: str = Field(..., min_length=3, max_length=64)
    email: str = Field(..., min_length=5, max_length=160)
    full_name: str | None = Field(default=None, max_length=120)
    password: str = Field(..., min_length=8, max_length=128)

    @field_validator("email")
    @classmethod
    def _validate_email(cls, value: str) -> str:
        cleaned = value.strip().lower()
        if not _EMAIL_RE.match(cleaned):
            raise ValueError("Invalid email address")
        return cleaned


class SetPasswordRequest(BaseModel):
    new_password: str = Field(..., min_length=8, max_length=128)


class AuthProvidersResponse(BaseModel):
    allow_self_registration: bool = True
    google_enabled: bool = False


class ChangePasswordRequest(BaseModel):
    current_password: str = Field(..., min_length=1, max_length=128)
    new_password: str = Field(..., min_length=8, max_length=128)


class UserCreateRequest(BaseModel):
    username: str = Field(..., min_length=3, max_length=64)
    email: str | None = Field(default=None, max_length=160)
    full_name: str | None = Field(default=None, max_length=120)
    password: str = Field(..., min_length=8, max_length=128)
    role: RoleType = "user"
    all_projects_access: bool = False
    project_ids: list[int] = Field(default_factory=list)

    @field_validator("email")
    @classmethod
    def _validate_opt_email(cls, value: str | None) -> str | None:
        return _validate_optional_email(value)


class UserUpdateRequest(BaseModel):
    email: str | None = Field(default=None, max_length=160)
    full_name: str | None = Field(default=None, max_length=120)
    role: RoleType | None = None
    is_active: bool | None = None
    new_password: str | None = Field(default=None, min_length=8, max_length=128)
    all_projects_access: bool | None = None
    project_ids: list[int] | None = None

    @field_validator("email")
    @classmethod
    def _validate_opt_email(cls, value: str | None) -> str | None:
        return _validate_optional_email(value)


class UserResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    username: str
    email: str | None = None
    full_name: str | None = None
    avatar_url: str | None = None
    auth_provider: str = "local"
    google_linked: bool = False
    role: str
    all_projects_access: bool = False
    project_ids: list[int] = Field(default_factory=list)
    is_active: bool
    last_login_at: datetime | None = None
    created_at: datetime


class LoginResponse(BaseModel):
    user: UserResponse
    access_token: str


# --- Projects & API Keys ---

class ProjectCreateRequest(BaseModel):
    name: str = Field(..., min_length=2, max_length=120)
    slug: str = Field(..., min_length=3, max_length=64)
    platform: str = Field(default="other", max_length=32)
    retention_days: int = Field(default=30, ge=1, le=365)

    @field_validator("slug")
    @classmethod
    def _validate_slug(cls, value: str) -> str:
        cleaned = value.strip().lower()
        if not _SLUG_RE.match(cleaned):
            raise ValueError("Slug must be 3-64 lowercase alphanumeric characters or hyphens")
        return cleaned


class ProjectUpdateRequest(BaseModel):
    name: str | None = Field(default=None, min_length=2, max_length=120)
    platform: str | None = Field(default=None, max_length=32)
    retention_days: int | None = Field(default=None, ge=1, le=365)


class ProjectResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    slug: str
    name: str
    platform: str
    retention_days: int
    owner_id: int | None = None
    can_manage: bool = False
    created_at: datetime
    unresolved_count: int = 0


class ApiKeyCreateRequest(BaseModel):
    label: str = Field(default="default", min_length=1, max_length=80)
    key_type: KeyType = "server"
    allowed_origins: str | None = Field(default=None, max_length=1024)
    rate_limit_rpm: int = Field(default=120, ge=1, le=10000)


class ApiKeyUpdateRequest(BaseModel):
    label: str | None = Field(default=None, min_length=1, max_length=80)
    key_type: KeyType | None = None
    allowed_origins: str | None = Field(default=None, max_length=1024)
    rate_limit_rpm: int | None = Field(default=None, ge=1, le=10000)


class ApiKeyResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    project_id: int
    label: str
    key_prefix: str
    key_type: str
    allowed_origins: str | None
    rate_limit_rpm: int
    is_active: bool
    last_used_at: datetime | None
    created_at: datetime
    can_reveal: bool = False
    reveal_until: datetime | None = None
    reveal_remaining_seconds: int = 0


class ApiKeyCreatedResponse(ApiKeyResponse):
    raw_key: str


class ApiKeyRevealResponse(BaseModel):
    id: int
    raw_key: str
    reveal_until: datetime
    reveal_remaining_seconds: int


# --- Issues & Events ---

class IssueListItem(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    project_id: int
    project_slug: str = ""
    project_name: str = ""
    title: str
    culprit: str | None
    level: str
    status: str
    is_regression: bool
    events_count: int
    first_seen: datetime
    last_seen: datetime
    last_environment: str
    last_release: str | None
    resolved_in_release: str | None = None


class IssueListResponse(BaseModel):
    items: list[IssueListItem]
    total: int
    page: int
    page_size: int


class IssueStatusUpdateRequest(BaseModel):
    status: IssueStatusType
    resolved_in_release: str | None = Field(default=None, max_length=64)


class EventDetail(BaseModel):
    id: int
    event_id: str
    project_id: int
    issue_id: int
    timestamp: datetime
    environment: str
    release: str | None
    platform: str
    level: str
    exception_type: str | None
    message: str
    stacktrace: list[dict[str, Any]] | None = None
    request: dict[str, Any] | None = None
    user: dict[str, Any] | None = None
    tags: dict[str, Any] | None = None
    extra: dict[str, Any] | None = None
    breadcrumbs: list[dict[str, Any]] | None = None


class SparklineBucket(BaseModel):
    hour: str
    count: int


class IssueDetailResponse(BaseModel):
    issue: IssueListItem
    sparkline_24h: list[SparklineBucket]
    latest_event: EventDetail | None
    total_stored_events: int


class EventListItem(BaseModel):
    id: int
    event_id: str
    timestamp: datetime
    environment: str
    release: str | None
    level: str
    message: str


class EventListResponse(BaseModel):
    items: list[EventListItem]
    total: int


class IssuesStatsResponse(BaseModel):
    unresolved_count: int
    events_24h: int
    regressions_count: int
    active_projects_count: int
    total_issues_count: int


class IssueBulkActionRequest(BaseModel):
    issue_ids: list[int] = Field(..., min_length=1, max_length=200)
    action: Literal["resolve", "ignore", "reopen", "delete"]


class IssueBulkActionResponse(BaseModel):
    affected: int
    action: str


class IssueAiReportRequest(BaseModel):
    issue_ids: list[int] = Field(..., min_length=1, max_length=100)
    group_similar: bool = True
    include_breadcrumbs: bool = True
    include_notes: bool = True


class IssueAiReportResponse(BaseModel):
    markdown: str
    issues_count: int
    clusters_count: int
    total_events: int
    char_count: int
    approx_tokens: int
    filename: str


class IssueNoteCreateRequest(BaseModel):
    body: str = Field(..., min_length=1, max_length=4000)


class IssueNoteResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    issue_id: int
    author_id: int | None
    author_username: str
    body: str
    created_at: datetime


class InstanceSettingsResponse(BaseModel):
    instance_name: str
    version: str
    public_url: str
    org_name: str
    contact_email: str
    repo_url: str
    default_retention_days: int
    key_reveal_hours: int
    max_event_body_bytes: int = 262_144
    default_rate_limit_rpm: int = 120
    max_events_per_issue: int = 500
    retention_interval_hours: int = 6
    custom_scrub_patterns: str = ""
    notify_enabled: bool = True
    notify_new_issue: bool = True
    notify_regression: bool = True
    notify_min_level: str = "error"
    notify_cooldown_seconds: int = 60
    allow_self_registration: bool = True
    google_oauth_enabled: bool = False
    google_client_id: str = ""
    google_client_secret_set: bool = False


class InstanceSettingsUpdateRequest(BaseModel):
    instance_name: str | None = Field(default=None, min_length=1, max_length=80)
    public_url: str | None = Field(default=None, max_length=255)
    org_name: str | None = Field(default=None, min_length=1, max_length=120)
    contact_email: str | None = Field(default=None, max_length=120)
    repo_url: str | None = Field(default=None, max_length=255)
    default_retention_days: int | None = Field(default=None, ge=1, le=365)
    key_reveal_hours: int | None = Field(default=None, ge=1, le=168)
    max_event_body_bytes: int | None = Field(default=None, ge=4096, le=2_097_152)
    default_rate_limit_rpm: int | None = Field(default=None, ge=1, le=10000)
    max_events_per_issue: int | None = Field(default=None, ge=10, le=10000)
    retention_interval_hours: int | None = Field(default=None, ge=1, le=168)
    custom_scrub_patterns: str | None = Field(default=None, max_length=4000)
    notify_enabled: bool | None = None
    notify_new_issue: bool | None = None
    notify_regression: bool | None = None
    notify_min_level: Literal["info", "warning", "error", "fatal"] | None = None
    notify_cooldown_seconds: int | None = Field(default=None, ge=0, le=3600)
    allow_self_registration: bool | None = None
    google_oauth_enabled: bool | None = None
    google_client_id: str | None = Field(default=None, max_length=255)
    google_client_secret: str | None = Field(default=None, max_length=255)

    @field_validator("public_url", "repo_url")
    @classmethod
    def _check_urls(cls, value: str | None) -> str | None:
        return _validate_optional_http_url(value)

    @field_validator("contact_email")
    @classmethod
    def _check_email(cls, value: str | None) -> str | None:
        return _validate_optional_email(value)


class SetupStatusResponse(BaseModel):
    setup_required: bool
    version: str
    db_dialect: str


class SetupCompleteRequest(BaseModel):
    admin_username: str = Field(..., min_length=3, max_length=64)
    admin_password: str = Field(..., min_length=12, max_length=128)
    instance_name: str = Field(default="TraceBox", min_length=1, max_length=80)
    org_name: str = Field(default="TraceBox Self-Hosted", min_length=1, max_length=120)
    public_url: str | None = Field(default=None, max_length=255)
    contact_email: str | None = Field(default=None, max_length=120)

    @field_validator("public_url")
    @classmethod
    def _check_setup_url(cls, value: str | None) -> str | None:
        return _validate_optional_http_url(value)

    @field_validator("contact_email")
    @classmethod
    def _check_setup_email(cls, value: str | None) -> str | None:
        return _validate_optional_email(value)


class SystemStatusResponse(BaseModel):
    version: str
    app_env: str
    db_dialect: str
    db_size_bytes: int | None
    redis_status: str
    bootstrap_mode: str
    env_file_present: bool
    users_count: int
    projects_count: int
    issues_count: int
    events_count: int
    audit_logs_count: int


class MaintenanceResponse(BaseModel):
    purged_events: int
    purged_key_reveals: int
    purged_security_records: int
    vacuum_ran: bool


class AuditLogItem(BaseModel):
    id: int
    actor_username: str
    action: str
    entity_type: str
    entity_id: str | None
    details: dict[str, Any] | None = None
    ip_address: str | None
    created_at: datetime


class AuditLogListResponse(BaseModel):
    items: list[AuditLogItem]
    total: int


class WebhookCreateRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=80)
    url: str = Field(..., min_length=8, max_length=512)
    secret: str | None = Field(default=None, max_length=128)
    events: list[str] = Field(default_factory=lambda: ["new_issue", "regression"])


class WebhookUpdateRequest(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=80)
    url: str | None = Field(default=None, min_length=8, max_length=512)
    events: list[str] | None = None
    is_active: bool | None = None


class WebhookResponse(BaseModel):
    id: int
    project_id: int
    name: str
    url: str
    has_secret: bool
    events: list[str]
    is_active: bool
    last_status_code: int | None
    last_triggered_at: datetime | None
    created_at: datetime


class WebhookCreatedResponse(WebhookResponse):
    signing_secret: str


class WebhookTestResponse(BaseModel):
    ok: bool
    status_code: int | None
    error: str | None = None


class ProfileSummaryResponse(BaseModel):
    id: int
    username: str
    role: str
    is_active: bool
    created_at: datetime
    last_login_at: datetime | None = None
    last_login_ip: str | None = None
    session_ip: str | None = None
    session_user_agent: str | None = None
    session_jti_prefix: str | None = None
    session_issued_at: datetime | None = None
    session_expires_at: datetime | None = None
    projects_count: int = 0
    active_keys_count: int = 0
    unresolved_issues_count: int = 0
    recent_activity: list[AuditLogItem] = Field(default_factory=list)


class SanitizerTestRequest(BaseModel):
    sample: str = Field(..., min_length=1, max_length=8000)
    extra_patterns: str | None = Field(default=None, max_length=4000)


class SanitizerTestResponse(BaseModel):
    sanitized: Any
    parsed_as_json: bool
    redactions_count: int


class NotificationItem(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    project_id: int | None
    issue_id: int | None
    event_type: str
    level: str
    title: str
    body: str
    is_read: bool
    created_at: datetime


class NotificationListResponse(BaseModel):
    items: list[NotificationItem]
    unread_count: int
    total: int


class PushSubscriptionKeys(BaseModel):
    p256dh: str = Field(..., min_length=10, max_length=255)
    auth: str = Field(..., min_length=8, max_length=255)


class PushSubscribeRequest(BaseModel):
    endpoint: str = Field(..., min_length=10, max_length=2048)
    keys: PushSubscriptionKeys


class PushUnsubscribeRequest(BaseModel):
    endpoint: str = Field(..., min_length=10, max_length=2048)


class VapidPublicKeyResponse(BaseModel):
    public_key: str
    subscriptions_count: int


class PushTestResponse(BaseModel):
    sent: int
    failed: int
    in_app_created: bool = True
