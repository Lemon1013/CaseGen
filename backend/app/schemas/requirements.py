from datetime import datetime
from typing import Any, Dict, List, Literal, Optional
from urllib.parse import urlparse

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

RequirementTypeLiteral = Literal["feature", "bugfix"]
RequirementStatusLiteral = Literal["active", "archived"]
RequirementChangeClassLiteral = Literal[
    "first_import",
    "added",
    "modified",
    "continued",
    "continued_doc_changed",
    "removed",
]
RequirementEvidenceModeLiteral = Literal["diff", "fulltext", "jira_only"]

MAX_EXTERNAL_LINKS = 20


class RequirementCitationItem(BaseModel):
    doc: str = Field(default="", max_length=255)
    heading_path: str = Field(default="", max_length=500)
    pages: List[int] = Field(default_factory=list)
    doc_id: Optional[int] = None
    section_lineage_id: Optional[str] = Field(default=None, max_length=120)
    preview_url: Optional[str] = Field(default=None, max_length=2048)

    @field_validator("preview_url")
    @classmethod
    def validate_preview_url(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        cleaned = value.strip()
        if not cleaned:
            return None
        if cleaned.startswith("/"):
            return cleaned
        parsed = urlparse(cleaned)
        if parsed.scheme.lower() not in {"http", "https"} or not parsed.netloc:
            raise ValueError("preview_url must be a relative path or http/https URL")
        return cleaned


class ExternalLinkItem(BaseModel):
    label: str = Field(default="", max_length=120)
    url: str = Field(..., min_length=1, max_length=2048)

    @field_validator("url")
    @classmethod
    def validate_url(cls, value: str) -> str:
        cleaned = value.strip()
        parsed = urlparse(cleaned)
        if parsed.scheme.lower() not in {"http", "https"} or not parsed.netloc:
            raise ValueError("URL must use http or https with a valid host")
        return cleaned

    @model_validator(mode="after")
    def populate_default_label(self) -> "ExternalLinkItem":
        cleaned_label = (self.label or "").strip()
        if cleaned_label:
            self.label = cleaned_label[:120]
            return self
        parsed = urlparse(self.url)
        tail_segments = [seg for seg in (parsed.path or "").split("/") if seg]
        if tail_segments:
            derived = f"{parsed.netloc}/{tail_segments[-1]}"
        else:
            derived = parsed.netloc
        self.label = derived[:120]
        return self


def validate_external_link_list(
    value: Optional[List[ExternalLinkItem]],
) -> Optional[List[ExternalLinkItem]]:
    if value is None:
        return None
    if len(value) > MAX_EXTERNAL_LINKS:
        raise ValueError(f"At most {MAX_EXTERNAL_LINKS} links are allowed")
    return value


class RequirementJiraContent(BaseModel):
    jira_key: str = Field(default="", max_length=160)
    summary: str = Field(default="", max_length=500)
    description: str = Field(default="")
    acceptance_criteria: str = Field(default="")
    issuetype: str = Field(default="", max_length=80)
    status: str = Field(default="", max_length=80)
    remark: str = Field(default="", max_length=1000)
    updated_at: Optional[str] = Field(default=None, max_length=64)


class RequirementDiffItem(BaseModel):
    doc: str = Field(default="", max_length=255)
    doc_type: str = Field(default="", max_length=40)
    heading_path: str = Field(default="", max_length=500)
    change_type: str = Field(default="", max_length=40)
    content_snippet: str = Field(default="")
    diff_text: str = Field(default="")
    pages: List[int] = Field(default_factory=list)
    doc_id: Optional[int] = None
    section_lineage_id: Optional[str] = Field(default=None, max_length=120)
    change_unit_id: Optional[int] = None


class RequirementKbItem(BaseModel):
    title: str = Field(default="", max_length=300)
    source_name: str = Field(default="", max_length=200)
    snippet: str = Field(default="")
    score: Optional[float] = None
    path: str = Field(default="", max_length=500)


class RequirementSourceBlocks(BaseModel):
    jira_content: Optional[RequirementJiraContent] = None
    diff_items: List[RequirementDiffItem] = Field(default_factory=list)
    kb_items: List[RequirementKbItem] = Field(default_factory=list)
    user_supplement: str = Field(default="")
    user_supplement_updated_at: Optional[str] = Field(default=None, max_length=64)
    summary_stale: bool = False


class RequirementWorkflowSummary(BaseModel):
    task_count: int = 0
    running_task_count: int = 0
    latest_task_id: Optional[int] = None
    latest_task_status: Optional[str] = None
    latest_review_score: Optional[int] = None
    active_case_count: int = 0
    archived_case_count: int = 0
    platform_render_count: int = 0
    platform_artifact_count: int = 0
    stage: str = "requirement"


class RequirementCreate(BaseModel):
    project_id: Optional[int] = Field(default=None, ge=1)
    title: str = Field(..., min_length=1, max_length=200)
    description: str
    focus_tags: List[str] = Field(default_factory=list)
    # Original requirement-document filename when the requirement content was
    # filled from an uploaded file; the file itself is archived by the
    # import-doc endpoint and never becomes a Document row.
    source_filename: Optional[str] = Field(default=None, max_length=255)
    version_id: Optional[int] = Field(default=None, ge=1)
    external_key: Optional[str] = Field(default=None, max_length=160)
    requirement_type: RequirementTypeLiteral = "feature"
    change_class: Optional[RequirementChangeClassLiteral] = None
    confidence: Optional[float] = Field(default=None, ge=0.0, le=1.0)
    evidence_mode: Optional[RequirementEvidenceModeLiteral] = None
    citations: List[RequirementCitationItem] = Field(default_factory=list, max_length=50)
    gaps: List[str] = Field(default_factory=list, max_length=50)
    extra: Dict[str, Any] = Field(default_factory=dict)
    user_supplement: Optional[str] = Field(default=None, max_length=20000)
    source_blocks: Optional[RequirementSourceBlocks] = None
    requirement_links: List[ExternalLinkItem] = Field(default_factory=list, max_length=MAX_EXTERNAL_LINKS)
    defect_links: List[ExternalLinkItem] = Field(default_factory=list, max_length=MAX_EXTERNAL_LINKS)

    @field_validator("requirement_links", "defect_links")
    @classmethod
    def check_link_limit(cls, value: List[ExternalLinkItem]) -> List[ExternalLinkItem]:
        return validate_external_link_list(value) or []


class RequirementUpdate(BaseModel):
    title: Optional[str] = Field(default=None, max_length=200)
    description: Optional[str] = Field(default=None, max_length=20000)
    focus_tags: Optional[List[str]] = Field(default=None, max_length=30)
    version_id: Optional[int] = Field(default=None, ge=1)
    external_key: Optional[str] = Field(default=None, max_length=160)
    requirement_type: Optional[RequirementTypeLiteral] = None
    change_class: Optional[RequirementChangeClassLiteral] = None
    confidence: Optional[float] = Field(default=None, ge=0.0, le=1.0)
    evidence_mode: Optional[RequirementEvidenceModeLiteral] = None
    citations: Optional[List[RequirementCitationItem]] = Field(default=None, max_length=50)
    gaps: Optional[List[str]] = Field(default=None, max_length=50)
    extra: Optional[Dict[str, Any]] = None
    user_supplement: Optional[str] = Field(default=None, max_length=20000)
    source_blocks: Optional[RequirementSourceBlocks] = None
    clear_manual_lock: bool = False
    requirement_links: Optional[List[ExternalLinkItem]] = Field(default=None, max_length=MAX_EXTERNAL_LINKS)
    defect_links: Optional[List[ExternalLinkItem]] = Field(default=None, max_length=MAX_EXTERNAL_LINKS)
    status: Optional[RequirementStatusLiteral] = None

    @field_validator("requirement_links", "defect_links")
    @classmethod
    def check_link_limit(
        cls, value: Optional[List[ExternalLinkItem]]
    ) -> Optional[List[ExternalLinkItem]]:
        return validate_external_link_list(value)


class RequirementOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    project_id: Optional[int] = None
    version_id: Optional[int] = None
    version_name: Optional[str] = None
    external_key: Optional[str] = None
    title: str
    description: str
    focus_tags: List[str] = Field(default_factory=list)
    source_filename: Optional[str] = None
    requirement_type: str = "feature"
    status: str = "active"
    change_class: Optional[str] = None
    confidence: Optional[float] = None
    evidence_mode: Optional[str] = None
    citations: List[RequirementCitationItem] = Field(default_factory=list)
    gaps: List[str] = Field(default_factory=list)
    manual_edited_fields: List[str] = Field(default_factory=list)
    extra: Dict[str, Any] = Field(default_factory=dict)
    source_blocks: RequirementSourceBlocks = Field(default_factory=RequirementSourceBlocks)
    requirement_links: List[ExternalLinkItem] = Field(default_factory=list)
    defect_links: List[ExternalLinkItem] = Field(default_factory=list)
    archived_at: Optional[datetime] = None
    created_at: datetime
    updated_at: datetime
    workflow_summary: Optional[RequirementWorkflowSummary] = None


class TaskTraceItemOut(BaseModel):
    id: int
    requirement_id: int
    status: str
    latest_draft_version: Optional[int] = None
    latest_review_score: Optional[int] = None
    latest_review_verdict: Optional[str] = None
    finalized_draft_id: Optional[int] = None
    finalized_at: Optional[datetime] = None
    created_at: datetime
    updated_at: datetime


class CaseTraceItemOut(BaseModel):
    id: int
    requirement_id: int
    case_key: str
    title: str
    priority: str = "P1"
    status: str = "active"
    source_type: str = "pipeline"
    source_task_id: Optional[int] = None
    updated_at: datetime


class PlatformArtifactTraceItemOut(BaseModel):
    id: int
    run_id: int
    kind: str
    filename: str
    media_type: str = "text/plain"
    content_hash: str = ""
    created_at: datetime


class PlatformRenderTraceItemOut(BaseModel):
    id: int
    wiki_space_id: int
    platform_id: int
    platform_name: str = ""
    variant_id: int
    variant_name: str = ""
    status: str
    matched_case_ids: List[int] = Field(default_factory=list)
    artifact_count: int = 0
    created_at: datetime
    updated_at: datetime


class RequirementWorkflowOut(BaseModel):
    requirement: RequirementOut
    summary: RequirementWorkflowSummary
    tasks: List[TaskTraceItemOut] = Field(default_factory=list)
    cases: List[CaseTraceItemOut] = Field(default_factory=list)
    platform_renders: List[PlatformRenderTraceItemOut] = Field(default_factory=list)
    platform_artifacts: List[PlatformArtifactTraceItemOut] = Field(default_factory=list)


class RequirementTimelineItemOut(BaseModel):
    requirement_id: int
    version_id: Optional[int] = None
    version_name: Optional[str] = None
    title: str
    requirement_type: str = "feature"
    status: str = "active"
    change_class: Optional[str] = None
    confidence: Optional[float] = None
    evidence_mode: Optional[str] = None
    task_count: int = 0
    active_case_count: int = 0
    created_at: datetime
    updated_at: datetime


class RequirementTimelineOut(BaseModel):
    requirement_id: int
    external_key: Optional[str] = None
    baseline_status: Optional[str] = None
    items: List[RequirementTimelineItemOut] = Field(default_factory=list)


class RequirementDocImportOut(BaseModel):
    """Parsed requirement document returned by POST /api/requirements/import-doc."""

    title: str
    text: str
    char_count: int
    stored_path: str
    sha256: str
