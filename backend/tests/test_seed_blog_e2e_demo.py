"""Tests for Personal Blog System E2E demo data seeder (REQ-MON-017)."""

from __future__ import annotations

import json

from sqlmodel import Session, select

from app import config
from app.db import get_engine, init_db
from app.models.entities import (
    DeliveryVersion,
    GenerationTask,
    Project,
    Requirement,
    ReviewResult,
    TestCase,
)
from app.models.req_monitor import MonitorChangeUnit, MonitorDelivery, MonitorReqSnapshot
from scripts.seed_blog_e2e_demo import seed_blog_e2e_demo


def test_seed_blog_e2e_demo_full_and_idempotent(tmp_app_data, monkeypatch):
    monkeypatch.setattr(config, "REQ_MONITOR_DIR", tmp_app_data / "req_monitor")
    init_db()
    engine = get_engine()

    with Session(engine) as session:
        other_project = session.exec(select(Project).where(Project.slug == "default")).first()
        if other_project is None:
            other_project = Project(name="默认空间", slug="default", status="active", is_public=True)
            session.add(other_project)
            session.flush()
        target_project = Project(name="竞价测试", slug="space-bidding", status="active", is_public=True)
        session.add(target_project)
        session.commit()
        session.refresh(other_project)
        session.refresh(target_project)
        other_id = int(other_project.id or 0)
        target_id = int(target_project.id or 0)

    out_dir = tmp_app_data / "blog_archives"
    first_res = seed_blog_e2e_demo(
        project_id=target_id,
        output_dir=out_dir,
        import_to_db=True,
    )

    assert first_res["imported"] is True
    assert first_res["project_id"] == target_id
    assert (out_dir / "blog-V1.0.0.zip").is_file()
    assert (out_dir / "blog-V1.1.0.zip").is_file()

    v100_meta = first_res["deliveries"]["V1.0.0"]
    v110_meta = first_res["deliveries"]["V1.1.0"]
    assert v100_meta["evidence_mode"] == "fulltext"
    assert v110_meta["evidence_mode"] == "diff"
    assert v110_meta["base_delivery_id"] == v100_meta["delivery_id"]

    classes = v110_meta["snapshot_classes"]
    assert classes["BLOG-101"] == "modified"
    assert classes["BLOG-105"] == "added"
    assert classes["BLOG-106"] == "added"
    assert classes["BLOG-107"] == "added"
    assert classes["BLOG-102"] == "continued"
    assert classes["BLOG-103"] == "continued_doc_changed"
    assert classes["BLOG-108"] == "removed"

    assert any("护眼深色配色切换" in h for h in v110_meta["unclaimed_headings"])

    # Verify idempotency: running a second time keeps exact stable counts & isolation
    second_res = seed_blog_e2e_demo(
        project_name="竞价测试",
        output_dir=out_dir,
        import_to_db=True,
    )
    assert second_res["seeded_tasks"] == 3
    assert second_res["seeded_reviews"] == 3
    assert second_res["seeded_cases"] == 6

    with Session(engine) as session:
        versions = list(
            session.exec(select(DeliveryVersion).where(DeliveryVersion.project_id == target_id)).all()
        )
        assert {v.name for v in versions} == {"V1.0.0", "V1.1.0", "V1.2.0"}

        reqs = list(session.exec(select(Requirement).where(Requirement.project_id == target_id)).all())
        req_types = {r.requirement_type for r in reqs}
        assert req_types == {"feature", "bugfix"}

        # Ensure other project remained untouched
        assert list(session.exec(select(DeliveryVersion).where(DeliveryVersion.project_id == other_id)).all()) == []
        assert list(session.exec(select(MonitorDelivery).where(MonitorDelivery.project_id == other_id)).all()) == []

        tasks = list(
            session.exec(select(GenerationTask).where(GenerationTask.project_id == target_id)).all()
        )
        assert len(tasks) == 3
        assert len(list(session.exec(select(ReviewResult)).all())) == 3
        assert len(list(session.exec(select(TestCase)).all())) == 6

        v110_snaps = list(
            session.exec(
                select(MonitorReqSnapshot).where(
                    MonitorReqSnapshot.delivery_id == second_res["deliveries"]["V1.1.0"]["delivery_id"]
                )
            ).all()
        )
        assert len(v110_snaps) == 8
        unclaimed_units = list(
            session.exec(
                select(MonitorChangeUnit).where(
                    MonitorChangeUnit.delivery_id == second_res["deliveries"]["V1.1.0"]["delivery_id"],
                    MonitorChangeUnit.is_unclaimed == True,  # noqa: E712
                )
            ).all()
        )
        assert len(unclaimed_units) >= 2
        summary_counts = json.loads(
            session.get(
                MonitorDelivery, second_res["deliveries"]["V1.1.0"]["delivery_id"]
            ).summary_counts_json
        )
        assert summary_counts["unclaimed"] >= 2
