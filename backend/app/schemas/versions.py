from datetime import datetime
from typing import Any, Dict, List, Literal, Optional
from urllib.parse import urlparse

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.schemas.requirements import (
    MAX_EXTERNAL_LINKS,
    CaseTraceItemOut,
    ExternalLinkItem,
    PlatformArtifactTraceItemOut,
    PlatformRenderTraceItemOut,
    RequirementChangeClassLiteral,
    RequirementCitationItem,
    RequirementEvidenceModeLiteral,
    RequirementOut,
    RequirementTypeLiteral,
    TaskTraceItemOut,
    validate_external_link_list,
)

VersionStatusLiteral = Literal["planning", "in_progress", "testing", "released", "archived"]
VersionSourceLiteral = Literal["manual", "artifactory", "upload"]


def _validate_optional_http_url(value: Optional[str]) -> Optional[str]:
    if value is None:
        return None
    cleaned = value.strip()
    if not cleaned:
        return None
    parsed = urlparse(cleaned)
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.netloc:
        raise ValueError("artifact_url must use http or https with a valid host")
    return cleaned


def _validate_target_date(value: Optional[str]) -> Optional[str]:
    if value is None:
        return None
    cleaned = value.strip()
    if not cleaned:
        return None
    if len(cleaned) != 10:
        raise ValueError("target_date must use YYYY-MM-DD format")
    try:
        datetime.strptime(cleaned, "%Y-%m-%d")
    except ValueError as exc:
        raise ValueError("target_date must use YYYY-MM-DD format") from exc
    return cleaned


class VersionCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=120)
    description: str = Field(default="", max_length=5000)
    status: VersionStatusLiteral = "planning"
    target_date: Optional[str] = None
    external_key: Optional[str] = Field(default=None, max_length=160)
    source: VersionSourceLiteral = "manual"
    artifact_url: Optional[str] = Field(default=None, max_length=2048)
    monitor_delivery_id: Optional[int] = Field(default=None, ge=1)
    requirement_links: List[ExternalLinkItem] = Field(
        default_factory=list, max_length=MAX_EXTERNAL_LINKS
    )
    defect_links: List[ExternalLinkItem] = Field(
        default_factory=list, max_length=MAX_EXTERNAL_LINKS
    )
    requirement_ids: List[int] = Field(default_factory=list)

    @field_validator("name")
    @classmethod
    def validate_name(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("name cannot be empty")
        return cleaned

    @field_validator("target_date")
    @classmethod
    def validate_target_date(cls, value: Optional[str]) -> Optional[str]:
        return _validate_target_date(value)

    @field_validator("artifact_url")
    @classmethod
    def validate_artifact_url(cls, value: Optional[str]) -> Optional[str]:
        return _validate_optional_http_url(value)

    @field_validator("external_key")
    @classmethod
    def clean_external_key(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        cleaned = value.strip()
        return cleaned or None

    @field_validator("requirement_links", "defect_links")
    @classmethod
    def check_link_limit(cls, value: List[ExternalLinkItem]) -> List[ExternalLinkItem]:
        return validate_external_link_list(value) or []

    @field_validator("requirement_ids")
    @classmethod
    def validate_requirement_ids(cls, value: List[int]) -> List[int]:
        if any(item <= 0 for item in value):
            raise ValueError("requirement_ids must contain positive integers")
        return list(dict.fromkeys(value))


class VersionUpdate(BaseModel):
    name: Optional[str] = Field(default=None, min_length=1, max_length=120)
    description: Optional[str] = Field(default=None, max_length=5000)
    status: Optional[VersionStatusLiteral] = None
    target_date: Optional[str] = None
    external_key: Optional[str] = Field(default=None, max_length=160)
    source: Optional[VersionSourceLiteral] = None
    artifact_url: Optional[str] = Field(default=None, max_length=2048)
    monitor_delivery_id: Optional[int] = Field(default=None, ge=1)
    requirement_links: Optional[List[ExternalLinkItem]] = Field(
        default=None, max_length=MAX_EXTERNAL_LINKS
    )
    defect_links: Optional[List[ExternalLinkItem]] = Field(
        default=None, max_length=MAX_EXTERNAL_LINKS
    )

    @field_validator("name")
    @classmethod
    def validate_name(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("name cannot be empty")
        return cleaned

    @field_validator("target_date")
    @classmethod
    def validate_target_date(cls, value: Optional[str]) -> Optional[str]:
        return _validate_target_date(value)

    @field_validator("artifact_url")
    @classmethod
    def validate_artifact_url(cls, value: Optional[str]) -> Optional[str]:
        return _validate_optional_http_url(value)

    @field_validator("external_key")
    @classmethod
    def clean_external_key(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        cleaned = value.strip()
        return cleaned or None

    @field_validator("requirement_links", "defect_links")
    @classmethod
    def check_link_limit(
        cls, value: Optional[List[ExternalLinkItem]]
    ) -> Optional[List[ExternalLinkItem]]:
        return validate_external_link_list(value)


class VersionBindRequirementsIn(BaseModel):
    requirement_ids: List[int] = Field(..., min_length=1)

    @field_validator("requirement_ids")
    @classmethod
    def validate_requirement_ids(cls, value: List[int]) -> List[int]:
        if any(item <= 0 for item in value):
            raise ValueError("requirement_ids must contain positive integers")
        return list(dict.fromkeys(value))


class VersionSummaryCounts(BaseModel):
    requirement_count: int = 0
    feature_count: int = 0
    bugfix_count: int = 0
    covered_requirement_count: int = 0
    task_count: int = 0
    running_task_count: int = 0
    finalized_task_count: int = 0
    active_case_count: int = 0
    p0_case_count: int = 0
    p1_case_count: int = 0
    p2_case_count: int = 0
    platform_render_count: int = 0
    platform_artifact_count: int = 0


class VersionOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    project_id: int
    name: str
    description: str = ""
    status: str = "planning"
    target_date: Optional[str] = None
    external_key: Optional[str] = None
    source: str = "manual"
    artifact_url: Optional[str] = None
    monitor_delivery_id: Optional[int] = None
    requirement_links: List[ExternalLinkItem] = Field(default_factory=list)
    defect_links: List[ExternalLinkItem] = Field(default_factory=list)
    released_at: Optional[datetime] = None
    created_at: datetime
    updated_at: datetime
    summary: VersionSummaryCounts = Field(default_factory=VersionSummaryCounts)


class VersionDeleteOut(BaseModel):
    ok: bool = True
    id: int
    unbound_requirement_count: int = 0


class VersionWorkflowOut(BaseModel):
    version: VersionOut
    requirements: List[RequirementOut] = Field(default_factory=list)
    tasks: List[TaskTraceItemOut] = Field(default_factory=list)
    cases: List[CaseTraceItemOut] = Field(default_factory=list)
    platform_renders: List[PlatformRenderTraceItemOut] = Field(default_factory=list)
    platform_artifacts: List[PlatformArtifactTraceItemOut] = Field(default_factory=list)


class BatchUpsertRequirementItemIn(BaseModel):
    external_key: str = Field(..., min_length=1, max_length=160)
    title: str = Field(..., min_length=1, max_length=200)
    description: str = Field(default="", max_length=20000)
    requirement_type: RequirementTypeLiteral = "feature"
    focus_tags: List[str] = Field(default_factory=list, max_length=30)
    change_class: Optional[RequirementChangeClassLiteral] = None
    confidence: Optional[float] = Field(default=None, ge=0.0, le=1.0)
    evidence_mode: Optional[RequirementEvidenceModeLiteral] = None
    citations: List[RequirementCitationItem] = Field(default_factory=list, max_length=50)
    gaps: List[str] = Field(default_factory=list, max_length=50)
    extra: Dict[str, Any] = Field(default_factory=dict)
    section_lineage_ids: List[str] = Field(default_factory=list, max_length=200)
    requirement_links: List[ExternalLinkItem] = Field(
        default_factory=list, max_length=MAX_EXTERNAL_LINKS
    )
    defect_links: List[ExternalLinkItem] = Field(
        default_factory=list, max_length=MAX_EXTERNAL_LINKS
    )

    @field_validator("external_key", "title")
    @classmethod
    def strip_required(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("field cannot be empty")
        return cleaned


class VersionBatchUpsertIn(BaseModel):
    skip_manual_edited: bool = True
    items: List[Dict[str, Any]] = Field(..., min_length=1, max_length=200)


class BatchUpsertItemResultOut(BaseModel):
    external_key: str
    action: str  # created | updated | failed
    requirement_id: Optional[int] = None
    skipped_fields: List[str] = Field(default_factory=list)
    error: Optional[str] = None


class VersionBatchUpsertOut(BaseModel):
    version_id: int
    created_count: int = 0
    updated_count: int = 0
    failed_count: int = 0
    key_to_requirement_id: Dict[str, int] = Field(default_factory=dict)
    items: List[BatchUpsertItemResultOut] = Field(default_factory=list)
