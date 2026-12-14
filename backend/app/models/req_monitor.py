"""SQLModel entities for the AI Requirement Monitor module."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Optional

from sqlalchemy import Index, UniqueConstraint
from sqlmodel import Field, SQLModel


def _utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


class MonitorConfig(SQLModel, table=True):
    __tablename__ = "monitor_configs"

    id: Optional[int] = Field(default=None, primary_key=True)
    project_id: int = Field(foreign_key="projects.id", unique=True, index=True)
    enabled: bool = Field(default=False, index=True)
    artifactory_url: str = Field(default="")
    artifactory_repo: str = Field(default="")
    path_pattern: str = Field(default="")
    version_regex: str = Field(default=r"(V?\d+\.\d+\.\d+)")
    artifactory_token: str = Field(default="")
    webhook_secret: str = Field(default="")
    quiet_window_minutes: int = Field(default=5)
    completion_marker: str = Field(default="")
    last_poll_cursor: Optional[str] = Field(default=None)
    last_polled_at: Optional[datetime] = Field(default=None)

    jira_url: str = Field(default="")
    jira_auth_type: str = Field(default="pat")
    jira_email: str = Field(default="")
    jira_token: str = Field(default="")
    jira_acceptance_field: str = Field(default="")
    jira_removed_statuses_json: str = Field(default='["Won\'t Do", "Rejected"]')

    doc_rules_json: str = Field(default="{}")
    revision_rules_json: str = Field(default="{}")
    noise_headings_json: str = Field(default='["目录", "修订记录", "变更记录", "版本历史"]')
    diff_similarity_threshold: float = Field(default=0.45)
    first_version_top_k: int = Field(default=10)

    low_confidence_threshold: float = Field(default=0.6)
    low_confidence_tag: str = Field(default="AI待确认")
    gitlab_enabled: bool = Field(default=False)
    gitlab_url: str = Field(default="")
    gitlab_project_id: str = Field(default="")
    gitlab_token: str = Field(default="")
    notify_webhook_url: str = Field(default="")
    im_notify_enabled: bool = Field(default=False)
    im_channel_id: Optional[int] = Field(default=None, index=True)
    im_group_name_template: str = Field(default="[{project_name}] {version} 需求分析群")
    im_notify_on_manual_upload: bool = Field(default=False)

    created_at: datetime = Field(default_factory=_utcnow)
    updated_at: datetime = Field(default_factory=_utcnow, sa_column_kwargs={"onupdate": _utcnow})


class MonitorDelivery(SQLModel, table=True):
    __tablename__ = "monitor_deliveries"

    id: Optional[int] = Field(default=None, primary_key=True)
    project_id: int = Field(foreign_key="projects.id", index=True)
    config_id: Optional[int] = Field(default=None, foreign_key="monitor_configs.id", index=True)
    version: str = Field(index=True)
    trigger_source: str = Field(default="manual_upload", index=True)
    archive_filename: str = Field(default="")
    archive_key: str = Field(default="")
    sha256: str = Field(default="")
    status: str = Field(default="DETECTED", index=True)
    failed_stage: Optional[str] = Field(default=None)
    error_message: Optional[str] = Field(default=None)
    stabilize_until: Optional[datetime] = Field(default=None)
    base_delivery_id: Optional[int] = Field(default=None, index=True)
    platform_version_id: Optional[int] = Field(default=None, foreign_key="delivery_versions.id", index=True)
    evidence_mode: str = Field(default="fulltext")
    skip_jira: bool = Field(default=False)
    use_llm: bool = Field(default=True)
    stage_metrics_json: str = Field(default="{}")
    parse_logs_json: str = Field(default="[]")
    summary_counts_json: str = Field(default="{}")
    created_at: datetime = Field(default_factory=_utcnow)
    updated_at: datetime = Field(default_factory=_utcnow, sa_column_kwargs={"onupdate": _utcnow})

    __table_args__ = (
        UniqueConstraint("project_id", "version", name="uq_monitor_deliveries_project_version"),
        Index("ix_monitor_deliveries_project_status", "project_id", "status"),
    )


class MonitorDocument(SQLModel, table=True):
    __tablename__ = "monitor_documents"

    id: Optional[int] = Field(default=None, primary_key=True)
    delivery_id: int = Field(foreign_key="monitor_deliveries.id", index=True)
    doc_identity: str = Field(index=True)
    filename: str
    doc_type: str = Field(default="OTHER", index=True)
    diff_status: str = Field(default="ADDED", index=True)
    sha256: str = Field(default="")
    raw_key: str = Field(default="")
    md_key: str = Field(default="")
    preview_key: str = Field(default="")
    revision_rows_json: str = Field(default="[]")
    added_revisions_json: str = Field(default="[]")
    audit_warnings_json: str = Field(default="[]")
    created_at: datetime = Field(default_factory=_utcnow)


class MonitorDocSection(SQLModel, table=True):
    __tablename__ = "monitor_doc_sections"

    id: Optional[int] = Field(default=None, primary_key=True)
    delivery_id: int = Field(foreign_key="monitor_deliveries.id", index=True)
    document_id: int = Field(foreign_key="monitor_documents.id", index=True)
    section_lineage_id: str = Field(index=True)
    heading_path: str
    numbering: str = Field(default="")
    title_norm: str = Field(default="", index=True)
    level: int = Field(default=1)
    sort_order: int = Field(default=0)
    content_md: str = Field(default="")
    content_hash: str = Field(default="", index=True)
    page_start: Optional[int] = Field(default=None)
    page_end: Optional[int] = Field(default=None)
    created_at: datetime = Field(default_factory=_utcnow)


class MonitorChangeUnit(SQLModel, table=True):
    __tablename__ = "monitor_change_units"

    id: Optional[int] = Field(default=None, primary_key=True)
    delivery_id: int = Field(foreign_key="monitor_deliveries.id", index=True)
    document_id: Optional[int] = Field(default=None, foreign_key="monitor_documents.id", index=True)
    doc_identity: str = Field(default="")
    doc_type: str = Field(default="REQUIREMENT", index=True)
    section_lineage_id: str = Field(index=True)
    heading_path: str = Field(default="")
    change_type: str = Field(default="MODIFIED", index=True)
    old_section_id: Optional[int] = Field(default=None)
    new_section_id: Optional[int] = Field(default=None)
    old_text: str = Field(default="")
    new_text: str = Field(default="")
    diff_text: str = Field(default="")
    pages_json: str = Field(default="[]")
    substantive: bool = Field(default=True, index=True)
    is_unclaimed: bool = Field(default=False, index=True)
    ignored: bool = Field(default=False)
    created_at: datetime = Field(default_factory=_utcnow)


class MonitorManifestItem(SQLModel, table=True):
    __tablename__ = "monitor_manifest_items"

    id: Optional[int] = Field(default=None, primary_key=True)
    delivery_id: int = Field(foreign_key="monitor_deliveries.id", index=True)
    row_no: int = Field(default=0)
    jira_key: str = Field(index=True)
    remark: str = Field(default="")
    issuetype: str = Field(default="")
    jira_snapshot_json: str = Field(default="{}")
    created_at: datetime = Field(default_factory=_utcnow)


class MonitorReqSnapshot(SQLModel, table=True):
    __tablename__ = "monitor_req_snapshots"

    id: Optional[int] = Field(default=None, primary_key=True)
    delivery_id: int = Field(foreign_key="monitor_deliveries.id", index=True)
    project_id: int = Field(foreign_key="projects.id", index=True)
    jira_key: str = Field(index=True)
    issuetype: str = Field(default="Story")
    requirement_type: str = Field(default="feature")
    title: str = Field(default="")
    summary_json: str = Field(default="{}")
    confidence: float = Field(default=0.5)
    evidence_mode: str = Field(default="fulltext")
    change_class: str = Field(default="first_import")
    platform_req_id: Optional[int] = Field(default=None, index=True)
    sync_status: str = Field(default="pending")
    error_message: Optional[str] = Field(default=None)
    created_at: datetime = Field(default_factory=_utcnow)
    updated_at: datetime = Field(default_factory=_utcnow, sa_column_kwargs={"onupdate": _utcnow})


class MonitorReqChangeLink(SQLModel, table=True):
    __tablename__ = "monitor_req_change_links"

    id: Optional[int] = Field(default=None, primary_key=True)
    snapshot_id: int = Field(foreign_key="monitor_req_snapshots.id", index=True)
    change_unit_id: int = Field(foreign_key="monitor_change_units.id", index=True)
    relation: str = Field(default="RELATED")
    score: float = Field(default=0.0)
    reason: str = Field(default="")


class MonitorReqSectionLink(SQLModel, table=True):
    __tablename__ = "monitor_req_section_links"

    id: Optional[int] = Field(default=None, primary_key=True)
    snapshot_id: int = Field(foreign_key="monitor_req_snapshots.id", index=True)
    section_id: int = Field(foreign_key="monitor_doc_sections.id", index=True)
    section_lineage_id: str = Field(default="", index=True)
    role: str = Field(default="PRIMARY")
    is_manual: bool = Field(default=False)
