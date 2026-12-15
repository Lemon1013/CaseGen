"""Live LLM E2E verification script for AI Requirement Monitor (REQ-MON-018).

Runs the real monitor pipeline with ``use_llm=True`` against the Personal Blog
System demo packages (V1.0.0 baseline fulltext + V1.1.0 incremental diff) using
the already-configured default model in CaseGen.

Never prints or persists API keys or gateway URLs.

Usage:
    .\\backend\\.venv\\Scripts\\python.exe tools/req_monitor_eval/run_live_llm_check.py --project-name 竞价测试
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
BACKEND_ROOT = REPO_ROOT / "backend"
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from sqlmodel import Session, col, select  # noqa: E402

from app.db import get_engine, init_db  # noqa: E402
from app.models.entities import ModelConfig, Requirement  # noqa: E402
from app.models.req_monitor import (  # noqa: E402
    MonitorChangeUnit,
    MonitorDelivery,
    MonitorReqChangeLink,
    MonitorReqSnapshot,
)
from scripts.seed_blog_e2e_demo import seed_blog_e2e_demo  # noqa: E402


def _inspect_active_model(session: Session, model_id: int | None) -> tuple[dict[str, Any], int | None]:
    prev_default_id: int | None = None
    existing_default = session.exec(
        select(ModelConfig).where(ModelConfig.is_default == True)  # noqa: E712
    ).first()
    if existing_default is not None:
        prev_default_id = int(existing_default.id or 0)

    target: ModelConfig | None = None
    if model_id is not None:
        target = session.get(ModelConfig, model_id)
        if target is None:
            raise ValueError(f"Model id={model_id} not found")
        if existing_default and existing_default.id != target.id:
            existing_default.is_default = False
            session.add(existing_default)
        target.is_default = True
        session.add(target)
        session.commit()
        session.refresh(target)
    else:
        target = existing_default or session.exec(
            select(ModelConfig).order_by(col(ModelConfig.id).desc())
        ).first()

    if target is None:
        raise RuntimeError("数据库中未找到任何已配置模型，请先在「模型配置」页面完成配置")

    meta = {
        "id": int(target.id or 0),
        "name": target.name,
        "model_name": target.model_name,
        "protocol": getattr(target, "protocol", "chat_completions"),
        "is_default": bool(target.is_default),
    }
    return meta, prev_default_id


def _restore_default_model(session: Session, prev_default_id: int | None, used_model_id: int) -> None:
    if prev_default_id is None or prev_default_id == used_model_id:
        return
    for row in session.exec(select(ModelConfig).where(ModelConfig.is_default == True)).all():  # noqa: E712
        row.is_default = row.id == prev_default_id
        session.add(row)
    prev = session.get(ModelConfig, prev_default_id)
    if prev is not None:
        prev.is_default = True
        session.add(prev)
    session.commit()


def _snapshot_report(session: Session, delivery_id: int, keys: tuple[str, ...]) -> dict[str, Any]:
    snaps = {
        s.jira_key: s
        for s in session.exec(
            select(MonitorReqSnapshot).where(MonitorReqSnapshot.delivery_id == delivery_id)
        ).all()
    }
    units_by_id = {
        int(u.id or 0): u
        for u in session.exec(
            select(MonitorChangeUnit).where(MonitorChangeUnit.delivery_id == delivery_id)
        ).all()
    }
    out: dict[str, Any] = {}
    for key in keys:
        snap = snaps.get(key)
        if snap is None:
            continue
        summary = json.loads(snap.summary_json or "{}")
        links = list(
            session.exec(
                select(MonitorReqChangeLink).where(MonitorReqChangeLink.snapshot_id == snap.id)
            ).all()
        )
        matched_headings = [
            f"[{units_by_id[lnk.change_unit_id].doc_type}] {units_by_id[lnk.change_unit_id].heading_path} ({lnk.relation})"
            for lnk in links
            if lnk.change_unit_id in units_by_id
        ]
        req = session.get(Requirement, snap.platform_req_id) if snap.platform_req_id else None
        out[key] = {
            "requirement_type": snap.requirement_type,
            "change_class": snap.change_class,
            "evidence_mode": snap.evidence_mode,
            "confidence": snap.confidence,
            "title": snap.title,
            "summary": summary.get("summary", ""),
            "acceptance_criteria": summary.get("acceptance_criteria", []),
            "test_focus": summary.get("test_focus", []),
            "gaps": summary.get("gaps", []),
            "citations_count": len(summary.get("citations") or []),
            "matched_change_units": matched_headings,
            "focus_tags": json.loads(req.focus_tags_json) if req else [],
        }
    return out


def run_live_llm_check(*, project_name: str, model_id: int | None) -> dict[str, Any]:
    init_db()
    engine = get_engine()
    prev_default_id: int | None = None
    model_meta: dict[str, Any] = {}

    with Session(engine) as session:
        model_meta, prev_default_id = _inspect_active_model(session, model_id)

    try:
        seed_res = seed_blog_e2e_demo(
            project_name=project_name,
            import_to_db=True,
            use_llm=True,
        )
    finally:
        if model_id is not None:
            with Session(engine) as session:
                _restore_default_model(session, prev_default_id, int(model_meta["id"]))

    d100_id = int(seed_res["deliveries"]["V1.0.0"]["delivery_id"])
    d110_id = int(seed_res["deliveries"]["V1.1.0"]["delivery_id"])

    with Session(engine) as session:
        d100 = session.get(MonitorDelivery, d100_id)
        d110 = session.get(MonitorDelivery, d110_id)
        assert d100 is not None and d110 is not None

        d100_logs = json.loads(d100.parse_logs_json or "[]")
        d110_logs = json.loads(d110.parse_logs_json or "[]")

        return {
            "model": model_meta,
            "project_id": seed_res["project_id"],
            "project_name": seed_res["project_name"],
            "LIVE-MON-LLM-01_V1.0.0_fulltext": {
                "stage_metrics_ms": json.loads(d100.stage_metrics_json or "{}"),
                "llm_logs": [ln for ln in d100_logs if "LLM" in ln or "降级" in ln],
                "samples": _snapshot_report(session, d100_id, ("BLOG-101", "BLOG-104")),
            },
            "LIVE-MON-LLM-02_&_03_V1.1.0_diff": {
                "stage_metrics_ms": json.loads(d110.stage_metrics_json or "{}"),
                "llm_logs": [ln for ln in d110_logs if "LLM" in ln or "降级" in ln],
                "snapshot_classes": seed_res["deliveries"]["V1.1.0"]["snapshot_classes"],
                "unclaimed_headings": seed_res["deliveries"]["V1.1.0"]["unclaimed_headings"],
                "samples": _snapshot_report(
                    session, d110_id, ("BLOG-101", "BLOG-105", "BLOG-106", "BLOG-107")
                ),
            },
        }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="使用已配置真实模型执行需求监控 E2E 实测")
    parser.add_argument("--project-name", type=str, default="竞价测试", help="目标项目名称")
    parser.add_argument("--model-id", type=int, default=None, help="可选指定 ModelConfig.id")
    args = parser.parse_args(argv)

    report = run_live_llm_check(project_name=args.project_name, model_id=args.model_id)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
