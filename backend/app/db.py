import json
import logging
import os
import re
import shutil
import sqlite3
import tempfile
from collections.abc import Callable, Sequence
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import Engine, text
from sqlmodel import SQLModel, Session, create_engine
from app import config
from app.config import ensure_data_dirs

logger = logging.getLogger(__name__)

_engine = None

SCHEMA_MIGRATIONS_TABLE = "schema_migrations"
MigrationEntry = tuple[str, str, Callable[[Engine], None]]


def _noop_baseline_migration(engine: Engine) -> None:
    """No-op baseline migration marking the v2 refactor starting point."""
    return None


def _migrate_0002_project_knowledge_sources(engine: Engine) -> None:
    """Create project_knowledge_sources, extend task_citations, and backfill legacy external wikis."""
    with engine.begin() as conn:
        conn.execute(
            text(
                """
                CREATE TABLE IF NOT EXISTS project_knowledge_sources (
                    id INTEGER PRIMARY KEY,
                    project_id INTEGER NOT NULL,
                    name VARCHAR NOT NULL DEFAULT '外部知识库',
                    provider_type VARCHAR NOT NULL DEFAULT 'llm_wiki_django',
                    base_url VARCHAR NOT NULL DEFAULT 'http://127.0.0.1:8091',
                    auth_type VARCHAR NOT NULL DEFAULT 'none',
                    config_json TEXT NOT NULL DEFAULT '{}',
                    credentials_json TEXT NOT NULL DEFAULT '{}',
                    weight FLOAT NOT NULL DEFAULT 1.0,
                    priority INTEGER NOT NULL DEFAULT 100,
                    enabled BOOLEAN NOT NULL DEFAULT 1,
                    created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    FOREIGN KEY(project_id) REFERENCES projects(id)
                )
                """
            )
        )
        conn.execute(
            text(
                "CREATE INDEX IF NOT EXISTS ix_project_knowledge_sources_project_id "
                "ON project_knowledge_sources(project_id)"
            )
        )
        conn.execute(
            text(
                "CREATE INDEX IF NOT EXISTS ix_project_knowledge_sources_provider_type "
                "ON project_knowledge_sources(provider_type)"
            )
        )

        citation_cols = conn.execute(text("PRAGMA table_info(task_citations)")).fetchall()
        if citation_cols:
            existing_citation_cols = {str(row[1]) for row in citation_cols}
            citation_additions = (
                ("knowledge_source_id", "INTEGER"),
                ("file_path", "VARCHAR"),
                ("heading_path", "VARCHAR"),
                ("external_metadata_json", "TEXT"),
            )
            for col_name, col_type in citation_additions:
                if col_name not in existing_citation_cols:
                    conn.execute(
                        text(
                            f'ALTER TABLE task_citations ADD COLUMN "{col_name}" {col_type}'
                        )
                    )
            conn.execute(
                text(
                    "CREATE INDEX IF NOT EXISTS ix_task_citations_knowledge_source_id "
                    "ON task_citations(knowledge_source_id)"
                )
            )

        legacy_exists = conn.execute(
            text(
                "SELECT 1 FROM sqlite_master WHERE type='table' "
                "AND name='project_external_wikis'"
            )
        ).first()
        if legacy_exists is None:
            return

        legacy_cols = {
            str(col_row[1])
            for col_row in conn.execute(
                text("PRAGMA table_info(project_external_wikis)")
            ).fetchall()
        }
        if "project_id" not in legacy_cols:
            return

        select_exprs = [
            "project_id",
            "name" if "name" in legacy_cols else "NULL AS name",
            "base_url" if "base_url" in legacy_cols else "NULL AS base_url",
            (
                "external_project_id"
                if "external_project_id" in legacy_cols
                else "'' AS external_project_id"
            ),
            (
                "external_project_name"
                if "external_project_name" in legacy_cols
                else "'' AS external_project_name"
            ),
            "top_k" if "top_k" in legacy_cols else "6 AS top_k",
            "timeout_sec" if "timeout_sec" in legacy_cols else "3.0 AS timeout_sec",
            "weight" if "weight" in legacy_cols else "1.0 AS weight",
            "use_synonyms" if "use_synonyms" in legacy_cols else "1 AS use_synonyms",
            "enabled" if "enabled" in legacy_cols else "1 AS enabled",
            "created_at" if "created_at" in legacy_cols else "NULL AS created_at",
            "updated_at" if "updated_at" in legacy_cols else "NULL AS updated_at",
        ]
        legacy_rows = conn.execute(
            text(
                f"SELECT {', '.join(select_exprs)} "
                "FROM project_external_wikis ORDER BY id ASC"
            )
        ).fetchall()
        now_iso = datetime.now(timezone.utc).replace(tzinfo=None).isoformat(sep=" ")
        for row in legacy_rows:
            project_id = int(row[0])
            already_has_source = conn.execute(
                text(
                    "SELECT 1 FROM project_knowledge_sources "
                    "WHERE project_id = :project_id LIMIT 1"
                ),
                {"project_id": project_id},
            ).first()
            if already_has_source is not None:
                continue
            config_payload = {
                "external_project_id": str(row[3] or ""),
                "external_project_name": str(row[4] or ""),
                "top_k": int(row[5] or 6),
                "timeout_sec": float(row[6] if row[6] is not None else 3.0),
                "use_synonyms": bool(row[8] if row[8] is not None else True),
            }
            created_at = (
                str(row[10]).strip()
                if row[10] is not None and str(row[10]).strip()
                else now_iso
            )
            updated_at = (
                str(row[11]).strip()
                if row[11] is not None and str(row[11]).strip()
                else created_at
            )
            conn.execute(
                text(
                    """
                    INSERT INTO project_knowledge_sources (
                        project_id, name, provider_type, base_url, auth_type,
                        config_json, credentials_json, weight, priority, enabled,
                        created_at, updated_at
                    ) VALUES (
                        :project_id, :name, 'llm_wiki_django', :base_url, 'none',
                        :config_json, '{}', :weight, 100, :enabled,
                        :created_at, :updated_at
                    )
                    """
                ),
                {
                    "project_id": project_id,
                    "name": str(row[1] or "外部LLM知识库"),
                    "base_url": str(row[2] or "http://127.0.0.1:8091"),
                    "config_json": json.dumps(config_payload, ensure_ascii=False),
                    "weight": float(row[7] if row[7] is not None else 1.0),
                    "enabled": 1 if bool(row[9]) else 0,
                    "created_at": created_at,
                    "updated_at": updated_at,
                },
            )


def _migrate_0003_prompt_visibility(engine: Engine) -> None:
    """Add owner_user_id and visibility columns to prompt_templates and backfill defaults."""
    with engine.begin() as conn:
        cols = conn.execute(text("PRAGMA table_info(prompt_templates)")).fetchall()
        if not cols:
            return
        existing_cols = {str(row[1]) for row in cols}
        if "owner_user_id" not in existing_cols:
            conn.execute(
                text("ALTER TABLE prompt_templates ADD COLUMN owner_user_id INTEGER")
            )
        if "visibility" not in existing_cols:
            conn.execute(
                text(
                    "ALTER TABLE prompt_templates ADD COLUMN visibility VARCHAR NOT NULL DEFAULT 'system'"
                )
            )
        conn.execute(
            text(
                "CREATE INDEX IF NOT EXISTS ix_prompt_templates_owner_user_id "
                "ON prompt_templates(owner_user_id)"
            )
        )
        conn.execute(
            text(
                "CREATE INDEX IF NOT EXISTS ix_prompt_templates_visibility "
                "ON prompt_templates(visibility)"
            )
        )
        conn.execute(
            text(
                "UPDATE prompt_templates SET visibility = 'system' "
                "WHERE visibility IS NULL OR TRIM(visibility) = ''"
            )
        )


def _migrate_0004_remove_legacy_wiki_prompts(engine: Engine) -> None:
    """Remove retired wiki_analyze and wiki_write prompt templates safely."""
    with engine.begin() as conn:
        table_exists = conn.execute(
            text(
                "SELECT 1 FROM sqlite_master "
                "WHERE type = 'table' AND name = 'prompt_templates'"
            )
        ).first()
        if not table_exists:
            return

        retired_rows = conn.execute(
            text(
                "SELECT id FROM prompt_templates "
                "WHERE type IN ('wiki_analyze', 'wiki_write')"
            )
        ).fetchall()
        if not retired_rows:
            return
        retired_ids = [int(row[0]) for row in retired_rows]

        referenced_ids: set[int] = set()
        for ref_table, ref_col in (
            ("generation_tasks", "prompt_template_id"),
            ("prompt_revisions", "base_prompt_id"),
        ):
            ref_cols = {
                str(col_row[1])
                for col_row in conn.execute(
                    text(f'PRAGMA table_info("{ref_table}")')
                ).fetchall()
            }
            if ref_col in ref_cols:
                rows = conn.execute(
                    text(
                        f'SELECT DISTINCT "{ref_col}" FROM "{ref_table}" '
                        f'WHERE "{ref_col}" IS NOT NULL'
                    )
                ).fetchall()
                referenced_ids.update(int(r[0]) for r in rows if r[0] is not None)

        for pid in retired_ids:
            if pid in referenced_ids:
                conn.execute(
                    text("UPDATE prompt_templates SET is_active = 0 WHERE id = :pid"),
                    {"pid": pid},
                )
            else:
                conn.execute(
                    text("DELETE FROM prompt_templates WHERE id = :pid"),
                    {"pid": pid},
                )


def _migrate_0005_checkpoint_coverage_metadata(engine: Engine) -> None:
    """为旧版 task_test_point_checkpoints 表补齐 coverage_metadata_json 列。"""
    with engine.begin() as conn:
        exists = conn.execute(
            text(
                "SELECT 1 FROM sqlite_master WHERE type='table' "
                "AND name='task_test_point_checkpoints'"
            )
        ).first()
        if exists is None:
            return
        cols = {
            str(row[1])
            for row in conn.execute(
                text('PRAGMA table_info("task_test_point_checkpoints")')
            ).fetchall()
        }
        if "coverage_metadata_json" not in cols:
            conn.execute(
                text(
                    'ALTER TABLE "task_test_point_checkpoints" '
                    'ADD COLUMN "coverage_metadata_json" TEXT NOT NULL DEFAULT \'{}\''
                )
            )


def _migrate_0006_submitter_user_columns(engine: Engine) -> None:
    """为 generation_tasks 和 test_cases 补齐提交用户字段及索引。"""
    targets = ("generation_tasks", "test_cases")
    with engine.begin() as conn:
        for table_name in targets:
            exists = conn.execute(
                text(
                    "SELECT 1 FROM sqlite_master WHERE type='table' "
                    "AND name=:table_name"
                ),
                {"table_name": table_name},
            ).first()
            if exists is None:
                continue
            cols = {
                str(row[1])
                for row in conn.execute(text(f'PRAGMA table_info("{table_name}")')).fetchall()
            }
            if "created_by_user_id" not in cols:
                conn.execute(
                    text(
                        f'ALTER TABLE "{table_name}" '
                        'ADD COLUMN "created_by_user_id" INTEGER'
                    )
                )
            if "created_by_username" not in cols:
                conn.execute(
                    text(
                        f'ALTER TABLE "{table_name}" '
                        'ADD COLUMN "created_by_username" VARCHAR'
                    )
                )
            conn.execute(
                text(
                    f'CREATE INDEX IF NOT EXISTS "ix_{table_name}_created_by_user_id" '
                    f'ON "{table_name}"("created_by_user_id")'
                )
            )
            conn.execute(
                text(
                    f'CREATE INDEX IF NOT EXISTS "ix_{table_name}_created_by_username" '
                    f'ON "{table_name}"("created_by_username")'
                )
            )


def _migrate_0007_task_review_runs(engine: Engine) -> None:
    """Add durable DSH review attempts without changing public review results."""
    from app.models.entities import TaskReviewRun

    TaskReviewRun.__table__.create(engine, checkfirst=True)


def _migrate_0008_task_retrieval_runs(engine: Engine) -> None:
    """Add durable DSH retrieval execution records and active-run ownership."""
    from app.models.entities import TaskRetrievalRun

    TaskRetrievalRun.__table__.create(engine, checkfirst=True)


def _migrate_0009_prompt_category(engine: Engine) -> None:
    """Add category column to prompt_templates and backfill generate prompt categories."""
    with engine.begin() as conn:
        cols = conn.execute(text("PRAGMA table_info(prompt_templates)")).fetchall()
        if not cols:
            return
        existing_cols = {str(row[1]) for row in cols}
        if "category" not in existing_cols:
            conn.execute(
                text("ALTER TABLE prompt_templates ADD COLUMN category VARCHAR")
            )
        conn.execute(
            text(
                "CREATE INDEX IF NOT EXISTS ix_prompt_templates_category "
                "ON prompt_templates(category)"
            )
        )
        conn.execute(
            text(
                "UPDATE prompt_templates SET category = 'non_functional' "
                "WHERE type = 'generate' "
                "AND (category IS NULL OR TRIM(category) = '') "
                "AND (LOWER(name) LIKE '%nfr%' OR name LIKE '%非功能%')"
            )
        )
        conn.execute(
            text(
                "UPDATE prompt_templates SET category = 'functional' "
                "WHERE type = 'generate' "
                "AND (category IS NULL OR TRIM(category) = '')"
            )
        )
        conn.execute(
            text(
                "UPDATE prompt_templates SET category = NULL "
                "WHERE type != 'generate' AND category IS NOT NULL"
            )
        )


def _migrate_0006_delivery_versions_and_requirements(engine: Engine) -> None:
    """Add delivery_versions table and requirement management columns idempotently."""
    with engine.begin() as conn:
        conn.execute(
            text(
                """
                CREATE TABLE IF NOT EXISTS delivery_versions (
                    id INTEGER PRIMARY KEY,
                    project_id INTEGER NOT NULL,
                    name VARCHAR NOT NULL,
                    description TEXT NOT NULL DEFAULT '',
                    status VARCHAR NOT NULL DEFAULT 'planning',
                    target_date VARCHAR,
                    requirement_links_json TEXT NOT NULL DEFAULT '[]',
                    defect_links_json TEXT NOT NULL DEFAULT '[]',
                    released_at DATETIME,
                    created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    FOREIGN KEY(project_id) REFERENCES projects(id)
                )
                """
            )
        )
        conn.execute(
            text(
                "CREATE INDEX IF NOT EXISTS ix_delivery_versions_project_id "
                "ON delivery_versions (project_id)"
            )
        )
        conn.execute(
            text(
                "CREATE INDEX IF NOT EXISTS ix_delivery_versions_name "
                "ON delivery_versions (name)"
            )
        )
        conn.execute(
            text(
                "CREATE INDEX IF NOT EXISTS ix_delivery_versions_status "
                "ON delivery_versions (status)"
            )
        )
        conn.execute(
            text(
                "CREATE INDEX IF NOT EXISTS ix_delivery_versions_project_status "
                "ON delivery_versions (project_id, status)"
            )
        )
        conn.execute(
            text(
                "CREATE UNIQUE INDEX IF NOT EXISTS uq_delivery_versions_project_name_norm "
                "ON delivery_versions (project_id, lower(trim(name)))"
            )
        )

        req_exists = conn.execute(
            text(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='requirements'"
            )
        ).first()
        if req_exists is None:
            return
        req_cols = {
            str(row[1])
            for row in conn.execute(text('PRAGMA table_info("requirements")')).fetchall()
        }
        additions = (
            ("version_id", "INTEGER"),
            ("requirement_type", "VARCHAR NOT NULL DEFAULT 'feature'"),
            ("status", "VARCHAR NOT NULL DEFAULT 'active'"),
            ("requirement_links_json", "TEXT NOT NULL DEFAULT '[]'"),
            ("defect_links_json", "TEXT NOT NULL DEFAULT '[]'"),
            ("archived_at", "DATETIME"),
        )
        for col_name, col_def in additions:
            if col_name not in req_cols:
                conn.execute(
                    text(f'ALTER TABLE "requirements" ADD COLUMN "{col_name}" {col_def}')
                )
        conn.execute(
            text(
                "CREATE INDEX IF NOT EXISTS ix_requirements_version_id "
                "ON requirements (version_id)"
            )
        )
        conn.execute(
            text(
                "CREATE INDEX IF NOT EXISTS ix_requirements_project_version "
                "ON requirements (project_id, version_id)"
            )
        )
        conn.execute(
            text(
                "CREATE INDEX IF NOT EXISTS ix_requirements_project_status "
                "ON requirements (project_id, status)"
            )
        )
        conn.execute(
            text(
                "CREATE INDEX IF NOT EXISTS ix_requirements_requirement_type "
                "ON requirements (requirement_type)"
            )
        )
        conn.execute(
            text(
                "CREATE INDEX IF NOT EXISTS ix_requirements_status "
                "ON requirements (status)"
            )
        )


def _migrate_0007_req_monitor_platform_api(engine: Engine) -> None:
    """Add Phase 1 req-monitor platform columns, service_tokens and requirement_baselines."""
    with engine.begin() as conn:
        ver_exists = conn.execute(
            text("SELECT 1 FROM sqlite_master WHERE type='table' AND name='delivery_versions'")
        ).first()
        if ver_exists is not None:
            ver_cols = {
                str(row[1])
                for row in conn.execute(text('PRAGMA table_info("delivery_versions")')).fetchall()
            }
            ver_additions = (
                ("external_key", "VARCHAR"),
                ("source", "VARCHAR NOT NULL DEFAULT 'manual'"),
                ("artifact_url", "VARCHAR"),
                ("monitor_delivery_id", "INTEGER"),
            )
            for col_name, col_def in ver_additions:
                if col_name not in ver_cols:
                    conn.execute(
                        text(f'ALTER TABLE "delivery_versions" ADD COLUMN "{col_name}" {col_def}')
                    )
            conn.execute(
                text(
                    "CREATE INDEX IF NOT EXISTS ix_delivery_versions_external_key "
                    "ON delivery_versions (external_key)"
                )
            )
            conn.execute(
                text(
                    "CREATE INDEX IF NOT EXISTS ix_delivery_versions_source "
                    "ON delivery_versions (source)"
                )
            )
            conn.execute(
                text(
                    "CREATE UNIQUE INDEX IF NOT EXISTS uq_delivery_versions_project_external_key "
                    "ON delivery_versions (project_id, external_key) "
                    "WHERE external_key IS NOT NULL AND trim(external_key) <> ''"
                )
            )

        req_exists = conn.execute(
            text("SELECT 1 FROM sqlite_master WHERE type='table' AND name='requirements'")
        ).first()
        if req_exists is not None:
            req_cols = {
                str(row[1])
                for row in conn.execute(text('PRAGMA table_info("requirements")')).fetchall()
            }
            req_additions = (
                ("external_key", "VARCHAR"),
                ("change_class", "VARCHAR"),
                ("confidence", "REAL"),
                ("evidence_mode", "VARCHAR"),
                ("citations_json", "TEXT NOT NULL DEFAULT '[]'"),
                ("gaps_json", "TEXT NOT NULL DEFAULT '[]'"),
                ("manual_edited_fields_json", "TEXT NOT NULL DEFAULT '[]'"),
                ("extra_json", "TEXT NOT NULL DEFAULT '{}'"),
            )
            for col_name, col_def in req_additions:
                if col_name not in req_cols:
                    conn.execute(
                        text(f'ALTER TABLE "requirements" ADD COLUMN "{col_name}" {col_def}')
                    )
            conn.execute(
                text(
                    "CREATE INDEX IF NOT EXISTS ix_requirements_external_key "
                    "ON requirements (external_key)"
                )
            )
            conn.execute(
                text(
                    "CREATE INDEX IF NOT EXISTS ix_requirements_change_class "
                    "ON requirements (change_class)"
                )
            )
            conn.execute(
                text(
                    "CREATE UNIQUE INDEX IF NOT EXISTS uq_requirements_version_external_key "
                    "ON requirements (version_id, external_key) "
                    "WHERE version_id IS NOT NULL AND external_key IS NOT NULL AND trim(external_key) <> ''"
                )
            )

        conn.execute(
            text(
                """
                CREATE TABLE IF NOT EXISTS service_tokens (
                    id INTEGER PRIMARY KEY,
                    project_id INTEGER NOT NULL,
                    name VARCHAR NOT NULL,
                    token_prefix VARCHAR NOT NULL,
                    token_hash VARCHAR NOT NULL UNIQUE,
                    scopes_json TEXT NOT NULL DEFAULT '["req_monitor"]',
                    is_active BOOLEAN NOT NULL DEFAULT 1,
                    expires_at DATETIME,
                    last_used_at DATETIME,
                    created_by INTEGER,
                    created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    FOREIGN KEY(project_id) REFERENCES projects(id),
                    FOREIGN KEY(created_by) REFERENCES users(id)
                )
                """
            )
        )
        conn.execute(
            text(
                "CREATE INDEX IF NOT EXISTS ix_service_tokens_project_active "
                "ON service_tokens (project_id, is_active)"
            )
        )
        conn.execute(
            text(
                "CREATE UNIQUE INDEX IF NOT EXISTS ix_service_tokens_token_hash "
                "ON service_tokens (token_hash)"
            )
        )

        conn.execute(
            text(
                """
                CREATE TABLE IF NOT EXISTS requirement_baselines (
                    id INTEGER PRIMARY KEY,
                    project_id INTEGER NOT NULL,
                    jira_key VARCHAR NOT NULL,
                    latest_requirement_id INTEGER,
                    latest_version_id INTEGER,
                    section_lineage_ids_json TEXT NOT NULL DEFAULT '[]',
                    status VARCHAR NOT NULL DEFAULT 'active',
                    created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    FOREIGN KEY(project_id) REFERENCES projects(id),
                    FOREIGN KEY(latest_requirement_id) REFERENCES requirements(id),
                    FOREIGN KEY(latest_version_id) REFERENCES delivery_versions(id)
                )
                """
            )
        )
        conn.execute(
            text(
                "CREATE UNIQUE INDEX IF NOT EXISTS uq_req_baselines_project_jira_key "
                "ON requirement_baselines (project_id, jira_key)"
            )
        )


def _migrate_0008_req_monitor_core_tables(engine: Engine) -> None:
    """Create the 9 requirement-monitor core tables and indexes idempotently."""
    statements = (
        """
        CREATE TABLE IF NOT EXISTS monitor_configs (
            id INTEGER PRIMARY KEY,
            project_id INTEGER NOT NULL UNIQUE,
            enabled BOOLEAN NOT NULL DEFAULT 0,
            artifactory_url VARCHAR NOT NULL DEFAULT '',
            artifactory_repo VARCHAR NOT NULL DEFAULT '',
            path_pattern VARCHAR NOT NULL DEFAULT '',
            version_regex VARCHAR NOT NULL DEFAULT '(V?\\d+\\.\\d+\\.\\d+)',
            artifactory_token VARCHAR NOT NULL DEFAULT '',
            webhook_secret VARCHAR NOT NULL DEFAULT '',
            quiet_window_minutes INTEGER NOT NULL DEFAULT 5,
            completion_marker VARCHAR NOT NULL DEFAULT '',
            last_poll_cursor VARCHAR,
            last_polled_at DATETIME,
            jira_url VARCHAR NOT NULL DEFAULT '',
            jira_auth_type VARCHAR NOT NULL DEFAULT 'pat',
            jira_email VARCHAR NOT NULL DEFAULT '',
            jira_token VARCHAR NOT NULL DEFAULT '',
            jira_acceptance_field VARCHAR NOT NULL DEFAULT '',
            jira_removed_statuses_json TEXT NOT NULL DEFAULT '["Won''t Do", "Rejected"]',
            doc_rules_json TEXT NOT NULL DEFAULT '{}',
            revision_rules_json TEXT NOT NULL DEFAULT '{}',
            noise_headings_json TEXT NOT NULL DEFAULT '["目录", "修订记录", "变更记录", "版本历史"]',
            diff_similarity_threshold REAL NOT NULL DEFAULT 0.45,
            first_version_top_k INTEGER NOT NULL DEFAULT 10,
            low_confidence_threshold REAL NOT NULL DEFAULT 0.6,
            low_confidence_tag VARCHAR NOT NULL DEFAULT 'AI待确认',
            gitlab_enabled BOOLEAN NOT NULL DEFAULT 0,
            gitlab_url VARCHAR NOT NULL DEFAULT '',
            gitlab_project_id VARCHAR NOT NULL DEFAULT '',
            gitlab_token VARCHAR NOT NULL DEFAULT '',
            notify_webhook_url VARCHAR NOT NULL DEFAULT '',
            created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY(project_id) REFERENCES projects(id)
        )
        """,
        "CREATE UNIQUE INDEX IF NOT EXISTS ix_monitor_configs_project_id ON monitor_configs (project_id)",
        """
        CREATE TABLE IF NOT EXISTS monitor_deliveries (
            id INTEGER PRIMARY KEY,
            project_id INTEGER NOT NULL,
            config_id INTEGER,
            version VARCHAR NOT NULL,
            trigger_source VARCHAR NOT NULL DEFAULT 'manual_upload',
            archive_filename VARCHAR NOT NULL DEFAULT '',
            archive_key VARCHAR NOT NULL DEFAULT '',
            sha256 VARCHAR NOT NULL DEFAULT '',
            status VARCHAR NOT NULL DEFAULT 'DETECTED',
            failed_stage VARCHAR,
            error_message TEXT,
            stabilize_until DATETIME,
            base_delivery_id INTEGER,
            platform_version_id INTEGER,
            evidence_mode VARCHAR NOT NULL DEFAULT 'fulltext',
            skip_jira BOOLEAN NOT NULL DEFAULT 0,
            use_llm BOOLEAN NOT NULL DEFAULT 1,
            stage_metrics_json TEXT NOT NULL DEFAULT '{}',
            parse_logs_json TEXT NOT NULL DEFAULT '[]',
            summary_counts_json TEXT NOT NULL DEFAULT '{}',
            created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY(project_id) REFERENCES projects(id),
            FOREIGN KEY(config_id) REFERENCES monitor_configs(id),
            FOREIGN KEY(platform_version_id) REFERENCES delivery_versions(id)
        )
        """,
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_monitor_deliveries_project_version ON monitor_deliveries (project_id, version)",
        "CREATE INDEX IF NOT EXISTS ix_monitor_deliveries_project_status ON monitor_deliveries (project_id, status)",
        """
        CREATE TABLE IF NOT EXISTS monitor_documents (
            id INTEGER PRIMARY KEY,
            delivery_id INTEGER NOT NULL,
            doc_identity VARCHAR NOT NULL,
            filename VARCHAR NOT NULL,
            doc_type VARCHAR NOT NULL DEFAULT 'OTHER',
            diff_status VARCHAR NOT NULL DEFAULT 'ADDED',
            sha256 VARCHAR NOT NULL DEFAULT '',
            raw_key VARCHAR NOT NULL DEFAULT '',
            md_key VARCHAR NOT NULL DEFAULT '',
            preview_key VARCHAR NOT NULL DEFAULT '',
            revision_rows_json TEXT NOT NULL DEFAULT '[]',
            added_revisions_json TEXT NOT NULL DEFAULT '[]',
            audit_warnings_json TEXT NOT NULL DEFAULT '[]',
            created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY(delivery_id) REFERENCES monitor_deliveries(id)
        )
        """,
        "CREATE INDEX IF NOT EXISTS ix_monitor_documents_delivery_id ON monitor_documents (delivery_id)",
        """
        CREATE TABLE IF NOT EXISTS monitor_doc_sections (
            id INTEGER PRIMARY KEY,
            delivery_id INTEGER NOT NULL,
            document_id INTEGER NOT NULL,
            section_lineage_id VARCHAR NOT NULL,
            heading_path VARCHAR NOT NULL,
            numbering VARCHAR NOT NULL DEFAULT '',
            title_norm VARCHAR NOT NULL DEFAULT '',
            level INTEGER NOT NULL DEFAULT 1,
            sort_order INTEGER NOT NULL DEFAULT 0,
            content_md TEXT NOT NULL DEFAULT '',
            content_hash VARCHAR NOT NULL DEFAULT '',
            page_start INTEGER,
            page_end INTEGER,
            created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY(delivery_id) REFERENCES monitor_deliveries(id),
            FOREIGN KEY(document_id) REFERENCES monitor_documents(id)
        )
        """,
        "CREATE INDEX IF NOT EXISTS ix_monitor_doc_sections_delivery_id ON monitor_doc_sections (delivery_id)",
        "CREATE INDEX IF NOT EXISTS ix_monitor_doc_sections_lineage ON monitor_doc_sections (section_lineage_id)",
        """
        CREATE TABLE IF NOT EXISTS monitor_change_units (
            id INTEGER PRIMARY KEY,
            delivery_id INTEGER NOT NULL,
            document_id INTEGER,
            doc_identity VARCHAR NOT NULL DEFAULT '',
            doc_type VARCHAR NOT NULL DEFAULT 'REQUIREMENT',
            section_lineage_id VARCHAR NOT NULL,
            heading_path VARCHAR NOT NULL DEFAULT '',
            change_type VARCHAR NOT NULL DEFAULT 'MODIFIED',
            old_section_id INTEGER,
            new_section_id INTEGER,
            old_text TEXT NOT NULL DEFAULT '',
            new_text TEXT NOT NULL DEFAULT '',
            diff_text TEXT NOT NULL DEFAULT '',
            pages_json TEXT NOT NULL DEFAULT '[]',
            substantive BOOLEAN NOT NULL DEFAULT 1,
            is_unclaimed BOOLEAN NOT NULL DEFAULT 0,
            ignored BOOLEAN NOT NULL DEFAULT 0,
            created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY(delivery_id) REFERENCES monitor_deliveries(id),
            FOREIGN KEY(document_id) REFERENCES monitor_documents(id)
        )
        """,
        "CREATE INDEX IF NOT EXISTS ix_monitor_change_units_delivery_id ON monitor_change_units (delivery_id)",
        """
        CREATE TABLE IF NOT EXISTS monitor_manifest_items (
            id INTEGER PRIMARY KEY,
            delivery_id INTEGER NOT NULL,
            row_no INTEGER NOT NULL DEFAULT 0,
            jira_key VARCHAR NOT NULL,
            remark TEXT NOT NULL DEFAULT '',
            issuetype VARCHAR NOT NULL DEFAULT '',
            jira_snapshot_json TEXT NOT NULL DEFAULT '{}',
            created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY(delivery_id) REFERENCES monitor_deliveries(id)
        )
        """,
        "CREATE INDEX IF NOT EXISTS ix_monitor_manifest_items_delivery_id ON monitor_manifest_items (delivery_id)",
        """
        CREATE TABLE IF NOT EXISTS monitor_req_snapshots (
            id INTEGER PRIMARY KEY,
            delivery_id INTEGER NOT NULL,
            project_id INTEGER NOT NULL,
            jira_key VARCHAR NOT NULL,
            issuetype VARCHAR NOT NULL DEFAULT 'Story',
            requirement_type VARCHAR NOT NULL DEFAULT 'feature',
            title VARCHAR NOT NULL DEFAULT '',
            summary_json TEXT NOT NULL DEFAULT '{}',
            confidence REAL NOT NULL DEFAULT 0.5,
            evidence_mode VARCHAR NOT NULL DEFAULT 'fulltext',
            change_class VARCHAR NOT NULL DEFAULT 'first_import',
            platform_req_id INTEGER,
            sync_status VARCHAR NOT NULL DEFAULT 'pending',
            error_message TEXT,
            created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY(delivery_id) REFERENCES monitor_deliveries(id),
            FOREIGN KEY(project_id) REFERENCES projects(id)
        )
        """,
        "CREATE INDEX IF NOT EXISTS ix_monitor_req_snapshots_delivery_id ON monitor_req_snapshots (delivery_id)",
        """
        CREATE TABLE IF NOT EXISTS monitor_req_change_links (
            id INTEGER PRIMARY KEY,
            snapshot_id INTEGER NOT NULL,
            change_unit_id INTEGER NOT NULL,
            relation VARCHAR NOT NULL DEFAULT 'RELATED',
            score REAL NOT NULL DEFAULT 0.0,
            reason TEXT NOT NULL DEFAULT '',
            FOREIGN KEY(snapshot_id) REFERENCES monitor_req_snapshots(id),
            FOREIGN KEY(change_unit_id) REFERENCES monitor_change_units(id)
        )
        """,
        "CREATE INDEX IF NOT EXISTS ix_monitor_req_change_links_snapshot_id ON monitor_req_change_links (snapshot_id)",
        """
        CREATE TABLE IF NOT EXISTS monitor_req_section_links (
            id INTEGER PRIMARY KEY,
            snapshot_id INTEGER NOT NULL,
            section_id INTEGER NOT NULL,
            section_lineage_id VARCHAR NOT NULL DEFAULT '',
            role VARCHAR NOT NULL DEFAULT 'PRIMARY',
            is_manual BOOLEAN NOT NULL DEFAULT 0,
            FOREIGN KEY(snapshot_id) REFERENCES monitor_req_snapshots(id),
            FOREIGN KEY(section_id) REFERENCES monitor_doc_sections(id)
        )
        """,
        "CREATE INDEX IF NOT EXISTS ix_monitor_req_section_links_snapshot_id ON monitor_req_section_links (snapshot_id)",
    )
    with engine.begin() as conn:
        for stmt in statements:
            conn.execute(text(stmt))


def _migrate_0009_requirement_source_blocks(engine: Engine) -> None:
    """Add ``source_blocks_json`` to ``requirements`` for 4-block structured sourcing."""
    with engine.begin() as conn:
        cols = {
            row[1]
            for row in conn.execute(text("PRAGMA table_info('requirements')")).fetchall()
        }
        # Partial legacy Wiki databases may not have a requirements table.
        # On first initialization create_all supplies the full schema.
        if cols and "source_blocks_json" not in cols:
            conn.execute(
                text(
                    "ALTER TABLE requirements "
                    "ADD COLUMN source_blocks_json TEXT NOT NULL DEFAULT '{}'"
                )
            )


def _migrate_0010_im_channels_members_and_chats(engine: Engine) -> None:
    """Create IM channel, project member, monitor chat/message tables and extend monitor_configs."""
    statements = (
        """
        CREATE TABLE IF NOT EXISTS im_channels (
            id INTEGER PRIMARY KEY,
            name VARCHAR NOT NULL,
            provider VARCHAR NOT NULL DEFAULT 'wps',
            base_url VARCHAR NOT NULL DEFAULT '',
            app_id VARCHAR NOT NULL DEFAULT '',
            app_secret VARCHAR NOT NULL DEFAULT '',
            callback_secret VARCHAR NOT NULL DEFAULT '',
            public_base_url VARCHAR NOT NULL DEFAULT '',
            extra_config_json TEXT NOT NULL DEFAULT '{}',
            is_enabled BOOLEAN NOT NULL DEFAULT 1,
            is_default BOOLEAN NOT NULL DEFAULT 0,
            created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
        """,
        "CREATE INDEX IF NOT EXISTS ix_im_channels_provider ON im_channels (provider)",
        """
        CREATE TABLE IF NOT EXISTS project_members (
            id INTEGER PRIMARY KEY,
            project_id INTEGER NOT NULL,
            name VARCHAR NOT NULL,
            role VARCHAR NOT NULL DEFAULT 'qa',
            im_provider VARCHAR NOT NULL DEFAULT 'wps',
            im_user_id VARCHAR NOT NULL DEFAULT '',
            im_account VARCHAR NOT NULL DEFAULT '',
            auto_invite_to_group BOOLEAN NOT NULL DEFAULT 1,
            platform_user_id INTEGER,
            created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY(project_id) REFERENCES projects(id),
            FOREIGN KEY(platform_user_id) REFERENCES users(id)
        )
        """,
        "CREATE INDEX IF NOT EXISTS ix_project_members_project_provider ON project_members (project_id, im_provider)",
        """
        CREATE TABLE IF NOT EXISTS monitor_im_chats (
            id INTEGER PRIMARY KEY,
            delivery_id INTEGER NOT NULL UNIQUE,
            project_id INTEGER NOT NULL,
            version VARCHAR NOT NULL,
            channel_id INTEGER,
            provider VARCHAR NOT NULL DEFAULT 'wps',
            chat_id VARCHAR NOT NULL DEFAULT '',
            chat_name VARCHAR NOT NULL DEFAULT '',
            invited_members_json TEXT NOT NULL DEFAULT '[]',
            status VARCHAR NOT NULL DEFAULT 'creating',
            notified_received_at DATETIME,
            notified_done_at DATETIME,
            last_error TEXT,
            created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY(delivery_id) REFERENCES monitor_deliveries(id),
            FOREIGN KEY(project_id) REFERENCES projects(id),
            FOREIGN KEY(channel_id) REFERENCES im_channels(id)
        )
        """,
        "CREATE INDEX IF NOT EXISTS ix_monitor_im_chats_project_version ON monitor_im_chats (project_id, version)",
        """
        CREATE TABLE IF NOT EXISTS monitor_im_messages (
            id INTEGER PRIMARY KEY,
            chat_row_id INTEGER NOT NULL,
            direction VARCHAR NOT NULL DEFAULT 'outbound',
            external_msg_id VARCHAR,
            sender_im_id VARCHAR NOT NULL DEFAULT '',
            sender_name VARCHAR NOT NULL DEFAULT '',
            msg_type VARCHAR NOT NULL DEFAULT 'version_received',
            content TEXT NOT NULL DEFAULT '',
            mentioned_bot BOOLEAN NOT NULL DEFAULT 0,
            linked_req_id INTEGER,
            agent_status VARCHAR NOT NULL DEFAULT 'ignored',
            created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY(chat_row_id) REFERENCES monitor_im_chats(id),
            FOREIGN KEY(linked_req_id) REFERENCES requirements(id),
            CONSTRAINT uq_monitor_im_messages_chat_ext_id UNIQUE (chat_row_id, external_msg_id)
        )
        """,
        "CREATE INDEX IF NOT EXISTS ix_monitor_im_messages_chat_row_id ON monitor_im_messages (chat_row_id)",
    )
    with engine.begin() as conn:
        for stmt in statements:
            conn.execute(text(stmt))
        mc_cols = {
            row[1]
            for row in conn.execute(text("PRAGMA table_info('monitor_configs')")).fetchall()
        }
        additions = [
            ("im_notify_enabled", "BOOLEAN NOT NULL DEFAULT 0"),
            ("im_channel_id", "INTEGER"),
            (
                "im_group_name_template",
                "VARCHAR NOT NULL DEFAULT '[{project_name}] {version} 需求分析群'",
            ),
            ("im_notify_on_manual_upload", "BOOLEAN NOT NULL DEFAULT 0"),
        ]
        for col_name, col_def in additions:
            if col_name not in mc_cols:
                conn.execute(text(f"ALTER TABLE monitor_configs ADD COLUMN {col_name} {col_def}"))


def _migrate_0011_agent_configs(engine) -> None:
    """Create agent_configs table for multi-project, multi-module Agent management (REQ-AGT-CFG-001)."""
    statements = (
        """
        CREATE TABLE IF NOT EXISTS agent_configs (
            id INTEGER PRIMARY KEY,
            name VARCHAR NOT NULL,
            project_id INTEGER,
            module_key VARCHAR NOT NULL DEFAULT 'global',
            runtime_type VARCHAR NOT NULL DEFAULT 'dsh',
            is_enabled BOOLEAN NOT NULL DEFAULT 1,
            base_url VARCHAR NOT NULL DEFAULT '',
            api_token VARCHAR NOT NULL DEFAULT '',
            agent_preset VARCHAR NOT NULL DEFAULT '',
            default_model VARCHAR NOT NULL DEFAULT '',
            first_token_timeout_sec INTEGER,
            stall_timeout_sec INTEGER,
            max_concurrent INTEGER,
            skills_json TEXT NOT NULL DEFAULT '[]',
            prompt_template_id INTEGER,
            system_prompt TEXT NOT NULL DEFAULT '',
            extra_config_json TEXT NOT NULL DEFAULT '{}',
            created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY(project_id) REFERENCES projects(id),
            FOREIGN KEY(prompt_template_id) REFERENCES prompt_templates(id)
        )
        """,
        "CREATE INDEX IF NOT EXISTS ix_agent_configs_project_module ON agent_configs (project_id, module_key)",
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_agent_configs_global_module ON agent_configs (module_key) WHERE project_id IS NULL",
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_agent_configs_project_module ON agent_configs (project_id, module_key) WHERE project_id IS NOT NULL",
    )
    with engine.begin() as conn:
        for stmt in statements:
            conn.execute(text(stmt))


def _migrate_0012_dshhub_spaces(engine) -> None:
    """Create dshhub_settings, dshhub_spaces and link agent_configs.dshhub_space_id (REQ-DSHHUB-001)."""
    statements = (
        """
        CREATE TABLE IF NOT EXISTS dshhub_settings (
            id INTEGER PRIMARY KEY,
            console_url VARCHAR NOT NULL DEFAULT '',
            management_token VARCHAR NOT NULL DEFAULT '',
            management_token_prefix VARCHAR NOT NULL DEFAULT '',
            default_image VARCHAR NOT NULL DEFAULT '',
            default_limits_json TEXT NOT NULL DEFAULT '{}',
            created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS dshhub_spaces (
            id INTEGER PRIMARY KEY,
            remote_space_id VARCHAR NOT NULL UNIQUE,
            name VARCHAR NOT NULL,
            slug VARCHAR NOT NULL DEFAULT '',
            status VARCHAR NOT NULL DEFAULT 'pending',
            base_url VARCHAR NOT NULL DEFAULT '',
            api_prefix VARCHAR NOT NULL DEFAULT '/api/v1',
            data_token VARCHAR NOT NULL DEFAULT '',
            data_token_prefix VARCHAR NOT NULL DEFAULT '',
            model_source VARCHAR NOT NULL DEFAULT '',
            model_summary_json TEXT NOT NULL DEFAULT '{}',
            model_key_hint VARCHAR NOT NULL DEFAULT '',
            image VARCHAR NOT NULL DEFAULT '',
            limits_json TEXT NOT NULL DEFAULT '{}',
            instance_status VARCHAR NOT NULL DEFAULT '',
            last_error TEXT,
            attempts INTEGER NOT NULL DEFAULT 0,
            poll_after_ms INTEGER NOT NULL DEFAULT 2000,
            created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
        """,
        "CREATE INDEX IF NOT EXISTS ix_dshhub_spaces_status ON dshhub_spaces (status)",
        "CREATE INDEX IF NOT EXISTS ix_dshhub_spaces_slug ON dshhub_spaces (slug)",
    )
    with engine.begin() as conn:
        for stmt in statements:
            conn.execute(text(stmt))
        ac_cols = {
            row[1]
            for row in conn.execute(text("PRAGMA table_info('agent_configs')")).fetchall()
        }
        if "dshhub_space_id" not in ac_cols:
            conn.execute(text("ALTER TABLE agent_configs ADD COLUMN dshhub_space_id INTEGER"))
        conn.execute(
            text("CREATE INDEX IF NOT EXISTS ix_agent_configs_dshhub_space_id ON agent_configs (dshhub_space_id)")
        )


# Both histories shipped prefixes 0006–0009. Keep each full version key so
# upgrading either database applies only the missing branch's migrations.
VERSIONED_MIGRATIONS: tuple[MigrationEntry, ...] = (
    ("0001_v2_refactor_baseline", "Record v2 refactor baseline", _noop_baseline_migration),
    (
        "0002_project_knowledge_sources",
        "Add project_knowledge_sources, citation external columns and backfill legacy external wikis",
        _migrate_0002_project_knowledge_sources,
    ),
    (
        "0003_prompt_visibility",
        "Add owner_user_id and visibility columns to prompt_templates",
        _migrate_0003_prompt_visibility,
    ),
    (
        "0004_remove_legacy_wiki_prompts",
        "Remove retired wiki_analyze and wiki_write prompt templates",
        _migrate_0004_remove_legacy_wiki_prompts,
    ),
    (
        "0005_checkpoint_coverage_metadata",
        "Add coverage_metadata_json column to task_test_point_checkpoints",
        _migrate_0005_checkpoint_coverage_metadata,
    ),
    (
        "0006_delivery_versions_and_requirements",
        "Add delivery_versions table and requirement management columns",
        _migrate_0006_delivery_versions_and_requirements,
    ),
    (
        "0006_submitter_user_columns",
        "Add created_by_user_id and created_by_username to generation_tasks and test_cases",
        _migrate_0006_submitter_user_columns,
    ),
    (
        "0007_req_monitor_platform_api",
        "Add req-monitor platform API columns, service_tokens and requirement_baselines",
        _migrate_0007_req_monitor_platform_api,
    ),
    (
        "0007_task_review_runs",
        "Add durable DSH review execution records and active-run ownership",
        _migrate_0007_task_review_runs,
    ),
    (
        "0008_req_monitor_core_tables",
        "Create requirement monitor config, delivery, document, section, diff and snapshot tables",
        _migrate_0008_req_monitor_core_tables,
    ),
    (
        "0008_task_retrieval_runs",
        "Add durable DSH retrieval execution records and active-run ownership",
        _migrate_0008_task_retrieval_runs,
    ),
    (
        "0009_prompt_category",
        "Add category column to prompt_templates and backfill generate prompt categories",
        _migrate_0009_prompt_category,
    ),
    (
        "0009_requirement_source_blocks",
        "Add structured source_blocks_json column to requirements",
        _migrate_0009_requirement_source_blocks,
    ),
    (
        "0010_im_channels_members_and_chats",
        "Create im_channels, project_members, monitor_im_chats, monitor_im_messages and extend monitor_configs",
        _migrate_0010_im_channels_members_and_chats,
    ),
    (
        "0011_agent_configs",
        "Create agent_configs table for multi-project, multi-module Agent configuration",
        _migrate_0011_agent_configs,
    ),
    (
        "0012_dshhub_spaces",
        "Create dshhub_settings, dshhub_spaces and add agent_configs.dshhub_space_id",
        _migrate_0012_dshhub_spaces,
    ),
)


def get_engine():
    global _engine
    if _engine is None:
        ensure_data_dirs()
        _engine = create_engine(
            f"sqlite:///{config.DB_PATH}",
            connect_args={"check_same_thread": False},
        )
    return _engine


def _migrate_sqlite_columns(engine) -> None:
    """Add columns introduced after first deploy (SQLite has no auto-alter)."""
    with engine.begin() as conn:
        try:
            cols = conn.execute(text("PRAGMA table_info(task_citations)")).fetchall()
        except Exception:  # table may not exist yet
            cols = []
        names = {row[1] for row in cols}
        alters: list[str] = []
        if "citation_type" not in names:
            alters.append(
                "ALTER TABLE task_citations ADD COLUMN citation_type VARCHAR DEFAULT 'wiki'"
            )
        if "source_chunk_id" not in names:
            alters.append(
                "ALTER TABLE task_citations ADD COLUMN source_chunk_id INTEGER"
            )
        if "content_excerpt" not in names:
            alters.append(
                "ALTER TABLE task_citations ADD COLUMN content_excerpt TEXT DEFAULT ''"
            )
        if "clause_ids_json" not in names:
            alters.append(
                "ALTER TABLE task_citations ADD COLUMN clause_ids_json TEXT DEFAULT '[]'"
            )
        if "anchor_clause" not in names:
            alters.append(
                "ALTER TABLE task_citations ADD COLUMN anchor_clause VARCHAR"
            )
        for sql in alters:
            conn.execute(text(sql))

        checkpoint_cols = conn.execute(text("PRAGMA table_info(task_retrieval_checkpoints)")).fetchall()
        if checkpoint_cols:
            checkpoint_names = {row[1] for row in checkpoint_cols}
            if "auto_review" not in checkpoint_names:
                conn.execute(text("ALTER TABLE task_retrieval_checkpoints ADD COLUMN auto_review BOOLEAN NOT NULL DEFAULT 0"))
            if "resume_claim_token" not in checkpoint_names:
                conn.execute(text("ALTER TABLE task_retrieval_checkpoints ADD COLUMN resume_claim_token VARCHAR"))
            if "resume_claimed_at" not in checkpoint_names:
                conn.execute(text("ALTER TABLE task_retrieval_checkpoints ADD COLUMN resume_claimed_at DATETIME"))
            if "resume_started_at" not in checkpoint_names:
                conn.execute(text("ALTER TABLE task_retrieval_checkpoints ADD COLUMN resume_started_at DATETIME"))
            if "resume_status" not in checkpoint_names:
                conn.execute(text("ALTER TABLE task_retrieval_checkpoints ADD COLUMN resume_status VARCHAR"))

        conn.execute(text("""
            CREATE TABLE IF NOT EXISTS task_retrieval_checkpoints (
                id INTEGER PRIMARY KEY,
                task_id INTEGER NOT NULL,
                attempt INTEGER NOT NULL DEFAULT 1,
                version INTEGER NOT NULL DEFAULT 1,
                status VARCHAR NOT NULL DEFAULT 'pending',
                auto_review BOOLEAN NOT NULL DEFAULT 0,
                resume_claim_token VARCHAR,
                resume_claimed_at DATETIME,
                resume_started_at DATETIME,
                resume_status VARCHAR,
                query TEXT NOT NULL DEFAULT '',
                retrieval_json TEXT NOT NULL DEFAULT '{}',
                candidate_citation_ids_json TEXT NOT NULL DEFAULT '[]',
                selected_citation_ids_json TEXT NOT NULL DEFAULT '[]',
                supplemental_text TEXT NOT NULL DEFAULT '',
                decision_hash VARCHAR,
                idempotency_key VARCHAR,
                created_at DATETIME NOT NULL,
                updated_at DATETIME NOT NULL,
                FOREIGN KEY(task_id) REFERENCES generation_tasks(id)
            )
        """))
        conn.execute(text("CREATE UNIQUE INDEX IF NOT EXISTS uq_task_retrieval_checkpoint_attempt ON task_retrieval_checkpoints(task_id, attempt)"))
        conn.execute(text("CREATE INDEX IF NOT EXISTS ix_task_retrieval_checkpoint_task_status ON task_retrieval_checkpoints(task_id, status)"))

        # Agent thinking process (user-approved display).  Idempotent: only add
        # when the table exists and the column is missing.
        agent_message_cols = conn.execute(
            text("PRAGMA table_info(agent_messages)")
        ).fetchall()
        if agent_message_cols:
            agent_message_names = {row[1] for row in agent_message_cols}
            if "reasoning" not in agent_message_names:
                conn.execute(
                    text(
                        "ALTER TABLE agent_messages "
                        "ADD COLUMN reasoning TEXT DEFAULT ''"
                    )
                )
            if "attachments_json" not in agent_message_names:
                conn.execute(text("ALTER TABLE agent_messages ADD COLUMN attachments_json TEXT DEFAULT '[]'"))


def _migrate_model_defaults(engine) -> None:
    """Normalize legacy duplicate defaults, add protocol column, and install the DB constraint."""
    with engine.begin() as conn:
        columns = conn.execute(text('PRAGMA table_info("models")')).fetchall()
        names = {str(row[1]) for row in columns}
        if not columns or "is_default" not in names:
            return

        if "protocol" not in names:
            conn.execute(
                text('ALTER TABLE "models" ADD COLUMN protocol VARCHAR DEFAULT \'chat_completions\'')
            )

        defaults = conn.execute(
            text(
                'SELECT id FROM "models" '
                'WHERE is_default = 1 ORDER BY id DESC'
            )
        ).fetchall()
        if len(defaults) > 1:
            keep_id = int(defaults[0][0])
            conn.execute(
                text(
                    'UPDATE "models" SET is_default = 0 '
                    'WHERE is_default = 1 AND id <> :keep_id'
                ),
                {"keep_id": keep_id},
            )

        conn.execute(
            text(
                'CREATE UNIQUE INDEX IF NOT EXISTS "uq_models_single_default" '
                'ON "models" ("is_default") WHERE "is_default" = 1'
            )
        )


def _case_migration_backup_path(db_path: Path) -> Path:
    return db_path.with_name(db_path.name + ".case-management-pre-migration.bak")


def _scrub_case_log_bodies(db_path: Path) -> None:
    """Destroy reversible body snapshots in a live DB or migration backup.

    Legacy log columns are intentionally kept for SQLite shape compatibility,
    but their values must not remain recoverable from either the live database
    or a migration backup.  ``VACUUM`` rewrites the SQLite file after the
    update, so stale body bytes are not retained in free pages.
    """

    if not db_path.is_file():
        raise RuntimeError(
            f"Case-management migration database to sanitize does not exist: {db_path}"
        )

    try:
        with sqlite3.connect(db_path) as conn:
            table_exists = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' "
                "AND name='test_case_operation_logs'"
            ).fetchone()
            if table_exists is None:
                return
            columns = {
                str(row[1])
                for row in conn.execute(
                    'PRAGMA table_info("test_case_operation_logs")'
                ).fetchall()
            }
            clear_values = {
                "before_content_md": "NULL",
                "after_content_md": "NULL",
                "diff_text": "''",
                "diff_json": "'{}'",
            }
            assignments = [
                f'"{name}" = {value}'
                for name, value in clear_values.items()
                if name in columns
            ]
            if not assignments:
                return

            # Secure delete covers overflow/free cells from the UPDATE; VACUUM
            # then rebuilds the file without the old payloads.
            conn.execute("PRAGMA secure_delete = ON")
            conn.execute(
                'UPDATE "test_case_operation_logs" SET ' + ", ".join(assignments)
            )
            conn.commit()
            conn.execute("VACUUM")
    except sqlite3.Error as exc:
        raise RuntimeError(
            f"Case-management migration could not sanitize reversible operation-log data: {db_path}"
        ) from exc


def _sanitize_case_migration_databases(db_path: Path, backup_path: Path) -> None:
    """Sanitize both migration copies, reporting every failed target clearly."""

    failures: list[str] = []
    for label, path in (("live database", db_path), ("migration backup", backup_path)):
        try:
            _scrub_case_log_bodies(path)
        except Exception as exc:
            failures.append(f"{label} ({path}): {exc}")
    if failures:
        raise RuntimeError(
            "Case-management migration could not sanitize reversible operation-log data in "
            + "; ".join(failures)
        )


def _backup_before_case_migration(engine) -> None:
    """Back up before case DDL/data cleanup and preflight duplicate conflicts.

    ``migrate_wiki_schema`` invokes ``SQLModel.metadata.create_all`` later in
    startup.  That call may create the case unique indexes before the case
    compatibility migration gets a chance to inspect rows, so duplicate
    checks must happen here, before *any* related DDL.  Existing conflicting
    rows are left untouched and startup stops with a diagnostic error after a
    non-overwriting snapshot is made.
    """

    database = engine.url.database
    if not database or database == ":memory:":
        return
    db_path = Path(database)
    if not db_path.exists():
        return
    with engine.connect() as conn:
        rows = conn.execute(text('PRAGMA table_info("generation_tasks")')).fetchall()
        names = {str(row[1]) for row in rows}
        tables = conn.execute(
            text(
                "SELECT name FROM sqlite_master WHERE type='table' "
                "AND name NOT LIKE 'sqlite_%'"
            )
        ).fetchall()
        # A brand-new empty SQLite file needs no pre-migration snapshot.
        if not tables:
            return
        generation_needs = bool(rows) and ({"finalized_draft_id", "finalized_at"} - names)
        test_cases_exists = conn.execute(
            text(
                "SELECT 1 FROM sqlite_master WHERE type='table' "
                "AND name='test_cases'"
            )
        ).first() is not None
        logs_exists = conn.execute(
            text(
                "SELECT 1 FROM sqlite_master WHERE type='table' "
                "AND name='test_case_operation_logs'"
            )
        ).first() is not None
        log_columns = {
            str(row[1])
            for row in conn.execute(
                text('PRAGMA table_info("test_case_operation_logs")')
            ).fetchall()
        } if logs_exists else set()
        reversible_log_columns = {
            "before_content_md",
            "after_content_md",
            "diff_text",
            "diff_json",
        } & log_columns
        audit_metadata_columns = {
            "changed_fields_json",
            "before_hash",
            "after_hash",
            "before_length",
            "after_length",
            "added_lines",
            "deleted_lines",
            "title_changed",
            "diff_summary",
        }
        test_case_columns = {
            str(row[1])
            for row in conn.execute(text('PRAGMA table_info("test_cases")')).fetchall()
        } if test_cases_exists else set()
        indexes = {
            str(row[1])
            for row in conn.execute(text('PRAGMA index_list("test_cases")')).fetchall()
        } if test_cases_exists else set()

        source_duplicates = []
        normalized_duplicates = []
        invalid_case_keys = []
        if test_cases_exists:
            if {
                "source_task_id",
                "source_draft_id",
                "source_case_key",
            }.issubset(test_case_columns):
                source_duplicates = conn.execute(
                    text(
                        'SELECT "source_task_id", "source_draft_id", "source_case_key", COUNT(*) AS n '
                        'FROM "test_cases" '
                        'WHERE "source_task_id" IS NOT NULL '
                        'AND "source_draft_id" IS NOT NULL '
                        'AND "source_case_key" IS NOT NULL '
                        'GROUP BY "source_task_id", "source_draft_id", "source_case_key" '
                        'HAVING n > 1 LIMIT 5'
                    )
                ).fetchall()
            if {"requirement_id", "case_key"}.issubset(test_case_columns):
                normalized_duplicates = conn.execute(
                    text(
                        'SELECT "requirement_id", lower(trim("case_key", char(32, 9, 10, 13))), COUNT(*) AS n '
                        'FROM "test_cases" '
                        'WHERE "case_key" IS NOT NULL '
                        'AND trim("case_key", char(32, 9, 10, 13)) <> \'\' '
                        'GROUP BY "requirement_id", lower(trim("case_key", char(32, 9, 10, 13))) '
                        'HAVING n > 1 LIMIT 5'
                    )
                ).fetchall()
            if "case_key" in test_case_columns:
                invalid_case_keys = conn.execute(
                    text(
                        'SELECT "id", "requirement_id", "case_key" '
                        'FROM "test_cases" '
                        'WHERE "case_key" IS NULL '
                        'OR trim("case_key", char(32, 9, 10, 13)) = \'\' '
                        'LIMIT 5'
                    )
                ).fetchall()

        needs = (
            bool(generation_needs)
            or not test_cases_exists
            or not logs_exists
            or bool(reversible_log_columns)
            or bool(audit_metadata_columns - log_columns)
            or "uq_test_cases_source_identity" not in indexes
            or "uq_test_cases_requirement_case_key_normalized" not in indexes
            or bool(source_duplicates)
            or bool(normalized_duplicates)
            or bool(invalid_case_keys)
        )
    if not needs:
        return
    target = _case_migration_backup_path(db_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    if not target.exists():
        try:
            with db_path.open("rb") as source, target.open("xb") as destination:
                shutil.copyfileobj(source, destination)
        except FileExistsError:
            # Another process completed the same safe backup between the check
            # and opening the target. Never overwrite that snapshot.
            pass
    # This is intentionally before preflight errors are raised.  A blocked
    # startup must not leave reversible body snapshots in either the live DB
    # or its non-overwriting migration backup.
    _sanitize_case_migration_databases(db_path, target)

    if invalid_case_keys or source_duplicates or normalized_duplicates:
        details = []
        if invalid_case_keys:
            details.append(
                "invalid legacy case_key rows="
                + repr([tuple(row) for row in invalid_case_keys])
            )
        if source_duplicates:
            details.append(
                "source identity duplicates="
                + repr([tuple(row) for row in source_duplicates])
            )
        if normalized_duplicates:
            details.append(
                "requirement/case_key duplicates="
                + repr([tuple(row) for row in normalized_duplicates])
            )
        if invalid_case_keys and (source_duplicates or normalized_duplicates):
            problem = "invalid legacy case_key values and duplicate test cases"
        elif invalid_case_keys:
            problem = "invalid legacy case_key values"
        else:
            problem = "duplicate test cases"
        raise RuntimeError(
            f"Case-management migration blocked by {problem}; "
            f"backup saved at {target}: {'; '.join(details)}"
        )


def _migrate_case_management_schema(engine) -> None:
    """Add case-management columns/indexes to databases created by older builds."""

    with engine.begin() as conn:
        if conn.execute(
            text(
                "SELECT 1 FROM sqlite_master WHERE type='table' "
                "AND name='generation_tasks'"
            )
        ).first():
            columns = {
                str(row[1])
                for row in conn.execute(text('PRAGMA table_info("generation_tasks")')).fetchall()
            }
            if "finalized_draft_id" not in columns:
                conn.execute(
                    text(
                        'ALTER TABLE "generation_tasks" '
                        'ADD COLUMN "finalized_draft_id" INTEGER'
                    )
                )
            if "finalized_at" not in columns:
                conn.execute(
                    text(
                        'ALTER TABLE "generation_tasks" '
                        'ADD COLUMN "finalized_at" DATETIME'
                    )
                )

        # SQLModel creates these tables on a fresh database.  The CREATE INDEX
        # statements are deliberately conditional for partially migrated DBs.
        conn.execute(
            text(
                'CREATE INDEX IF NOT EXISTS "ix_generation_tasks_finalized_draft_id" '
                'ON "generation_tasks" ("finalized_draft_id")'
            )
        )
        if conn.execute(
            text(
                "SELECT 1 FROM sqlite_master WHERE type='table' "
                "AND name='test_cases'"
            )
        ).first():
            conn.execute(
                text(
                    'CREATE UNIQUE INDEX IF NOT EXISTS "uq_test_cases_source_identity" '
                    'ON "test_cases" ("source_task_id", "source_draft_id", "source_case_key")'
                )
            )

            # A previous local build stored reversible body snapshots in the
            # operation-log table.  Keep legacy columns for SQLite shape
            # compatibility, but destroy their values and add only
            # non-reversible metadata for all new writes. SQLModel's create_all
            # handles fresh databases; these ALTERs cover an existing one.
            log_columns = {
                str(row[1])
                for row in conn.execute(
                    text('PRAGMA table_info("test_case_operation_logs")')
                ).fetchall()
            }
            log_alters = {
                "changed_fields_json": 'ALTER TABLE "test_case_operation_logs" ADD COLUMN "changed_fields_json" TEXT DEFAULT \'[]\'',
                "before_hash": 'ALTER TABLE "test_case_operation_logs" ADD COLUMN "before_hash" VARCHAR',
                "after_hash": 'ALTER TABLE "test_case_operation_logs" ADD COLUMN "after_hash" VARCHAR',
                "before_length": 'ALTER TABLE "test_case_operation_logs" ADD COLUMN "before_length" INTEGER',
                "after_length": 'ALTER TABLE "test_case_operation_logs" ADD COLUMN "after_length" INTEGER',
                "added_lines": 'ALTER TABLE "test_case_operation_logs" ADD COLUMN "added_lines" INTEGER DEFAULT 0',
                "deleted_lines": 'ALTER TABLE "test_case_operation_logs" ADD COLUMN "deleted_lines" INTEGER DEFAULT 0',
                "title_changed": 'ALTER TABLE "test_case_operation_logs" ADD COLUMN "title_changed" BOOLEAN DEFAULT 0',
                "diff_summary": 'ALTER TABLE "test_case_operation_logs" ADD COLUMN "diff_summary" TEXT DEFAULT \'\'',
            }
            if log_columns:
                for name, sql in log_alters.items():
                    if name not in log_columns:
                        conn.execute(text(sql))

                # Destructively clear body-bearing values left by the local
                # pre-release schema.  The migration backup above is the
                # recovery snapshot; the live database must no longer retain
                # reconstructable before/after content or unified diff text.
                clear_values = {
                    "before_content_md": "NULL",
                    "after_content_md": "NULL",
                    "diff_text": "''",
                    "diff_json": "'{}'",
                }
                assignments = [
                    f'"{name}" = {value}'
                    for name, value in clear_values.items()
                    if name in log_columns
                ]
                if assignments:
                    conn.execute(
                        text(
                            'UPDATE "test_case_operation_logs" SET '
                            + ", ".join(assignments)
                        )
                    )

            duplicates = conn.execute(
                text(
                    'SELECT "requirement_id", lower(trim("case_key", char(32, 9, 10, 13))), COUNT(*) AS n '
                    'FROM "test_cases" '
                    'GROUP BY "requirement_id", lower(trim("case_key", char(32, 9, 10, 13))) '
                    'HAVING n > 1 LIMIT 5'
                )
            ).fetchall()
            if duplicates:
                logger.warning(
                    "Skipping normalized test-case uniqueness index because legacy duplicates exist: %s",
                    [tuple(row) for row in duplicates],
                )
            else:
                conn.execute(
                    text(
                        'CREATE UNIQUE INDEX IF NOT EXISTS "uq_test_cases_requirement_case_key_normalized" '
                        'ON "test_cases" ("requirement_id", lower(trim("case_key")))'
                    )
                )
            conn.execute(
                text(
                    'CREATE INDEX IF NOT EXISTS "ix_test_cases_requirement_status_key" '
                    'ON "test_cases" ("requirement_id", "status", "case_key")'
                )
            )


def _migrate_test_design_schema(engine) -> None:
    """Upgrade the task/test-point schema for existing SQLite databases.

    ``SQLModel.metadata.create_all`` creates the new normalized tables, but it
    intentionally does not alter columns on tables that already exist.  Keep
    this migration additive and idempotent so old task rows remain readable
    with the standard strategy defaults.
    """

    with engine.begin() as conn:
        generation_columns = {
            str(row[1])
            for row in conn.execute(text('PRAGMA table_info("generation_tasks")')).fetchall()
        }
        if generation_columns:
            if "generation_granularity" not in generation_columns:
                conn.execute(
                    text(
                        'ALTER TABLE "generation_tasks" '
                        'ADD COLUMN "generation_granularity" VARCHAR NOT NULL DEFAULT \'standard\''
                    )
                )
            if "test_dimensions_json" not in generation_columns:
                conn.execute(
                    text(
                        'ALTER TABLE "generation_tasks" '
                        'ADD COLUMN "test_dimensions_json" TEXT NOT NULL '
                        'DEFAULT \'["positive", "negative", "boundary"]\''
                    )
                )

        case_columns = {
            str(row[1])
            for row in conn.execute(text('PRAGMA table_info("test_cases")')).fetchall()
        }
        if case_columns and "priority" not in case_columns:
            conn.execute(
                text(
                    'ALTER TABLE "test_cases" '
                    'ADD COLUMN "priority" VARCHAR NOT NULL DEFAULT \'P1\''
                )
            )
        if case_columns:
            conn.execute(
                text(
                    'CREATE INDEX IF NOT EXISTS "ix_test_cases_priority" '
                    'ON "test_cases" ("priority")'
                )
            )

        # Fresh databases already contain these tables from create_all.  The
        # conditional indexes also repair databases created by an intermediate
        # build where table creation succeeded but index creation did not.
        for table, column in (
            ("task_reference_cases", "task_id"),
            ("task_test_point_checkpoints", "task_id"),
            ("test_points", "task_id"),
            ("test_point_citations", "test_point_id"),
            ("draft_test_point_links", "draft_id"),
            ("test_point_case_links", "test_point_id"),
        ):
            exists = conn.execute(
                text(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name=:table_name"
                ),
                {"table_name": table},
            ).first()
            if exists:
                conn.execute(
                    text(
                        f'CREATE INDEX IF NOT EXISTS "ix_{table}_{column}" '
                        f'ON "{table}" ("{column}")'
                    )
                )

        point_checkpoint_exists = conn.execute(
            text(
                "SELECT 1 FROM sqlite_master WHERE type='table' "
                "AND name='task_test_point_checkpoints'"
            )
        ).first()
        if point_checkpoint_exists:
            point_checkpoint_columns = {
                str(row[1])
                for row in conn.execute(
                    text('PRAGMA table_info("task_test_point_checkpoints")')
                ).fetchall()
            }
            if "auto_review" not in point_checkpoint_columns:
                conn.execute(
                    text(
                        'ALTER TABLE "task_test_point_checkpoints" '
                        'ADD COLUMN "auto_review" BOOLEAN NOT NULL DEFAULT 0'
                    )
                )


def _migrate_project_schema(engine, *, backfill: bool = False) -> None:
    """Add the project boundary without changing legacy default-space semantics."""

    with engine.begin() as conn:
        conn.execute(text("""
            CREATE TABLE IF NOT EXISTS projects (
                id INTEGER PRIMARY KEY, name VARCHAR NOT NULL, slug VARCHAR NOT NULL,
                description VARCHAR NOT NULL DEFAULT '', status VARCHAR NOT NULL DEFAULT 'active',
                default_wiki_space_id INTEGER,
                dsh_workspace_id VARCHAR,
                workspace_dir VARCHAR NOT NULL DEFAULT '',
                created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
                updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP
            )
        """))
        conn.execute(text("CREATE UNIQUE INDEX IF NOT EXISTS ix_projects_slug ON projects(slug)"))
        conn.execute(text("CREATE INDEX IF NOT EXISTS ix_projects_status ON projects(status)"))

        additions = {
            "projects": {
                "dsh_workspace_id": "VARCHAR",
                "workspace_dir": "VARCHAR NOT NULL DEFAULT ''",
            },
            "wiki_spaces": {
                "scope": "VARCHAR NOT NULL DEFAULT 'project'",
                "project_id": "INTEGER",
                "namespace": "VARCHAR",
            },
            "requirements": {"project_id": "INTEGER", "source_filename": "VARCHAR"},
            "generation_tasks": {"project_id": "INTEGER"},
        }
        for table, columns in additions.items():
            existing = {
                str(row[1])
                for row in conn.execute(text(f'PRAGMA table_info("{table}")')).fetchall()
            }
            for name, definition in columns.items():
                if existing and name not in existing:
                    conn.execute(text(f'ALTER TABLE "{table}" ADD COLUMN "{name}" {definition}'))

        if not backfill:
            return
        spaces = conn.execute(
            text("SELECT id, name, slug, description, status, project_id FROM wiki_spaces WHERE scope = 'project' OR scope IS NULL")
        ).fetchall()
        for space in spaces:
            owner = conn.execute(
                text("SELECT id, slug FROM projects WHERE id = :id"), {"id": space.project_id}
            ).first() if space.project_id is not None else None
            project_id = owner.id if owner else conn.execute(
                text("SELECT id FROM projects WHERE slug = :slug"), {"slug": space.slug}
            ).scalar()
            if project_id is None:
                conn.execute(
                    text("""INSERT INTO projects
                        (name, slug, description, status, default_wiki_space_id, created_at, updated_at)
                        VALUES (:name, :slug, :description, :status, :space_id, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"""),
                    dict(name=space.name, slug=space.slug, description=space.description or "", status=space.status, space_id=space.id),
                )
                project_id = conn.execute(
                    text("SELECT id FROM projects WHERE slug = :slug"), {"slug": space.slug}
                ).scalar()
            conn.execute(
                text("UPDATE wiki_spaces SET scope = 'project', project_id = :project_id WHERE id = :space_id"),
                {"project_id": project_id, "space_id": space.id},
            )
            conn.execute(
                text("UPDATE projects SET default_wiki_space_id = COALESCE(default_wiki_space_id, :space_id) WHERE id = :project_id"),
                {"project_id": project_id, "space_id": space.id},
            )

            # Repair only the exact duplicate produced by the old backfill:
            # project `x-wiki` owns space `x-wiki`, while project `x` also
            # points at that space as its default.
            if not owner or owner.slug != space.slug:
                continue
            refs = conn.execute(
                text("SELECT id, slug FROM projects WHERE default_wiki_space_id = :space_id ORDER BY id"),
                {"space_id": space.id},
            ).fetchall()
            canonicals = [row for row in refs if row.id != owner.id and space.slug == f"{row.slug}-wiki"]
            if len(refs) < 2 or not canonicals:
                continue
            if len(refs) != 2 or len(canonicals) != 1:
                raise RuntimeError(f"ambiguous duplicate project for wiki space {space.id}")
            canonical = canonicals[0]
            other_spaces = conn.execute(
                text("SELECT COUNT(*) FROM wiki_spaces WHERE scope = 'project' AND project_id = :project_id AND id != :space_id"),
                {"project_id": owner.id, "space_id": space.id},
            ).scalar_one()
            if other_spaces:
                raise RuntimeError(f"duplicate project {owner.id} owns additional wiki spaces")

            duplicate_bindings = conn.execute(
                text("SELECT id, wiki_space_id, priority, enabled FROM project_wiki_bindings WHERE project_id = :project_id"),
                {"project_id": owner.id},
            ).fetchall()
            for binding in duplicate_bindings:
                existing = conn.execute(
                    text("SELECT id, priority, enabled FROM project_wiki_bindings WHERE project_id = :project_id AND wiki_space_id = :wiki_space_id"),
                    {"project_id": canonical.id, "wiki_space_id": binding.wiki_space_id},
                ).first()
                if existing and (existing.priority != binding.priority or bool(existing.enabled) != bool(binding.enabled)):
                    raise RuntimeError(f"conflicting shared wiki binding for project {canonical.id}")
                if existing:
                    conn.execute(text("DELETE FROM project_wiki_bindings WHERE id = :id"), {"id": binding.id})
                else:
                    conn.execute(text("UPDATE project_wiki_bindings SET project_id = :project_id WHERE id = :id"), {"project_id": canonical.id, "id": binding.id})

            duplicate_decisions = conn.execute(
                text("SELECT id, conflict_key, selected_page_id, selected_revision, decided_by, reason FROM project_knowledge_decisions WHERE project_id = :project_id"),
                {"project_id": owner.id},
            ).fetchall()
            for decision in duplicate_decisions:
                existing = conn.execute(
                    text("SELECT id, selected_page_id, selected_revision, decided_by, reason FROM project_knowledge_decisions WHERE project_id = :project_id AND conflict_key = :conflict_key"),
                    {"project_id": canonical.id, "conflict_key": decision.conflict_key},
                ).first()
                if existing and (
                    existing.selected_page_id,
                    existing.selected_revision,
                    existing.decided_by,
                    existing.reason,
                ) != (
                    decision.selected_page_id,
                    decision.selected_revision,
                    decision.decided_by,
                    decision.reason,
                ):
                    raise RuntimeError(f"conflicting knowledge decision for project {canonical.id}")
                if existing:
                    conn.execute(text("DELETE FROM project_knowledge_decisions WHERE id = :id"), {"id": decision.id})
                else:
                    conn.execute(text("UPDATE project_knowledge_decisions SET project_id = :project_id WHERE id = :id"), {"project_id": canonical.id, "id": decision.id})

            conn.execute(text("UPDATE requirements SET project_id = :canonical WHERE project_id = :duplicate"), {"canonical": canonical.id, "duplicate": owner.id})
            conn.execute(text("UPDATE generation_tasks SET project_id = :canonical WHERE project_id = :duplicate"), {"canonical": canonical.id, "duplicate": owner.id})
            conn.execute(text("UPDATE wiki_spaces SET project_id = :canonical WHERE id = :space_id"), {"canonical": canonical.id, "space_id": space.id})
            conn.execute(text("UPDATE projects SET default_wiki_space_id = :space_id WHERE id = :canonical"), {"canonical": canonical.id, "space_id": space.id})
            conn.execute(text("DELETE FROM projects WHERE id = :duplicate"), {"duplicate": owner.id})
        default_project = conn.execute(
            text("SELECT project_id FROM wiki_spaces WHERE slug = 'default'")
        ).scalar()
        if default_project is not None:
            conn.execute(text("UPDATE requirements SET project_id = :pid WHERE project_id IS NULL"), {"pid": default_project})
            conn.execute(text("""UPDATE generation_tasks SET project_id = COALESCE(
                (SELECT project_id FROM wiki_spaces WHERE wiki_spaces.id = generation_tasks.wiki_space_id),
                :pid) WHERE project_id IS NULL"""), {"pid": default_project})
        conn.execute(text("CREATE INDEX IF NOT EXISTS ix_wiki_spaces_project_id ON wiki_spaces(project_id)"))
        conn.execute(text("CREATE INDEX IF NOT EXISTS ix_wiki_spaces_scope ON wiki_spaces(scope)"))
        conn.execute(text("CREATE UNIQUE INDEX IF NOT EXISTS uq_wiki_spaces_shared_namespace ON wiki_spaces(namespace) WHERE scope = 'shared'"))


def _migrate_user_visibility_schema(engine) -> None:
    """Add project visibility and agent-conversation ownership columns.

    Follows the existing idempotent ``PRAGMA table_info`` + ``ALTER TABLE``
    pattern.  Every statement is safe to run on every ``create_app`` call:

    - ``projects.is_public`` defaults to 1 so existing projects stay visible;
    - ``agent_conversations.user_id`` is nullable, and only rows that are
      still NULL are ever backfilled.  New conversations always carry an
      explicit owner, so a repeated run can never reassign another user's
      chat to the bootstrap administrator.
    """

    with engine.begin() as conn:
        project_cols = conn.execute(text("PRAGMA table_info(projects)")).fetchall()
        if project_cols:
            project_names = {str(row[1]) for row in project_cols}
            if "is_public" not in project_names:
                conn.execute(
                    text(
                        "ALTER TABLE projects ADD COLUMN is_public BOOLEAN NOT NULL DEFAULT 1"
                    )
                )
            # Covers legacy rows written before the column existed as well as
            # any hand-edited NULLs; idempotent and never hides data.
            conn.execute(
                text("UPDATE projects SET is_public = 1 WHERE is_public IS NULL")
            )
            conn.execute(
                text("CREATE INDEX IF NOT EXISTS ix_projects_is_public ON projects(is_public)")
            )

        conv_cols = conn.execute(
            text("PRAGMA table_info(agent_conversations)")
        ).fetchall()
        if conv_cols:
            conv_names = {str(row[1]) for row in conv_cols}
            if "user_id" not in conv_names:
                conn.execute(
                    text(
                        "ALTER TABLE agent_conversations ADD COLUMN user_id INTEGER"
                    )
                )
            # Bootstrap admin owns pre-existing (ownerless) conversations:
            # the earliest administrator, or the earliest account if no admin
            # role exists yet.  Only NULL rows are touched, so a repeated run
            # can never reassign a conversation that already has an owner.
            user_cols = conn.execute(text("PRAGMA table_info(users)")).fetchall()
            admin_id = None
            if user_cols:
                admin_id = conn.execute(
                    text(
                        "SELECT id FROM users WHERE role = 'admin' ORDER BY id ASC LIMIT 1"
                    )
                ).scalar()
                if admin_id is None:
                    admin_id = conn.execute(
                        text("SELECT id FROM users ORDER BY id ASC LIMIT 1")
                    ).scalar()
            if admin_id is not None:
                conn.execute(
                    text(
                        "UPDATE agent_conversations SET user_id = :admin_id "
                        "WHERE user_id IS NULL"
                    ),
                    {"admin_id": int(admin_id)},
                )
            conn.execute(
                text(
                    "CREATE INDEX IF NOT EXISTS ix_agent_conversations_user_id "
                    "ON agent_conversations(user_id)"
                )
            )


def _migrate_agent_conversation_models(engine) -> None:
    """Repair legacy three-segment Agent model values (idempotent).

    The old UI built ``<local models.name>/<provider-model id>`` before
    sending it to DSH, e.g. ``DEEPSEEK/group/deepseek-flash``.  DSH needs
    ``magpie/group/deepseek-flash`` (GET /api/v1/models shows provider
    magpie for id group/deepseek-flash) and silently falls back to its
    default model for an unknown provider.

    Only values whose FIRST segment exactly matches a row in the local
    ``models`` table are considered dirty: that is the fingerprint of the
    old concatenation bug.  Hand-typed or already-correct values (including
    ``magpie/group/deepseek-flash`` and ``deepseek-official/deepseek-flash``)
    are never touched.  The row is only written when the value changes, so
    running init_db repeatedly is a no-op.
    """

    from app.services.agent_gateway import normalize_agent_model

    with engine.begin() as conn:
        conv_cols = conn.execute(
            text("PRAGMA table_info(agent_conversations)")
        ).fetchall()
        if not conv_cols or "model" not in {str(row[1]) for row in conv_cols}:
            return
        model_cols = conn.execute(text("PRAGMA table_info(models)")).fetchall()
        if not model_cols or "name" not in {str(row[1]) for row in model_cols}:
            return
        local_names = {
            str(row[0]).strip()
            for row in conn.execute(text("SELECT name FROM models")).fetchall()
            if str(row[0]).strip()
        }
        if not local_names:
            return
        rows = conn.execute(
            text("SELECT id, model FROM agent_conversations WHERE model IS NOT NULL")
        ).fetchall()
        for row_id, value in rows:
            text_value = str(value or "").strip()
            parts = text_value.split("/")
            if len(parts) < 3 or parts[0].strip() not in local_names:
                continue
            corrected = normalize_agent_model(text_value)
            if corrected == text_value:
                continue
            conn.execute(
                text(
                    "UPDATE agent_conversations SET model = :value WHERE id = :row_id"
                ),
                {"value": corrected, "row_id": row_id},
            )

def _migrate_external_wiki_schema(engine) -> None:
    """Create project_external_wikis table and index if not present."""
    with engine.begin() as conn:
        conn.execute(text("""
            CREATE TABLE IF NOT EXISTS project_external_wikis (
                id INTEGER PRIMARY KEY,
                project_id INTEGER NOT NULL UNIQUE,
                name VARCHAR NOT NULL DEFAULT '外部LLM知识库',
                base_url VARCHAR NOT NULL DEFAULT 'http://127.0.0.1:8091',
                external_project_id VARCHAR NOT NULL DEFAULT '',
                external_project_name VARCHAR NOT NULL DEFAULT '',
                top_k INTEGER NOT NULL DEFAULT 6,
                timeout_sec FLOAT NOT NULL DEFAULT 3.0,
                weight FLOAT NOT NULL DEFAULT 1.0,
                use_synonyms BOOLEAN NOT NULL DEFAULT 1,
                enabled BOOLEAN NOT NULL DEFAULT 1,
                created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
                updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY(project_id) REFERENCES projects(id)
            )
        """))
        conn.execute(text("CREATE UNIQUE INDEX IF NOT EXISTS uq_project_external_wikis_project_id ON project_external_wikis(project_id)"))


def _migrate_prompt_single_active(engine, *, create_index: bool = False) -> None:
    """Normalize legacy prompt rows and enforce one active non-generate row."""
    with engine.begin() as conn:
        table_exists = conn.execute(
            text(
                "SELECT 1 FROM sqlite_master "
                "WHERE type = 'table' AND name = 'prompt_templates'"
            )
        ).first()
        if not table_exists:
            return

        rows = conn.execute(
            text(
                "SELECT id, type FROM prompt_templates "
                "WHERE is_active = 1 AND type <> 'generate' "
                "ORDER BY type, updated_at DESC, id DESC"
            )
        ).fetchall()
        seen: set[str] = set()
        for row in rows:
            prompt_type = str(row[1])
            if prompt_type in seen:
                conn.execute(
                    text("UPDATE prompt_templates SET is_active = 0 WHERE id = :id"),
                    {"id": row[0]},
                )
            else:
                seen.add(prompt_type)

        if create_index:
            conn.execute(
                text(
                    "CREATE UNIQUE INDEX IF NOT EXISTS uq_prompt_templates_single_active "
                    "ON prompt_templates(type) "
                    "WHERE is_active = 1 AND type <> 'generate'"
                )
            )


def _safe_migration_version(version: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", version.strip()).strip("._-")
    return cleaned or "unknown"


def _has_business_tables(engine: Engine) -> bool:
    database = engine.url.database
    if database and database != ":memory:" and not Path(database).is_file():
        return False
    with engine.connect() as conn:
        row = conn.execute(
            text(
                "SELECT 1 FROM sqlite_master WHERE type='table' "
                "AND name NOT LIKE 'sqlite_%' "
                "AND name <> :migrations_table LIMIT 1"
            ),
            {"migrations_table": SCHEMA_MIGRATIONS_TABLE},
        ).first()
    return row is not None


def get_applied_migrations(engine: Engine | None = None) -> list[str]:
    """Return applied migration versions ordered by version ascending."""
    target_engine = engine if engine is not None else get_engine()
    with target_engine.connect() as conn:
        exists = conn.execute(
            text(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name=:table_name"
            ),
            {"table_name": SCHEMA_MIGRATIONS_TABLE},
        ).first()
        if exists is None:
            return []
        rows = conn.execute(
            text(
                f'SELECT version FROM "{SCHEMA_MIGRATIONS_TABLE}" ORDER BY version ASC'
            )
        ).fetchall()
    return [str(row[0]) for row in rows]


def _backup_db_before_versioned_migration(
    engine: Engine, target_version: str
) -> Path | None:
    """Create a non-overwriting SQLite snapshot before running versioned migrations."""
    database = engine.url.database
    if not database or database == ":memory:":
        return None
    db_path = Path(database)
    if not db_path.is_file():
        return None
    if not _has_business_tables(engine):
        return None

    safe_version = _safe_migration_version(target_version)
    backup_path = db_path.with_name(f"{db_path.name}.pre-migration-{safe_version}.bak")
    backup_path.parent.mkdir(parents=True, exist_ok=True)
    if backup_path.exists():
        return backup_path

    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{backup_path.name}.tmp-",
        dir=str(backup_path.parent),
    )
    os.close(fd)
    tmp_path = Path(tmp_name)
    try:
        with closing(sqlite3.connect(str(db_path), timeout=30.0)) as src, closing(
            sqlite3.connect(str(tmp_path), timeout=30.0)
        ) as dst:
            src.backup(dst)
        try:
            os.link(tmp_path, backup_path)
        except FileExistsError:
            pass
    finally:
        tmp_path.unlink(missing_ok=True)
    return backup_path


def run_versioned_migrations(
    engine: Engine | None = None,
    migrations: Sequence[MigrationEntry] | None = None,
    *,
    backup: bool = True,
) -> list[str]:
    """Ensure schema_migrations exists and execute unapplied migrations in order."""
    target_engine = engine if engine is not None else get_engine()
    with target_engine.begin() as conn:
        conn.execute(
            text(
                f"""
                CREATE TABLE IF NOT EXISTS "{SCHEMA_MIGRATIONS_TABLE}" (
                    version TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    applied_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP
                )
                """
            )
        )

    entries = VERSIONED_MIGRATIONS if migrations is None else migrations
    applied = set(get_applied_migrations(target_engine))
    pending = [
        (version, name, migration_fn)
        for version, name, migration_fn in entries
        if version not in applied
    ]
    if not pending:
        return []

    if backup:
        _backup_db_before_versioned_migration(target_engine, pending[0][0])

    newly_applied: list[str] = []
    for version, name, migration_fn in pending:
        # Execute migration first; on any exception, no row is recorded in
        # schema_migrations so the failed step will be retried on next run.
        migration_fn(target_engine)
        with target_engine.begin() as conn:
            conn.execute(
                text(
                    f'INSERT INTO "{SCHEMA_MIGRATIONS_TABLE}" (version, name) '
                    "VALUES (:version, :name)"
                ),
                {"version": version, "name": name},
            )
        newly_applied.append(version)
    return newly_applied


def _ensure_default_wiki_space(engine: Engine) -> None:
    """Ensure the compatibility default WikiSpace row exists for module 1 and legacy tasks."""
    with engine.begin() as conn:
        row = conn.execute(
            text('SELECT id FROM "wiki_spaces" WHERE slug = :slug'),
            {"slug": "default"},
        ).first()
        if row is None:
            conn.execute(
                text(
                    'INSERT INTO "wiki_spaces" '
                    '(name, slug, description, status, scope, created_at, updated_at) '
                    "VALUES (:name, :slug, :description, 'active', 'project', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"
                ),
                {
                    "name": "默认空间",
                    "slug": "default",
                    "description": "兼容旧数据与平台模块的默认空间",
                },
            )


def init_db() -> None:
    from app.models import agent_config, dshhub, entities, im, req_monitor  # noqa: F401

    engine = get_engine()
    is_fresh_db = not _has_business_tables(engine)
    _backup_before_case_migration(engine)
    # Clean legacy duplicate defaults before SQLModel.metadata.create_all
    # attempts to create the partial unique index on an existing database.
    _migrate_model_defaults(engine)
    _migrate_project_schema(engine)
    # Clean legacy multi-active prompt rows before create_all can encounter
    # the partial unique index on prompt_templates.
    _migrate_prompt_single_active(engine)
    SQLModel.metadata.create_all(engine)
    _ensure_default_wiki_space(engine)
    _migrate_prompt_single_active(engine, create_index=True)
    _migrate_project_schema(engine, backfill=True)
    _migrate_sqlite_columns(engine)
    _migrate_model_defaults(engine)
    _migrate_case_management_schema(engine)
    _migrate_test_design_schema(engine)
    _migrate_external_wiki_schema(engine)
    # Runs last so SQLModel.metadata.create_all has already created the
    # projects / users / agent_conversations tables on a fresh database.
    _migrate_user_visibility_schema(engine)
    # Runs after the visibility migration so the conversation table/columns
    # definitely exist; idempotent and offline (never calls DSH).
    _migrate_agent_conversation_models(engine)
    run_versioned_migrations(engine, backup=not is_fresh_db)


def get_session():
    with Session(get_engine()) as session:
        yield session


def reset_engine() -> None:
    global _engine
    if _engine is not None:
        _engine.dispose()
    _engine = None
