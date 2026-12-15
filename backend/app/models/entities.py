import uuid
from datetime import datetime, timezone
from typing import Optional

from sqlalchemy import Column, ForeignKey, Index, Integer, Text, UniqueConstraint, text
from sqlmodel import Field, SQLModel

from app.models.external_wiki import ProjectExternalWiki, ProjectKnowledgeSource


def _utcnow() -> datetime:
    # Naive UTC so SQLite round-trips stay comparable without tzinfo.
    return datetime.now(timezone.utc).replace(tzinfo=None)


class ModelConfig(SQLModel, table=True):
    __tablename__ = "models"

    id: Optional[int] = Field(default=None, primary_key=True)
    name: str
    base_url: str
    api_key: str
    model_name: str
    protocol: str = Field(default="chat_completions")
    is_default: bool = False
    created_at: datetime = Field(default_factory=_utcnow)
    updated_at: datetime = Field(default_factory=_utcnow, sa_column_kwargs={"onupdate": _utcnow})

    __table_args__ = (
        # Only one model may be marked as the runtime default.  SQLite's
        # partial unique index still permits any number of non-default models.
        Index(
            "uq_models_single_default",
            "is_default",
            unique=True,
            sqlite_where=text("is_default = 1"),
        ),
    )


class PromptTemplate(SQLModel, table=True):
    __tablename__ = "prompt_templates"

    id: Optional[int] = Field(default=None, primary_key=True)
    name: str
    type: str
    content: str
    version: int = 1
    is_active: bool = True
    owner_user_id: Optional[int] = Field(default=None, index=True)
    visibility: str = Field(
        default="system",
        index=True,
        sa_column_kwargs={"server_default": "system"},
    )  # "system" | "shared" | "private"
    # Applicable scenario category for `generate` prompts: "functional" | "non_functional".
    # Engine prompt types leave this as None.
    category: Optional[str] = Field(default=None, index=True)
    created_at: datetime = Field(default_factory=_utcnow)
    updated_at: datetime = Field(default_factory=_utcnow, sa_column_kwargs={"onupdate": _utcnow})


class Project(SQLModel, table=True):
    __tablename__ = "projects"

    id: Optional[int] = Field(default=None, primary_key=True)
    name: str
    slug: str = Field(index=True, unique=True)
    description: str = ""
    status: str = Field(default="active", index=True)
    # When false, ordinary users cannot select this project in the UI and the
    # middleware rejects any project-scoped request that targets it (404).
    # Administrators always see every project.  Defaults to visible so an
    # upgrade never hides existing data.
    is_public: bool = Field(default=True, index=True)
    default_wiki_space_id: Optional[int] = Field(default=None, index=True)
    dsh_workspace_id: Optional[str] = None
    workspace_dir: str = ""
    created_at: datetime = Field(default_factory=_utcnow)
    updated_at: datetime = Field(default_factory=_utcnow, sa_column_kwargs={"onupdate": _utcnow})


class WikiSpace(SQLModel, table=True):
    """Shared or project-scoped Wiki namespace."""

    __tablename__ = "wiki_spaces"

    id: Optional[int] = Field(default=None, primary_key=True)
    name: str
    slug: str = Field(index=True, unique=True)
    description: str = ""
    status: str = Field(default="active", index=True)
    scope: str = Field(default="project", index=True)
    project_id: Optional[int] = Field(default=None, foreign_key="projects.id", index=True)
    namespace: Optional[str] = Field(default=None, index=True)
    created_at: datetime = Field(default_factory=_utcnow)
    updated_at: datetime = Field(default_factory=_utcnow, sa_column_kwargs={"onupdate": _utcnow})

    __table_args__ = (
        Index("ix_wiki_spaces_status_updated", "status", "updated_at"),
        Index("uq_wiki_spaces_shared_namespace", "namespace", unique=True, sqlite_where=text("scope = 'shared'")),
    )


class ProjectWikiBinding(SQLModel, table=True):
    __tablename__ = "project_wiki_bindings"

    id: Optional[int] = Field(default=None, primary_key=True)
    project_id: int = Field(foreign_key="projects.id", index=True)
    wiki_space_id: int = Field(foreign_key="wiki_spaces.id", index=True)
    priority: int = 100
    enabled: bool = True
    created_at: datetime = Field(default_factory=_utcnow)

    __table_args__ = (
        UniqueConstraint("project_id", "wiki_space_id", name="uq_project_wiki_binding"),
    )


class Document(SQLModel, table=True):
    __tablename__ = "documents"

    id: Optional[int] = Field(default=None, primary_key=True)
    filename: str
    stored_path: str
    content_type: str
    sha256: str
    status: str
    # Nullable for legacy fixtures; services resolve it to the default space.
    space_id: Optional[int] = Field(default=None, foreign_key="wiki_spaces.id", index=True)
    char_count: int = 0
    error_message: Optional[str] = None
    created_at: datetime = Field(default_factory=_utcnow)
    updated_at: datetime = Field(default_factory=_utcnow, sa_column_kwargs={"onupdate": _utcnow})


class IngestJob(SQLModel, table=True):
    __tablename__ = "ingest_jobs"

    id: Optional[int] = Field(default=None, primary_key=True)
    document_id: int = Field(index=True)
    space_id: Optional[int] = Field(default=None, foreign_key="wiki_spaces.id", index=True)
    status: str
    # Wiki 2.0 uses stage for the durable, user-visible pipeline phase while
    # status remains for compatibility with the original ingest API.
    stage: str = Field(default="queued", index=True)
    progress: int = Field(default=0)
    plan_json: str = "{}"
    model_ref: Optional[str] = None
    prompt_version_ref: Optional[str] = None
    cancel_requested: bool = False
    step_log_json: str = "[]"
    error_message: Optional[str] = None
    created_at: datetime = Field(default_factory=_utcnow)
    updated_at: datetime = Field(default_factory=_utcnow, sa_column_kwargs={"onupdate": _utcnow})


class WikiPageRow(SQLModel, table=True):
    __tablename__ = "wiki_pages"

    id: Optional[int] = Field(default=None, primary_key=True)
    path: str
    title: str
    page_type: str
    source_document_id: Optional[int] = None
    space_id: Optional[int] = Field(default=None, foreign_key="wiki_spaces.id", index=True)
    tags_json: str = "[]"
    # Optional during the migration window because the old synchronous
    # ingest path still creates rows without a page_key.
    page_key: Optional[str] = None
    domain: Optional[str] = Field(default=None, index=True)
    status: str = Field(default="published", index=True)
    revision: int = 1
    aliases_json: str = "[]"
    content_hash: Optional[str] = None
    canonical_topic: Optional[str] = Field(default=None, index=True)
    assertion_summary: Optional[str] = None
    created_at: datetime = Field(default_factory=_utcnow)
    updated_at: datetime = Field(default_factory=_utcnow, sa_column_kwargs={"onupdate": _utcnow})

    __table_args__ = (
        # SQLite permits multiple NULL values in a unique index.  The partial
        # predicate makes the migration contract explicit and leaves legacy
        # rows insertable until the migration backfills their keys.
        Index(
            "uq_wiki_pages_page_key_not_null",
            "page_key",
            unique=False,
        ),
        Index(
            "uq_wiki_pages_space_page_key",
            "space_id",
            "page_key",
            unique=True,
            sqlite_where=text("page_key IS NOT NULL"),
        ),
        Index("ix_wiki_pages_space_status", "space_id", "status"),
        Index("ix_wiki_pages_space_document", "space_id", "source_document_id"),
    )


class WikiPageSource(SQLModel, table=True):
    """Traceable many-to-many link between a Wiki page and a source document."""

    __tablename__ = "wiki_page_sources"

    id: Optional[int] = Field(default=None, primary_key=True)
    page_id: int = Field(foreign_key="wiki_pages.id", index=True)
    document_id: int = Field(foreign_key="documents.id", index=True)
    # JSON arrays keep the evidence contract compatible with the existing
    # source chunk and clause representations without coupling Task 2 to a
    # future normalized anchor table.
    chunk_ids_json: str = "[]"
    clauses_json: str = "[]"
    created_at: datetime = Field(default_factory=_utcnow)
    updated_at: datetime = Field(default_factory=_utcnow, sa_column_kwargs={"onupdate": _utcnow})

    __table_args__ = (
        UniqueConstraint(
            "page_id",
            "document_id",
            name="uq_wiki_page_sources_page_document",
        ),
        Index(
            "ix_wiki_page_sources_document_page",
            "document_id",
            "page_id",
        ),
    )


class WikiPageRevision(SQLModel, table=True):
    """Immutable Wiki page snapshot created by a future apply/review step."""

    __tablename__ = "wiki_page_revisions"

    id: Optional[int] = Field(default=None, primary_key=True)
    page_id: int = Field(foreign_key="wiki_pages.id", index=True)
    revision: int
    # Serialized frontmatter and Markdown body are intentionally stored as
    # snapshots, so a revision can be rendered even if the file changes.
    frontmatter_json: str = "{}"
    content_md: str = ""
    operation: str = "update"
    job_id: Optional[int] = Field(default=None, foreign_key="ingest_jobs.id", index=True)
    reason: str = ""
    created_at: datetime = Field(default_factory=_utcnow)

    __table_args__ = (
        UniqueConstraint(
            "page_id",
            "revision",
            name="uq_wiki_page_revisions_page_revision",
        ),
    )


class WikiReviewItem(SQLModel, table=True):
    """Auditable candidate change requiring an explicit review decision."""

    __tablename__ = "wiki_review_items"

    id: Optional[int] = Field(default=None, primary_key=True)
    page_id: Optional[int] = Field(default=None, foreign_key="wiki_pages.id", index=True)
    job_id: Optional[int] = Field(default=None, foreign_key="ingest_jobs.id", index=True)
    space_id: Optional[int] = Field(default=None, foreign_key="wiki_spaces.id", index=True)
    kind: str = "conflict"
    status: str = Field(default="pending", index=True)
    reason: str = ""
    # Candidate content is optional: some review items only describe a
    # conflict or high-risk claim and do not yet contain a full page.
    candidate_frontmatter_json: Optional[str] = None
    candidate_content_md: Optional[str] = None
    payload_json: str = "{}"
    reviewed_at: Optional[datetime] = None
    reviewed_by: Optional[str] = None
    decision_reason: Optional[str] = None
    created_at: datetime = Field(default_factory=_utcnow)
    updated_at: datetime = Field(default_factory=_utcnow, sa_column_kwargs={"onupdate": _utcnow})

    __table_args__ = (
        Index("ix_wiki_review_items_page_status", "page_id", "status"),
        Index("ix_wiki_review_items_job_status", "job_id", "status"),
        Index("ix_wiki_review_items_space_status", "space_id", "status"),
    )


class SourceChunk(SQLModel, table=True):
    """Verbatim source text slice — lossless layer for hybrid retrieve."""

    __tablename__ = "source_chunks"

    id: Optional[int] = Field(default=None, primary_key=True)
    document_id: int = Field(index=True)
    space_id: Optional[int] = Field(default=None, foreign_key="wiki_spaces.id", index=True)
    chunk_index: int = 0
    title: str = ""
    text: str = ""
    start_char: int = 0
    end_char: int = 0
    # Optional source anchors keep old rows and callers valid while allowing
    # new chunks to point back to PDF pages, headings, and parent paragraphs.
    page_start: Optional[int] = None
    page_end: Optional[int] = None
    section: str = ""
    clause_ids_json: str = "[]"
    parent_index: Optional[int] = None
    created_at: datetime = Field(default_factory=_utcnow)


class DeliveryVersion(SQLModel, table=True):
    """Project-scoped delivery version / release grouping requirements and assets."""

    __tablename__ = "delivery_versions"

    id: Optional[int] = Field(default=None, primary_key=True)
    project_id: int = Field(foreign_key="projects.id", index=True)
    name: str = Field(index=True)
    description: str = Field(default="")
    status: str = Field(default="planning", index=True)
    target_date: Optional[str] = Field(default=None)
    external_key: Optional[str] = Field(default=None, index=True)
    source: str = Field(default="manual", index=True)
    artifact_url: Optional[str] = Field(default=None)
    monitor_delivery_id: Optional[int] = Field(default=None, index=True)
    requirement_links_json: str = Field(default="[]")
    defect_links_json: str = Field(default="[]")
    released_at: Optional[datetime] = Field(default=None)
    created_at: datetime = Field(default_factory=_utcnow)
    updated_at: datetime = Field(default_factory=_utcnow, sa_column_kwargs={"onupdate": _utcnow})

    __table_args__ = (
        Index("ix_delivery_versions_project_status", "project_id", "status"),
    )


class Requirement(SQLModel, table=True):
    __tablename__ = "requirements"

    id: Optional[int] = Field(default=None, primary_key=True)
    project_id: Optional[int] = Field(default=None, foreign_key="projects.id", index=True)
    version_id: Optional[int] = Field(default=None, foreign_key="delivery_versions.id", index=True)
    external_key: Optional[str] = Field(default=None, index=True)
    title: str
    description: str
    focus_tags_json: str = "[]"
    # Original requirement-document filename when the requirement was filled
    # from an uploaded file.  The raw file is archived under raw/sources/, but
    # it is not a Document row and never enters Wiki ingestion.
    source_filename: Optional[str] = None
    requirement_type: str = Field(default="feature", index=True)
    status: str = Field(default="active", index=True)
    change_class: Optional[str] = Field(default=None, index=True)
    confidence: Optional[float] = Field(default=None)
    evidence_mode: Optional[str] = Field(default=None)
    citations_json: str = Field(default="[]")
    gaps_json: str = Field(default="[]")
    manual_edited_fields_json: str = Field(default="[]")
    extra_json: str = Field(default="{}")
    source_blocks_json: str = Field(default="{}")
    requirement_links_json: str = Field(default="[]")
    defect_links_json: str = Field(default="[]")
    archived_at: Optional[datetime] = Field(default=None)
    created_at: datetime = Field(default_factory=_utcnow)
    updated_at: datetime = Field(default_factory=_utcnow, sa_column_kwargs={"onupdate": _utcnow})

    __table_args__ = (
        Index("ix_requirements_project_version", "project_id", "version_id"),
        Index("ix_requirements_project_status", "project_id", "status"),
    )


class ServiceToken(SQLModel, table=True):
    """Project-scoped service account token for automated integrations (e.g. req_monitor)."""

    __tablename__ = "service_tokens"

    id: Optional[int] = Field(default=None, primary_key=True)
    project_id: int = Field(foreign_key="projects.id", index=True)
    name: str
    token_prefix: str = Field(index=True)
    token_hash: str = Field(unique=True, index=True)
    scopes_json: str = Field(default='["req_monitor"]')
    is_active: bool = Field(default=True, index=True)
    expires_at: Optional[datetime] = Field(default=None)
    last_used_at: Optional[datetime] = Field(default=None)
    created_by: Optional[int] = Field(default=None, foreign_key="users.id")
    created_at: datetime = Field(default_factory=_utcnow)
    updated_at: datetime = Field(default_factory=_utcnow, sa_column_kwargs={"onupdate": _utcnow})

    __table_args__ = (
        Index("ix_service_tokens_project_active", "project_id", "is_active"),
    )


class RequirementBaseline(SQLModel, table=True):
    """Cross-version baseline master record keyed by (project_id, jira_key)."""

    __tablename__ = "requirement_baselines"

    id: Optional[int] = Field(default=None, primary_key=True)
    project_id: int = Field(foreign_key="projects.id", index=True)
    jira_key: str = Field(index=True)
    latest_requirement_id: Optional[int] = Field(default=None, foreign_key="requirements.id")
    latest_version_id: Optional[int] = Field(default=None, foreign_key="delivery_versions.id")
    section_lineage_ids_json: str = Field(default="[]")
    status: str = Field(default="active", index=True)
    created_at: datetime = Field(default_factory=_utcnow)
    updated_at: datetime = Field(default_factory=_utcnow, sa_column_kwargs={"onupdate": _utcnow})

    __table_args__ = (
        UniqueConstraint("project_id", "jira_key", name="uq_req_baselines_project_jira_key"),
    )


class GenerationTask(SQLModel, table=True):
    __tablename__ = "generation_tasks"

    id: Optional[int] = Field(default=None, primary_key=True)
    requirement_id: int
    project_id: Optional[int] = Field(default=None, foreign_key="projects.id", index=True)
    wiki_space_id: Optional[int] = Field(default=None, foreign_key="wiki_spaces.id", index=True)
    status: str
    model_id: Optional[int] = None
    review_model_id: Optional[int] = None
    prompt_template_id: Optional[int] = None
    temp_prompt_content: Optional[str] = None
    # Persisted generation strategy.  These fields deliberately live on the
    # task instead of the requirement so retries and resumed jobs use the
    # exact strategy selected when the task was created.
    generation_granularity: str = "standard"
    test_dimensions_json: str = '["positive", "negative", "boundary"]'
    error_message: Optional[str] = None
    # The exact draft selected for final import.  These fields were added
    # after the original task workflow; they remain nullable so old rows and
    # the compatibility POST /finalize contract continue to work.
    finalized_draft_id: Optional[int] = Field(default=None, foreign_key="case_drafts.id", index=True)
    finalized_at: Optional[datetime] = None
    created_by_user_id: Optional[int] = Field(default=None, index=True)
    created_by_username: Optional[str] = Field(default=None, index=True)
    created_at: datetime = Field(default_factory=_utcnow)
    updated_at: datetime = Field(default_factory=_utcnow, sa_column_kwargs={"onupdate": _utcnow})


class TaskKnowledgeDecision(SQLModel, table=True):
    __tablename__ = "task_knowledge_decisions"

    id: Optional[int] = Field(default=None, primary_key=True)
    task_id: int = Field(foreign_key="generation_tasks.id", index=True)
    checkpoint_id: int = Field(foreign_key="task_retrieval_checkpoints.id", index=True)
    checkpoint_version: int
    conflict_key: str = Field(index=True)
    selected_page_id: int = Field(foreign_key="wiki_pages.id", index=True)
    selected_revision: int
    decision_scope: str = "once"
    decided_by: Optional[str] = None
    reason: str = ""
    created_at: datetime = Field(default_factory=_utcnow)

    __table_args__ = (
        UniqueConstraint("checkpoint_id", "conflict_key", name="uq_checkpoint_knowledge_decision"),
    )


class ProjectKnowledgeDecision(SQLModel, table=True):
    __tablename__ = "project_knowledge_decisions"

    id: Optional[int] = Field(default=None, primary_key=True)
    project_id: int = Field(foreign_key="projects.id", index=True)
    conflict_key: str = Field(index=True)
    selected_page_id: int = Field(foreign_key="wiki_pages.id", index=True)
    selected_revision: int
    decided_by: Optional[str] = None
    reason: str = ""
    created_at: datetime = Field(default_factory=_utcnow)
    updated_at: datetime = Field(default_factory=_utcnow, sa_column_kwargs={"onupdate": _utcnow})

    __table_args__ = (UniqueConstraint("project_id", "conflict_key", name="uq_project_knowledge_decision"),)


class TaskReferenceCase(SQLModel, table=True):
    """Immutable prompt-only snapshot of a reference test case."""

    __tablename__ = "task_reference_cases"

    id: Optional[int] = Field(default=None, primary_key=True)
    task_id: int = Field(foreign_key="generation_tasks.id", index=True)
    source_case_id: Optional[int] = Field(default=None, index=True)
    source_case_key: Optional[str] = ""
    title_snapshot: str = ""
    content_md_snapshot: str = ""
    content_hash: str = ""
    source: str = "case_library"  # case_library | manual
    created_at: datetime = Field(default_factory=_utcnow)

    __table_args__ = (
        Index("ix_task_reference_cases_task_source", "task_id", "source"),
    )


class TaskCitation(SQLModel, table=True):
    __tablename__ = "task_citations"

    id: Optional[int] = Field(default=None, primary_key=True)
    task_id: int
    wiki_page_id: Optional[int] = None
    # wiki | source
    citation_type: str = "wiki"
    source_chunk_id: Optional[int] = None
    title: str
    path: str
    score: float = 0.0
    snippet: str = ""
    # Longer excerpt for source citations (UI drawer / generate context)
    content_excerpt: str = ""
    # JSON list of clause ids e.g. ["3.5.1","3.5.2"]
    clause_ids_json: str = "[]"
    # Primary anchored clause if any
    anchor_clause: Optional[str] = None
    # External knowledge source metadata (Phase 1 multi-provider)
    knowledge_source_id: Optional[int] = Field(default=None, index=True)
    file_path: Optional[str] = None
    heading_path: Optional[str] = None
    external_metadata_json: Optional[str] = None


class TaskRetrievalCheckpoint(SQLModel, table=True):
    """Durable evidence snapshot awaiting an explicit generation decision."""

    __tablename__ = "task_retrieval_checkpoints"

    id: Optional[int] = Field(default=None, primary_key=True)
    task_id: int = Field(foreign_key="generation_tasks.id", index=True)
    attempt: int = Field(default=1, index=True)
    version: int = Field(default=1, index=True)
    status: str = Field(default="pending", index=True)
    auto_review: bool = False
    resume_claim_token: Optional[str] = None
    resume_claimed_at: Optional[datetime] = None
    resume_started_at: Optional[datetime] = None
    resume_status: Optional[str] = None
    query: str = ""
    retrieval_json: str = "{}"
    candidate_citation_ids_json: str = "[]"
    selected_citation_ids_json: str = "[]"
    supplemental_text: str = ""
    decision_hash: Optional[str] = None
    idempotency_key: Optional[str] = None
    created_at: datetime = Field(default_factory=_utcnow)
    updated_at: datetime = Field(default_factory=_utcnow, sa_column_kwargs={"onupdate": _utcnow})

    __table_args__ = (
        UniqueConstraint("task_id", "attempt", name="uq_task_retrieval_checkpoint_attempt"),
        Index("ix_task_retrieval_checkpoint_task_status", "task_id", "status"),
    )


class TaskTestPointCheckpoint(SQLModel, table=True):
    """Durable, versioned checkpoint for human confirmation of test points."""

    __tablename__ = "task_test_point_checkpoints"

    coverage_metadata_json: str = Field(default="{}", sa_column=Column(Text, nullable=False, server_default="{}"))

    id: Optional[int] = Field(default=None, primary_key=True)
    task_id: int = Field(foreign_key="generation_tasks.id", index=True)
    retrieval_checkpoint_id: Optional[int] = Field(
        default=None,
        sa_column=Column(
            Integer,
            ForeignKey("task_retrieval_checkpoints.id", ondelete="CASCADE"),
            nullable=True,
            index=True,
        ),
    )
    attempt: int = Field(default=1, index=True)
    version: int = Field(default=1, index=True)
    status: str = Field(default="pending", index=True)
    auto_review: bool = False
    decision_hash: Optional[str] = None
    idempotency_key: Optional[str] = None
    resume_claim_token: Optional[str] = None
    resume_claimed_at: Optional[datetime] = None
    resume_started_at: Optional[datetime] = None
    resume_status: Optional[str] = None
    created_at: datetime = Field(default_factory=_utcnow)
    updated_at: datetime = Field(default_factory=_utcnow, sa_column_kwargs={"onupdate": _utcnow})

    __table_args__ = (
        UniqueConstraint("task_id", "attempt", name="uq_task_test_point_checkpoint_attempt"),
        Index("ix_task_test_point_checkpoint_task_status", "task_id", "status"),
    )


class TestPoint(SQLModel, table=True):
    """Normalized current test point proposed for a task."""

    __tablename__ = "test_points"

    id: Optional[int] = Field(default=None, primary_key=True)
    task_id: int = Field(foreign_key="generation_tasks.id", index=True)
    checkpoint_id: int = Field(foreign_key="task_test_point_checkpoints.id", index=True)
    stable_key: str = Field(index=True)
    title: str
    verification_goal: str = ""
    dimension: str = "positive"
    priority: str = "P1"
    sort_order: int = 0
    is_selected: bool = True
    is_excluded: bool = False
    created_at: datetime = Field(default_factory=_utcnow)
    updated_at: datetime = Field(default_factory=_utcnow, sa_column_kwargs={"onupdate": _utcnow})

    __table_args__ = (
        UniqueConstraint("checkpoint_id", "stable_key", name="uq_test_points_checkpoint_key"),
        Index("ix_test_points_task_current_order", "task_id", "checkpoint_id", "sort_order"),
    )


class TestPointCitation(SQLModel, table=True):
    """Normalized citation -> test point relationship."""

    __tablename__ = "test_point_citations"

    id: Optional[int] = Field(default=None, primary_key=True)
    test_point_id: int = Field(foreign_key="test_points.id", index=True)
    citation_id: int = Field(foreign_key="task_citations.id", index=True)
    created_at: datetime = Field(default_factory=_utcnow)

    __table_args__ = (
        UniqueConstraint("test_point_id", "citation_id", name="uq_test_point_citations"),
    )


class CaseDraft(SQLModel, table=True):
    __tablename__ = "case_drafts"

    id: Optional[int] = Field(default=None, primary_key=True)
    task_id: int
    version: int = 1
    content_md: str
    prompt_version_ref: Optional[str] = None
    created_at: datetime = Field(default_factory=_utcnow)


class DraftTestPointLink(SQLModel, table=True):
    """Normalized generated-draft case section -> test point relationship."""

    __tablename__ = "draft_test_point_links"

    id: Optional[int] = Field(default=None, primary_key=True)
    draft_id: int = Field(foreign_key="case_drafts.id", index=True)
    case_key: str = Field(index=True)
    test_point_id: int = Field(foreign_key="test_points.id", index=True)
    created_at: datetime = Field(default_factory=_utcnow)

    __table_args__ = (
        UniqueConstraint("draft_id", "case_key", "test_point_id", name="uq_draft_test_point_link"),
    )


class ReviewResult(SQLModel, table=True):
    __tablename__ = "review_results"

    id: Optional[int] = Field(default=None, primary_key=True)
    task_id: int
    draft_id: int
    score: int
    verdict: str
    payload_json: str = "{}"
    created_at: datetime = Field(default_factory=_utcnow)


class TaskReviewRun(SQLModel, table=True):
    """Durable ownership and provenance for one DSH review attempt."""

    __tablename__ = "task_review_runs"

    id: str = Field(default_factory=lambda: uuid.uuid4().hex, primary_key=True)
    task_id: int = Field(foreign_key="generation_tasks.id", index=True)
    task_created_at: datetime
    executor: str = "dsh"
    draft_id: int
    draft_version: int
    draft_hash: str = ""
    input_hash: str = ""
    source_hash: str = ""
    snapshot_dir: str = ""
    bindings_json: str = "{}"
    config_json: str = "{}"
    transport_json: str = "{}"
    stats_json: str = "{}"
    dsh_workspace_id: Optional[str] = None
    dsh_session_id: Optional[str] = None
    workspace_dir: str = ""
    prompt_started: bool = False
    status: str = Field(default="preparing", index=True)
    error_category: Optional[str] = None
    review_result_id: Optional[int] = Field(default=None, unique=True)
    created_at: datetime = Field(default_factory=_utcnow)
    started_at: Optional[datetime] = None
    finished_at: Optional[datetime] = None

    __table_args__ = (
        Index(
            "uq_task_review_run_active", "task_id", unique=True,
            sqlite_where=text("status IN ('preparing', 'uploading', 'running')"),
        ),
    )


class TaskRetrievalRun(SQLModel, table=True):
    """Durable ownership and provenance for one DSH knowledge retrieval attempt."""

    __tablename__ = "task_retrieval_runs"

    id: str = Field(default_factory=lambda: uuid.uuid4().hex, primary_key=True)
    task_id: int = Field(foreign_key="generation_tasks.id", index=True)
    task_created_at: datetime
    executor: str = "dsh"
    query: str = ""
    allowed_sources_json: str = "[]"
    config_json: str = "{}"
    ledger_json: str = "{}"
    result_json: str = "{}"
    stats_json: str = "{}"
    dsh_workspace_id: Optional[str] = None
    dsh_session_id: Optional[str] = None
    workspace_dir: str = ""
    prompt_started: bool = False
    status: str = Field(default="preparing", index=True)
    error_category: Optional[str] = None
    checkpoint_id: Optional[int] = Field(default=None, index=True)
    created_at: datetime = Field(default_factory=_utcnow)
    started_at: Optional[datetime] = None
    finished_at: Optional[datetime] = None

    __table_args__ = (
        Index(
            "uq_task_retrieval_run_active",
            "task_id",
            unique=True,
            sqlite_where=text("status IN ('preparing', 'running')"),
        ),
    )


class PromptRevision(SQLModel, table=True):
    __tablename__ = "prompt_revisions"

    id: Optional[int] = Field(default=None, primary_key=True)
    task_id: int
    base_prompt_id: Optional[int] = None
    new_content: str
    status: str
    created_at: datetime = Field(default_factory=_utcnow)


class TaskEvent(SQLModel, table=True):
    __tablename__ = "task_events"

    id: Optional[int] = Field(default=None, primary_key=True)
    task_id: int
    step: str
    message: str
    detail_json: Optional[str] = None
    created_at: datetime = Field(default_factory=_utcnow)


class TestCase(SQLModel, table=True):
    """The current, editable state of an imported test case.

    Case history/rollback intentionally is not modelled here.  Every edit is
    instead captured as a compact :class:`TestCaseOperationLog` row while this
    table stores only the latest content.
    """

    __tablename__ = "test_cases"

    id: Optional[int] = Field(default=None, primary_key=True)
    requirement_id: int = Field(foreign_key="requirements.id", index=True)
    case_key: str = Field(index=True)
    title: str = ""
    content_md: str = ""
    priority: str = Field(default="P1", index=True)
    status: str = Field(default="active", index=True)
    revision: int = Field(default=1)
    # Source references are intentionally not foreign keys: deleting a task
    # must not cascade into already-imported current-state cases.
    source_task_id: Optional[int] = Field(default=None, index=True)
    source_draft_id: Optional[int] = Field(default=None, index=True)
    source_case_key: Optional[str] = Field(default=None, index=True)
    created_by_user_id: Optional[int] = Field(default=None, index=True)
    created_by_username: Optional[str] = Field(default=None, index=True)
    archived_at: Optional[datetime] = None
    created_at: datetime = Field(default_factory=_utcnow)
    updated_at: datetime = Field(default_factory=_utcnow, sa_column_kwargs={"onupdate": _utcnow})

    __table_args__ = (
        Index(
            "uq_test_cases_source_identity",
            "source_task_id",
            "source_draft_id",
            "source_case_key",
            unique=True,
        ),
        Index("ix_test_cases_requirement_status_key", "requirement_id", "status", "case_key"),
        # The normalized requirement/key uniqueness index is installed by the
        # compatibility migration after it checks legacy duplicates.  Keeping
        # this non-unique index in metadata lets an old database start up so a
        # diagnostic warning can be emitted instead of an opaque create_all
        # IntegrityError.
        Index("ix_test_cases_requirement_case_key", "requirement_id", "case_key"),
    )


class DataPool(SQLModel, table=True):
    """Project-scoped logical test-data collection."""

    __tablename__ = "data_pools"

    id: Optional[int] = Field(default=None, primary_key=True)
    wiki_space_id: int = Field(foreign_key="wiki_spaces.id", index=True)
    name: str
    description: str = ""
    attributes_json: str = "{}"
    status: str = Field(default="active", index=True)
    created_at: datetime = Field(default_factory=_utcnow)
    updated_at: datetime = Field(default_factory=_utcnow, sa_column_kwargs={"onupdate": _utcnow})

    __table_args__ = (Index("ix_data_pools_space_status", "wiki_space_id", "status"),)


class DataPoolRevision(SQLModel, table=True):
    """Immutable import snapshot; values remain business-agnostic JSON."""

    __tablename__ = "data_pool_revisions"

    id: Optional[int] = Field(default=None, primary_key=True)
    data_pool_id: int = Field(foreign_key="data_pools.id", index=True)
    revision: int = 1
    source_kind: str
    inferred_schema_json: str = "{}"
    records_json: str = "[]"
    raw_text: str = ""
    content_hash: str = Field(index=True)
    status: str = Field(default="published", index=True)
    error_message: Optional[str] = None
    model_ref: Optional[str] = None
    prompt_ref: Optional[str] = None
    created_at: datetime = Field(default_factory=_utcnow)

    __table_args__ = (UniqueConstraint("data_pool_id", "revision", name="uq_data_pool_revision"),)


class PlatformProfile(SQLModel, table=True):
    __tablename__ = "platform_profiles"

    id: Optional[int] = Field(default=None, primary_key=True)
    wiki_space_id: int = Field(foreign_key="wiki_spaces.id", index=True)
    name: str
    description: str = ""
    artifact_topology: str = "combined"
    status: str = Field(default="active", index=True)
    created_at: datetime = Field(default_factory=_utcnow)
    updated_at: datetime = Field(default_factory=_utcnow, sa_column_kwargs={"onupdate": _utcnow})


class ExampleVariant(SQLModel, table=True):
    __tablename__ = "example_variants"

    id: Optional[int] = Field(default=None, primary_key=True)
    platform_id: int = Field(foreign_key="platform_profiles.id", index=True)
    name: str
    applicability: str = ""
    status: str = Field(default="active", index=True)
    created_at: datetime = Field(default_factory=_utcnow)


class PlatformExample(SQLModel, table=True):
    __tablename__ = "platform_examples"

    id: Optional[int] = Field(default=None, primary_key=True)
    variant_id: int = Field(foreign_key="example_variants.id", index=True)
    kind: str
    name: str = ""
    media_type: str = "text/plain"
    content: str
    content_hash: str = Field(index=True)
    created_at: datetime = Field(default_factory=_utcnow)


class PlatformRenderRun(SQLModel, table=True):
    __tablename__ = "platform_render_runs"

    id: Optional[int] = Field(default=None, primary_key=True)
    wiki_space_id: int = Field(foreign_key="wiki_spaces.id", index=True)
    platform_id: int = Field(foreign_key="platform_profiles.id", index=True)
    variant_id: int = Field(foreign_key="example_variants.id", index=True)
    status: str = Field(default="running", index=True)
    generation_mode: str = "example_direct"
    input_snapshot_json: str = "{}"
    input_hash: str = ""
    model_ref: Optional[str] = None
    prompt_ref: Optional[str] = None
    warnings_json: str = "[]"
    error_message: Optional[str] = None
    created_at: datetime = Field(default_factory=_utcnow)
    updated_at: datetime = Field(default_factory=_utcnow, sa_column_kwargs={"onupdate": _utcnow})


class PlatformArtifact(SQLModel, table=True):
    __tablename__ = "platform_artifacts"

    id: Optional[int] = Field(default=None, primary_key=True)
    run_id: int = Field(foreign_key="platform_render_runs.id", index=True)
    kind: str
    filename: str
    media_type: str = "text/plain"
    content: str
    content_hash: str
    created_at: datetime = Field(default_factory=_utcnow)


class ManagedPlatformCase(SQLModel, table=True):
    """Editable management copy of an immutable generated platform artifact."""

    __tablename__ = "managed_platform_cases"

    id: Optional[int] = Field(default=None, primary_key=True)
    wiki_space_id: int = Field(foreign_key="wiki_spaces.id", index=True)
    platform_id: int = Field(foreign_key="platform_profiles.id", index=True)
    variant_id: Optional[int] = Field(default=None, foreign_key="example_variants.id", index=True)
    source_run_id: Optional[int] = Field(default=None, foreign_key="platform_render_runs.id", index=True)
    source_artifact_id: Optional[int] = Field(default=None, foreign_key="platform_artifacts.id", unique=True, index=True)
    filename: str
    name: str = ""
    kind: str
    media_type: str = "text/plain"
    content: str
    content_hash: str = Field(index=True)
    status: str = Field(default="active", index=True)
    created_at: datetime = Field(default_factory=_utcnow)
    updated_at: datetime = Field(default_factory=_utcnow, sa_column_kwargs={"onupdate": _utcnow})

    __table_args__ = (Index("ix_managed_platform_cases_space_status", "wiki_space_id", "status"),)


class TestPointCaseLink(SQLModel, table=True):
    """Normalized confirmed test point -> imported current case relationship."""

    __tablename__ = "test_point_case_links"

    id: Optional[int] = Field(default=None, primary_key=True)
    test_point_id: int = Field(foreign_key="test_points.id", index=True)
    test_case_id: int = Field(
        sa_column=Column(
            Integer,
            ForeignKey("test_cases.id", ondelete="CASCADE"),
            nullable=False,
            index=True,
        )
    )
    created_at: datetime = Field(default_factory=_utcnow)

    __table_args__ = (
        UniqueConstraint("test_point_id", "test_case_id", name="uq_test_point_case_link"),
    )


class TestCaseOperationLog(SQLModel, table=True):
    """Non-reversible audit metadata for import, edit and lifecycle actions.

    Older local databases may still have required ``diff_text``/``diff_json``
    columns.  They remain mapped only so inserts can provide irreversible
    empty placeholders; the application never stores or returns body/diff
    content in them.  New rows contain only hashes, lengths, line counts and
    field names, so an operation log cannot reconstruct an earlier case body.
    """

    __tablename__ = "test_case_operation_logs"

    id: Optional[int] = Field(default=None, primary_key=True)
    test_case_id: int = Field(foreign_key="test_cases.id", index=True)
    operation: str = Field(index=True)
    # Compatibility-only columns for the pre-release SQLite schema.  Always
    # empty: keeping the NOT NULL contract must not reintroduce case history.
    diff_text: str = ""
    diff_json: str = "{}"
    changed_fields_json: str = "[]"
    before_hash: Optional[str] = None
    after_hash: Optional[str] = None
    before_length: Optional[int] = None
    after_length: Optional[int] = None
    added_lines: int = 0
    deleted_lines: int = 0
    title_changed: bool = False
    diff_summary: str = ""
    reason: Optional[str] = None
    operator: Optional[str] = None
    source_task_id: Optional[int] = None
    source_draft_id: Optional[int] = None
    source_case_key: Optional[str] = None
    created_at: datetime = Field(default_factory=_utcnow)


class User(SQLModel, table=True):
    """Local CaseGen account.

    The first account is created through `/api/auth/setup` and is always an
    admin; subsequent accounts are managed through `/api/users`.  ``role`` is
    deliberately kept as a plain string column: the accepted values are
    ``'admin'`` and ``'user'`` (see ``app.services.permissions.ROLES``), and a
    DB enum would require a schema migration for no functional benefit.
    """

    __tablename__ = "users"

    id: Optional[int] = Field(default=None, primary_key=True)
    username: str = Field(index=True, unique=True)
    display_name: str = ""
    password_hash: str
    role: str = "admin"  # 'admin' | 'user'
    is_active: bool = True
    created_at: datetime = Field(default_factory=_utcnow)
    updated_at: datetime = Field(default_factory=_utcnow, sa_column_kwargs={"onupdate": _utcnow})


class AuthSession(SQLModel, table=True):
    """Hashed bearer token persisted for cookie-backed browser sessions."""

    __tablename__ = "auth_sessions"

    id: Optional[int] = Field(default=None, primary_key=True)
    user_id: int = Field(foreign_key="users.id", index=True)
    token_hash: str = Field(unique=True, index=True)
    expires_at: datetime = Field(index=True)
    last_seen_at: datetime = Field(default_factory=_utcnow)
    created_at: datetime = Field(default_factory=_utcnow)
    user_agent: Optional[str] = None
    ip: Optional[str] = None


class SystemSetting(SQLModel, table=True):
    """Small key/value store for runtime-editable application settings.

    Most configuration stays in ``app.config`` and is read from environment
    variables at startup.  A few switches (currently only public
    registration) must be changeable by an administrator without restarting
    the process, so they are persisted here and fall back to the configured
    default when no row exists yet.
    """

    __tablename__ = "app_settings"

    key: str = Field(primary_key=True)
    value: str
    updated_at: datetime = Field(default_factory=_utcnow, sa_column_kwargs={"onupdate": _utcnow})


def _uuid_hex() -> str:
    # String primary keys keep agent rows addressable across restarts and avoid
    # the SQLite integer-id reuse hazard that task_stream.discard guards against.
    return uuid.uuid4().hex


class AgentConversation(SQLModel, table=True):
    """One DSH-backed agent chat conversation, scoped to a single project.

    ``project_id`` is stored as text because the conversation id itself is a
    uuid string; the API layer converts it back to the integer project id used
    everywhere else.  Conversation status (``active`` / ``busy`` / ``closed``)
    deliberately does not enter the ``task_state`` machine: it describes chat
    turn activity, not a generation task lifecycle.
    """

    __tablename__ = "agent_conversations"

    id: str = Field(default_factory=_uuid_hex, primary_key=True)
    project_id: str = Field(index=True)
    # Conversations are private to the signed-in user; even administrators
    # cannot read another user's chat.  Nullable for legacy rows and for the
    # AUTH_ENABLED=False compatibility mode used by the pipeline tests.
    user_id: Optional[int] = Field(default=None, foreign_key="users.id", index=True)
    title: str = ""
    dsh_session_id: Optional[str] = None
    # DSH sessions have no ``cwd`` field: the working directory comes from a
    # workspace row, so the workspace id has to be retained for reuse.
    dsh_workspace_id: Optional[str] = None
    skill_name: Optional[str] = None
    model: Optional[str] = None
    workspace_dir: str = ""
    status: str = Field(default="active", index=True)
    # Cooperative cancellation: POST .../cancel flips this flag and the running
    # turn polls it between DSH events before calling DSH cancel.
    cancel_requested: bool = False
    # Optimistic locking for write endpoints, following the expected_version
    # convention used by the task and case routes.
    version: int = 1
    created_at: datetime = Field(default_factory=_utcnow)
    updated_at: datetime = Field(default_factory=_utcnow, sa_column_kwargs={"onupdate": _utcnow})


class AgentMessage(SQLModel, table=True):
    """Persisted assistant/user chat body plus the thinking process.

    content = final answer only, reasoning = thinking process; never tool args
    or tool results.

    The full DSH-side history (including tool calls) stays queryable through
    ``GET /sessions/:id/history`` and is intentionally not mirrored here.
    """

    __tablename__ = "agent_messages"

    id: str = Field(default_factory=_uuid_hex, primary_key=True)
    conversation_id: str = Field(index=True)
    role: str = Field(index=True)
    content: str = ""
    # Thinking process shown as a collapsible panel; answer stays in content.
    reasoning: str = ""
    attachments_json: str = "[]"
    # Client-supplied dedupe key so a retried POST cannot start a second turn.
    idempotency_key: Optional[str] = Field(default=None, index=True)
    created_at: datetime = Field(default_factory=_utcnow)

