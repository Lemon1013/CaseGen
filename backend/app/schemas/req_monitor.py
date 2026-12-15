"""Pydantic v2 schemas for the AI Requirement Monitor REST API."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field


class MonitorConfigUpdate(BaseModel):
    enabled: Optional[bool] = None
    artifactory_url: Optional[str] = Field(default=None, max_length=500)
    artifactory_repo: Optional[str] = Field(default=None, max_length=200)
    path_pattern: Optional[str] = Field(default=None, max_length=500)
    version_regex: Optional[str] = Field(default=None, max_length=200)
    artifactory_token: Optional[str] = Field(default=None, max_length=500)
    webhook_secret: Optional[str] = Field(default=None, max_length=200)
    quiet_window_minutes: Optional[int] = Field(default=None, ge=0, le=120)
    completion_marker: Optional[str] = Field(default=None, max_length=120)

    jira_url: Optional[str] = Field(default=None, max_length=500)
    jira_auth_type: Optional[Literal["pat", "basic"]] = None
    jira_email: Optional[str] = Field(default=None, max_length=200)
    jira_token: Optional[str] = Field(default=None, max_length=500)
    jira_acceptance_field: Optional[str] = Field(default=None, max_length=120)
    jira_removed_statuses: Optional[List[str]] = None

    doc_rules: Optional[Dict[str, List[str]]] = None
    revision_rules: Optional[Dict[str, Any]] = None
    noise_headings: Optional[List[str]] = None
    diff_similarity_threshold: Optional[float] = Field(default=None, ge=0.1, le=0.95)
    first_version_top_k: Optional[int] = Field(default=None, ge=1, le=50)

    low_confidence_threshold: Optional[float] = Field(default=None, ge=0.0, le=1.0)
    low_confidence_tag: Optional[str] = Field(default=None, max_length=40)
    gitlab_enabled: Optional[bool] = None
    gitlab_url: Optional[str] = Field(default=None, max_length=500)
    gitlab_project_id: Optional[str] = Field(default=None, max_length=200)
    gitlab_token: Optional[str] = Field(default=None, max_length=500)
    notify_webhook_url: Optional[str] = Field(default=None, max_length=1000)

    im_notify_enabled: Optional[bool] = None
    im_channel_id: Optional[int] = Field(default=None, ge=1)
    im_group_name_template: Optional[str] = Field(default=None, max_length=120)
    im_notify_on_manual_upload: Optional[bool] = None


class MonitorConfigOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: Optional[int] = None
    project_id: int
    enabled: bool = False
    artifactory_url: str = ""
    artifactory_repo: str = ""
    path_pattern: str = ""
    version_regex: str = r"(V?\d+\.\d+\.\d+)"
    has_artifactory_token: bool = False
    has_webhook_secret: bool = False
    quiet_window_minutes: int = 5
    completion_marker: str = ""
    last_poll_cursor: Optional[str] = None
    last_polled_at: Optional[datetime] = None

    jira_url: str = ""
    jira_auth_type: str = "pat"
    jira_email: str = ""
    has_jira_token: bool = False
    jira_acceptance_field: str = ""
    jira_removed_statuses: List[str] = Field(default_factory=list)

    doc_rules: Dict[str, List[str]] = Field(default_factory=dict)
    revision_rules: Dict[str, Any] = Field(default_factory=dict)
    noise_headings: List[str] = Field(default_factory=list)
    diff_similarity_threshold: float = 0.45
    first_version_top_k: int = 10

    low_confidence_threshold: float = 0.6
    low_confidence_tag: str = "AI待确认"
    gitlab_enabled: bool = False
    gitlab_url: str = ""
    gitlab_project_id: str = ""
    has_gitlab_token: bool = False
    notify_webhook_url: str = ""
    im_notify_enabled: bool = False
    im_channel_id: Optional[int] = None
    im_group_name_template: str = "[{project_name}] {version} 需求分析群"
    im_notify_on_manual_upload: bool = False
    webhook_endpoint: str = "/api/req-monitor/webhook/artifactory"


class MonitorConfigTestIn(BaseModel):
    target: Literal["artifactory", "jira", "notify"]


class MonitorConfigTestOut(BaseModel):
    ok: bool
    message: str


class MonitorDeliveryOut(BaseModel):
    id: int
    project_id: int
    config_id: Optional[int] = None
    version: str
    trigger_source: str
    archive_filename: str = ""
    sha256: str = ""
    status: str
    failed_stage: Optional[str] = None
    error_message: Optional[str] = None
    stabilize_until: Optional[datetime] = None
    base_delivery_id: Optional[int] = None
    base_version: Optional[str] = None
    platform_version_id: Optional[int] = None
    evidence_mode: str = "fulltext"
    skip_jira: bool = False
    use_llm: bool = True
    stage_metrics: Dict[str, int] = Field(default_factory=dict)
    parse_logs: List[str] = Field(default_factory=list)
    summary_counts: Dict[str, int] = Field(default_factory=dict)
    created_at: datetime
    updated_at: datetime


class MonitorRetryIn(BaseModel):
    from_stage: Optional[str] = None
    use_llm: Optional[bool] = None


class MonitorBaseSwitchIn(BaseModel):
    base_delivery_id: Optional[int] = Field(default=None, ge=1)
    rerun: bool = True


class MonitorDocumentOut(BaseModel):
    id: int
    delivery_id: int
    doc_identity: str
    filename: str
    doc_type: str
    diff_status: str
    sha256: str = ""
    has_markdown: bool = False
    has_preview: bool = False
    section_count: int = 0
    revision_rows: List[Dict[str, Any]] = Field(default_factory=list)
    added_revisions: List[Dict[str, Any]] = Field(default_factory=list)
    audit_warnings: List[str] = Field(default_factory=list)
    created_at: datetime


class MonitorSectionOut(BaseModel):
    id: int
    document_id: int
    section_lineage_id: str
    heading_path: str
    numbering: str = ""
    title_norm: str = ""
    level: int = 1
    sort_order: int = 0
    content_md: str = ""
    content_hash: str = ""
    page_start: Optional[int] = None
    page_end: Optional[int] = None


class MonitorDocumentMarkdownOut(BaseModel):
    document: MonitorDocumentOut
    markdown: str = ""
    sections: List[MonitorSectionOut] = Field(default_factory=list)


class MonitorChangeUnitOut(BaseModel):
    id: int
    delivery_id: int
    document_id: Optional[int] = None
    doc_identity: str
    doc_type: str
    section_lineage_id: str
    heading_path: str
    change_type: str
    old_text: str = ""
    new_text: str = ""
    diff_text: str = ""
    pages: List[int] = Field(default_factory=list)
    substantive: bool = True
    is_unclaimed: bool = False
    ignored: bool = False
    claimed_jira_keys: List[str] = Field(default_factory=list)


class MonitorDiffOut(BaseModel):
    delivery_id: int
    version: str
    base_delivery_id: Optional[int] = None
    base_version: Optional[str] = None
    evidence_mode: str = "diff"
    documents: List[MonitorDocumentOut] = Field(default_factory=list)
    change_units: List[MonitorChangeUnitOut] = Field(default_factory=list)


class MonitorSnapshotOut(BaseModel):
    id: int
    delivery_id: int
    jira_key: str
    issuetype: str
    requirement_type: str
    title: str
    summary: Dict[str, Any] = Field(default_factory=dict)
    confidence: float
    evidence_mode: str
    change_class: str
    platform_req_id: Optional[int] = None
    sync_status: str
    error_message: Optional[str] = None
    matched_change_unit_ids: List[int] = Field(default_factory=list)
    linked_section_ids: List[int] = Field(default_factory=list)
    linked_section_lineages: List[str] = Field(default_factory=list)
    updated_at: datetime


class UpdateSnapshotSectionsIn(BaseModel):
    section_ids: List[int] = Field(default_factory=list)


class CreateReqFromUnclaimedIn(BaseModel):
    title: str = Field(..., min_length=1, max_length=200)
    requirement_type: Literal["feature", "bugfix"] = "feature"
    external_key: Optional[str] = Field(default=None, max_length=160)


class IgnoreUnclaimedIn(BaseModel):
    ignored: bool = True


class VersionMonitorOverviewOut(BaseModel):
    platform_version_id: int
    delivery: Optional[MonitorDeliveryOut] = None
    documents: List[MonitorDocumentOut] = Field(default_factory=list)
    snapshots: List[MonitorSnapshotOut] = Field(default_factory=list)
    unclaimed_changes: List[MonitorChangeUnitOut] = Field(default_factory=list)
