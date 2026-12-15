"""End-to-end tests for AI Requirement Monitor (REQ-MON-006..016)."""

from __future__ import annotations

import hashlib
import hmac
import io
import json
import sqlite3
import zipfile

import pytest
from docx import Document as DocxDocument
from fastapi.testclient import TestClient
from sqlmodel import Session, select

from app import config
from app.db import (
    _migrate_0008_req_monitor_core_tables,
    get_applied_migrations,
    get_engine,
    init_db,
)
from app.main import create_app
from app.models.entities import Requirement, RequirementBaseline
from app.models.req_monitor import MonitorChangeUnit, MonitorDocSection, MonitorReqSectionLink
from app.services.req_monitor.manifest import parse_manifest
from app.services.req_monitor.unpack import ArchiveSecurityError, unpack_archive


def _make_docx_bytes(
    *,
    sections: list[tuple[int, str, str]],
    revisions: list[tuple[str, str, str]],
) -> bytes:
    doc = DocxDocument()
    doc.add_heading("修订记录", level=1)
    tbl = doc.add_table(rows=1, cols=3)
    hdr = tbl.rows[0].cells
    hdr[0].text = "版本"
    hdr[1].text = "日期"
    hdr[2].text = "修订内容"
    for ver, dt, summary in revisions:
        row = tbl.add_row().cells
        row[0].text = ver
        row[1].text = dt
        row[2].text = summary

    for level, heading, body in sections:
        doc.add_heading(heading, level=level)
        if body:
            doc.add_paragraph(body)

    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


def _make_minimal_xlsx(rows: list[tuple[str, str]]) -> bytes:
    row_xml_parts = []
    for idx, (col1, col2) in enumerate(rows, start=1):
        row_xml_parts.append(
            f'<row r="{idx}">'
            f'<c r="A{idx}" t="inlineStr"><is><t>{col1}</t></is></c>'
            f'<c r="B{idx}" t="inlineStr"><is><t>{col2}</t></is></c>'
            f"</row>"
        )
    sheet_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        f"<sheetData>{''.join(row_xml_parts)}</sheetData></worksheet>"
    )
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("xl/worksheets/sheet1.xml", sheet_xml)
    return buf.getvalue()


def _make_zip_bundle(entries: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, data in entries.items():
            zf.writestr(name, data)
    return buf.getvalue()


def test_migration_0008_idempotent(tmp_app_data):
    init_db()
    engine = get_engine()
    assert "0008_req_monitor_core_tables" in get_applied_migrations(engine)
    _migrate_0008_req_monitor_core_tables(engine)

    with sqlite3.connect(config.DB_PATH) as conn:
        tables = {
            row[0]
            for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
    expected = {
        "monitor_configs",
        "monitor_deliveries",
        "monitor_documents",
        "monitor_doc_sections",
        "monitor_change_units",
        "monitor_manifest_items",
        "monitor_req_snapshots",
        "monitor_req_change_links",
        "monitor_req_section_links",
    }
    assert expected.issubset(tables)


def test_archive_security_and_manifest_parsers(tmp_app_data):
    # Path traversal blocked
    evil_zip = _make_zip_bundle({"../../etc/passwd": b"root"})
    with pytest.raises(ArchiveSecurityError):
        unpack_archive(evil_zip, "evil.zip")

    # GBK-encoded Chinese filename decoded cleanly (genuine non-UTF8 ZipInfo)
    gbk_name_bytes = "V1.0/需求规格说明书.md".encode("gbk")
    placeholder = "V1.0/" + ("x" * (len(gbk_name_bytes) - 8)) + ".md"
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr(placeholder, "# 1 概述\n正文内容".encode("utf-8"))
    raw_zip = buf.getvalue().replace(placeholder.encode("ascii"), gbk_name_bytes)
    files, _logs = unpack_archive(raw_zip, "gbk.zip")
    assert files[0].doc_identity == "需求规格说明书.md"
    assert files[0].doc_type == "REQUIREMENT"

    # XLSX manifest parsing (skips header, deduplicates keys)
    xlsx_bytes = _make_minimal_xlsx(
        [
            ("Jira单号", "交付说明"),
            ("PRJ-101", "新增告警订阅规则"),
            ("PRJ-101", "重复行应跳过"),
            ("PRJ-102", "修复行情推送重复缺陷"),
        ]
    )
    items, logs = parse_manifest(xlsx_bytes, "交付清单.xlsx")
    assert [i.jira_key for i in items] == ["PRJ-101", "PRJ-102"]
    assert any("已跳过" in lg for lg in logs)


def test_two_version_end_to_end_diff_baseline_and_manual_correction(tmp_app_data):
    client = TestClient(create_app())

    # Version 1.0.0 (first version -> fulltext mode, generates section_lineage_id)
    v1_docx = _make_docx_bytes(
        sections=[
            (1, "1 功能需求", "系统总体功能说明。"),
            (2, "1.1 告警订阅", "支持用户订阅行情延迟告警。"),
            (2, "1.2 订单风控", "下单前进行资金充足率检查，单笔限额 100 万元。"),
        ],
        revisions=[("V1.0.0", "2026-10-01", "初始版本，新增告警订阅与订单风控")],
    )
    v1_manifest = "Jira单号,说明\nPRJ-101,告警订阅功能\nPRJ-102,订单风控检查\n"
    bundle_v1 = _make_zip_bundle(
        {
            "V1.0.0/交付清单.csv": v1_manifest.encode("utf-8"),
            "V1.0.0/需求规格说明书.docx": v1_docx,
        }
    )

    up1 = client.post(
        "/api/req-monitor/deliveries/upload?wait=true",
        files={"file": ("V1.0.0.zip", bundle_v1, "application/zip")},
        data={"version": "V1.0.0", "skip_jira": "true", "use_llm": "false"},
    )
    assert up1.status_code == 201, up1.text
    d1 = up1.json()
    assert d1["status"] == "DONE"
    assert d1["evidence_mode"] == "fulltext"
    assert d1["summary_counts"]["first_import"] == 2
    pver1_id = d1["platform_version_id"]

    # Check citations & requirement timeline
    ov1 = client.get(f"/api/req-monitor/versions/{pver1_id}/overview").json()
    assert len(ov1["snapshots"]) == 2
    assert all(s["change_class"] == "first_import" for s in ov1["snapshots"])
    snap_101 = next(s for s in ov1["snapshots"] if s["jira_key"] == "PRJ-101")
    assert snap_101["platform_req_id"] is not None

    # Manually edit PRJ-101 title to verify skip_manual_edited lock
    req_101_id = snap_101["platform_req_id"]
    patched = client.patch(
        f"/api/requirements/{req_101_id}",
        json={"title": "人工锁定标题：告警订阅"},
    )
    assert patched.status_code == 200
    assert "title" in patched.json()["manual_edited_fields"]

    # Re-sync V1.0.0 from SYNCING and verify manual title is preserved
    retried = client.post(
        f"/api/req-monitor/deliveries/{d1['id']}/retry?wait=true",
        json={"from_stage": "SYNCING"},
    )
    assert retried.status_code == 200
    assert client.get(f"/api/requirements/{req_101_id}").json()["title"] == "人工锁定标题：告警订阅"

    # Version 1.1.0:
    # - 1.1 告警订阅 modified (PRJ-101 claims it)
    # - 1.2 订单风控 untouched -> PRJ-102 absent from manifest -> continued
    # - 1.3 清算对账 added without Jira -> unclaimed change unit!
    v2_docx = _make_docx_bytes(
        sections=[
            (1, "1 功能需求", "系统总体功能说明。"),
            (2, "1.1 告警订阅", "支持用户订阅行情延迟告警，新增静默期与多渠道通知。"),
            (2, "1.2 订单风控", "下单前进行资金充足率检查，单笔限额 100 万元。"),
            (2, "1.3 清算对账", "每日收盘后自动生成清算对账单并校验资金平账。"),
        ],
        revisions=[
            ("V1.0.0", "2026-10-01", "初始版本，新增告警订阅与订单风控"),
            ("V1.1.0", "2026-11-01", "更新 1.1 告警订阅静默期"),
        ],
    )
    v2_manifest = "Jira单号,说明\nPRJ-101,告警订阅新增静默期与多渠道通知\nPRJ-201,修复导出文件乱码缺陷\n"
    bundle_v2 = _make_zip_bundle(
        {
            "V1.1.0/交付清单.csv": v2_manifest.encode("utf-8"),
            "V1.1.0/需求规格说明书.docx": v2_docx,
        }
    )

    up2 = client.post(
        "/api/req-monitor/deliveries/upload?wait=true",
        files={"file": ("V1.1.0.zip", bundle_v2, "application/zip")},
        data={"version": "V1.1.0", "skip_jira": "true", "use_llm": "false"},
    )
    assert up2.status_code == 201, up2.text
    d2 = up2.json()
    assert d2["status"] == "DONE"
    assert d2["evidence_mode"] == "diff"
    assert d2["base_delivery_id"] == d1["id"]

    ov2 = client.get(f"/api/req-monitor/versions/{d2['platform_version_id']}/overview").json()
    snaps_by_key = {s["jira_key"]: s for s in ov2["snapshots"]}
    assert snaps_by_key["PRJ-101"]["change_class"] == "modified"
    assert snaps_by_key["PRJ-102"]["change_class"] == "continued"
    assert snaps_by_key["PRJ-201"]["requirement_type"] == "bugfix"
    assert snaps_by_key["PRJ-201"]["change_class"] == "added"

    # Unclaimed change 1.3 清算对账 discovered & converted into a requirement
    unclaimed = client.get(f"/api/req-monitor/deliveries/{d2['id']}/unclaimed").json()
    assert any("清算对账" in u["heading_path"] for u in unclaimed)
    target_cu = next(u for u in unclaimed if "清算对账" in u["heading_path"])

    created_from_cu = client.post(
        f"/api/req-monitor/deliveries/{d2['id']}/unclaimed/{target_cu['id']}/create-requirement",
        json={"title": "补充：清算对账功能", "requirement_type": "feature", "external_key": "PRJ-202"},
    )
    assert created_from_cu.status_code == 200
    assert created_from_cu.json()["requirement_id"] > 0

    # Manual section link correction writes back to RequirementBaseline
    diff_data = client.get(f"/api/req-monitor/deliveries/{d2['id']}/diff").json()
    req_doc = next(doc for doc in diff_data["documents"] if doc["doc_type"] == "REQUIREMENT")
    md_resp = client.get(f"/api/req-monitor/deliveries/{d2['id']}/documents/{req_doc['id']}/markdown")
    assert md_resp.status_code == 200
    secs = md_resp.json()["sections"]
    sub_sec = next(s for s in secs if "告警订阅" in s["heading_path"])

    upd_sec = client.put(
        f"/api/req-monitor/deliveries/{d2['id']}/snapshots/{snaps_by_key['PRJ-101']['id']}/sections",
        json={"section_ids": [sub_sec["id"]]},
    )
    assert upd_sec.status_code == 200
    assert upd_sec.json()["linked_section_ids"] == [sub_sec["id"]]

    with Session(get_engine()) as session:
        bl = session.exec(
            select(RequirementBaseline).where(RequirementBaseline.jira_key == "PRJ-101")
        ).first()
        assert bl is not None
        assert sub_sec["section_lineage_id"] in json.loads(bl.section_lineage_ids_json)


def test_artifactory_webhook_and_cross_project_isolation(tmp_app_data, monkeypatch):
    monkeypatch.setattr(config, "AUTH_ENABLED", True)
    client = TestClient(create_app())

    setup = client.post(
        "/api/auth/setup",
        json={"username": "admin", "display_name": "Admin", "password": "AdminPassword!123"},
        headers={"Origin": "http://testserver"},
    )
    assert setup.status_code in (200, 201)
    csrf = client.cookies.get(config.AUTH_CSRF_COOKIE_NAME) or ""
    headers = {"Origin": "http://testserver", "X-CSRF-Token": csrf}

    p1 = client.post("/api/projects", json={"name": "ProjA", "slug": "proja", "is_public": True}, headers=headers).json()["id"]
    p2 = client.post("/api/projects", json={"name": "ProjB", "slug": "projb", "is_public": False}, headers=headers).json()["id"]

    # Configure Artifactory secret for ProjA
    cfg_res = client.put(
        f"/api/req-monitor/config?project_id={p1}",
        json={
            "enabled": True,
            "artifactory_repo": "releases",
            "version_regex": r"(V\d+\.\d+\.\d+)",
            "webhook_secret": "top-secret-hmac",
            "quiet_window_minutes": 5,
        },
        headers=headers,
    )
    assert cfg_res.status_code == 200
    assert cfg_res.json()["has_webhook_secret"] is True

    # Invalid webhook signature -> 401
    hook_body = json.dumps({"data": {"repo_key": "releases", "path": "product/V3.1.0/pkg.zip"}}).encode("utf-8")
    bad_hook = client.post(
        f"/api/req-monitor/webhook/artifactory?project_id={p1}",
        content=hook_body,
        headers={"X-Artifactory-Signature": "sha256=deadbeef"},
    )
    assert bad_hook.status_code == 401

    # Valid HMAC webhook -> creates STABILIZING delivery
    sig = hmac.new(b"top-secret-hmac", hook_body, hashlib.sha256).hexdigest()
    good_hook = client.post(
        f"/api/req-monitor/webhook/artifactory?project_id={p1}",
        content=hook_body,
        headers={"X-Artifactory-Signature": f"sha256={sig}"},
    )
    assert good_hook.status_code == 200, good_hook.text
    did = good_hook.json()["delivery_id"]
    assert good_hook.json()["version"] == "V3.1.0"
    assert good_hook.json()["status"] == "STABILIZING"

    # Cross-project access to ProjA's delivery from ProjB context -> 404
    cross = client.get(f"/api/req-monitor/deliveries/{did}?project_id={p2}")
    assert cross.status_code == 404
