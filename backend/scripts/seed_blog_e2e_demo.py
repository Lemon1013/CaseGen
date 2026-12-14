"""Idempotent E2E demo data builder & importer for Personal Blog System (REQ-MON-017).

Builds realistic delivery archives (.zip containing fixed-format .xlsx manifest,
Word .docx requirement specification with structured revision history table, and
Markdown interface / design docs), runs them through CaseGen's real requirement
monitor pipeline inside the target project workspace (default: ``竞价测试``),
and seeds downstream planning versions, generation tasks, AI reviews, and
finalized test cases for full end-to-end demonstration.

Usage (from repository root):
    .\\backend\\.venv\\Scripts\\python.exe backend/scripts/seed_blog_e2e_demo.py --project-name 竞价测试
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import sys
import zipfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape as xml_escape

BACKEND_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = BACKEND_ROOT.parent
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from docx import Document as DocxDocument  # noqa: E402
from sqlmodel import Session, col, select  # noqa: E402

from app.db import get_engine, init_db  # noqa: E402
from app.models.entities import (  # noqa: E402
    CaseDraft,
    DeliveryVersion,
    GenerationTask,
    Project,
    Requirement,
    RequirementBaseline,
    ReviewResult,
    TaskEvent,
    TestCase,
    TestCaseOperationLog,
    WikiSpace,
)
from app.models.req_monitor import (  # noqa: E402
    MonitorChangeUnit,
    MonitorConfig,
    MonitorDelivery,
    MonitorDocSection,
    MonitorDocument,
    MonitorManifestItem,
    MonitorReqChangeLink,
    MonitorReqSectionLink,
    MonitorReqSnapshot,
)
from app.services.req_monitor.pipeline import run_delivery_pipeline  # noqa: E402
from app.services.req_monitor.storage import (  # noqa: E402
    get_blob_storage,
    make_version_key,
    sha256_bytes,
)

DEMO_VERSION_NAMES = ("V1.0.0", "V1.1.0", "V1.2.0")
DEMO_EXTERNAL_PREFIX = "BLOG-"
SAFE_JIRA_BASE = "https://jira.example.invalid"
SAFE_ARTIFACTORY_BASE = "https://artifactory.example.invalid"


def _utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _col_letter(col_idx: int) -> str:
    letters = []
    n = col_idx + 1
    while n > 0:
        n, rem = divmod(n - 1, 26)
        letters.append(chr(65 + rem))
    return "".join(reversed(letters))


def build_xlsx_bytes(rows: list[tuple[str, ...]]) -> bytes:
    """Build a standard OOXML .xlsx workbook using stdlib zipfile (no openpyxl dependency)."""
    row_xml_parts: list[str] = []
    for r_idx, row in enumerate(rows, start=1):
        cells_xml = []
        for c_idx, val in enumerate(row):
            ref = f"{_col_letter(c_idx)}{r_idx}"
            cells_xml.append(
                f'<c r="{ref}" t="inlineStr"><is><t>{xml_escape(str(val))}</t></is></c>'
            )
        row_xml_parts.append(f'<row r="{r_idx}">{"".join(cells_xml)}</row>')

    sheet_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        f"<sheetData>{''.join(row_xml_parts)}</sheetData>"
        "</worksheet>"
    )
    content_types_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/xl/workbook.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
        '<Override PartName="/xl/worksheets/sheet1.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
        "</Types>"
    )
    rels_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" '
        'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" '
        'Target="xl/workbook.xml"/>'
        "</Relationships>"
    )
    workbook_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        '<sheets><sheet name="交付清单" sheetId="1" r:id="rId1"/></sheets>'
        "</workbook>"
    )
    workbook_rels_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" '
        'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" '
        'Target="worksheets/sheet1.xml"/>'
        "</Relationships>"
    )

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", content_types_xml)
        zf.writestr("_rels/.rels", rels_xml)
        zf.writestr("xl/workbook.xml", workbook_xml)
        zf.writestr("xl/_rels/workbook.xml.rels", workbook_rels_xml)
        zf.writestr("xl/worksheets/sheet1.xml", sheet_xml)
    return buf.getvalue()


@dataclass(frozen=True, slots=True)
class DocSectionSpec:
    level: int
    heading: str
    paragraphs: tuple[str, ...]
    table: tuple[tuple[str, ...], ...] | None = None


def build_docx_bytes(
    *,
    doc_title: str,
    revisions: list[tuple[str, str, str, str, str]],
    sections: list[DocSectionSpec],
) -> bytes:
    """Build a structured Word .docx specification with a revision history table."""
    doc = DocxDocument()
    doc.add_heading(doc_title, level=0)

    doc.add_heading("修订记录", level=1)
    rev_table = doc.add_table(rows=1, cols=5)
    headers = ("版本号", "日期", "修订人", "涉及章节", "修订说明")
    for idx, label in enumerate(headers):
        rev_table.rows[0].cells[idx].text = label
    for row_vals in revisions:
        cells = rev_table.add_row().cells
        for idx, val in enumerate(row_vals):
            cells[idx].text = val

    for sec in sections:
        doc.add_heading(sec.heading, level=sec.level)
        for para in sec.paragraphs:
            doc.add_paragraph(para)
        if sec.table:
            cols = len(sec.table[0])
            tbl = doc.add_table(rows=len(sec.table), cols=cols)
            for r_idx, row_vals in enumerate(sec.table):
                for c_idx, val in enumerate(row_vals):
                    tbl.rows[r_idx].cells[c_idx].text = val

    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


def _build_zip_bytes(entries: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, data in entries.items():
            zf.writestr(name, data)
    return buf.getvalue()


def _v100_archive_bytes() -> bytes:
    """Construct V1.0.0 baseline Personal Blog System delivery package."""
    manifest_xlsx = build_xlsx_bytes(
        [
            ("单号", "变更备注说明"),
            ("BLOG-101", "文章发布与Markdown编辑器基础能力"),
            ("BLOG-102", "标签归类与多级分类树管理"),
            ("BLOG-103", "账号认证与双因素令牌登录"),
            ("BLOG-104", "修复归档页分页游标重复记录缺陷"),
            ("BLOG-108", "友情链接互换与页脚站点展示"),
        ]
    )

    spec_docx = build_docx_bytes(
        doc_title="轻量个人主页软件工程基线文档",
        revisions=[
            ("V1.0.0", "2026-10-15", "林知行", "1, 2.1-2.4", "建立基线版本，覆盖撰稿、分类、双因素登录、归档分页修复与友情链接展示"),
        ],
        sections=[
            DocSectionSpec(
                level=1,
                heading="1 总体目标与角色矩阵",
                paragraphs=(
                    "为创作者提供轻量化、可私有化部署的内容创作与阅读门户，支持站内检索与多端响应式排版。",
                    "核心角色分为访客读者、专栏作者与系统管理员三类，权限边界清晰隔离。",
                ),
                table=(
                    ("角色", "权限范围", "认证要求"),
                    ("访客读者", "浏览公开内容、按分类与主题筛选阅读", "无需鉴权"),
                    ("专栏作者", "撰写草稿、发布正文、配置栏目归属", "密文口令 + 动态码"),
                    ("系统管理员", "维护平台基础参数、运维安全与全局数据", "动态码强校验"),
                ),
            ),
            DocSectionSpec(
                level=1,
                heading="2 核心功能模块",
                paragraphs=("以下章节定义基线核心模块的业务规则与验收约束。",),
            ),
            DocSectionSpec(
                level=2,
                heading="2.1 文章发布与Markdown编辑器",
                paragraphs=(
                    "作者可在双栏 Markdown 编辑器中撰写正文并实时预览渲染效果，支持代码块高亮与目录大纲提取。",
                    "V1.0.0 仅支持手动点击「保存草稿」或「立即发布」，发布后生成永久静态访问路径（Slug）。",
                ),
                table=(
                    ("字段", "约束规则", "异常处理"),
                    ("标题", "必填，长度 2~120 字符，自动去除首尾空白", "超长或为空阻断提交并提示"),
                    ("正文 Markdown", "必填，最大支持 100,000 字符", "超限提示拆分连载"),
                    ("Slug 别名", "仅允许小写字母、数字与连字符，站内唯一", "冲突时自动追加短随机后缀"),
                ),
            ),
            DocSectionSpec(
                level=2,
                heading="2.2 标签归类与多级分类树管理",
                paragraphs=(
                    "支持最多 3 级嵌套分类目录树（技术专栏 / 工程实践 / 读书随笔），每篇允许绑定 1 个主分类与最多 5 个横向标签。",
                    "删除存在子分类的非空节点前，系统校验并拦截删除操作，要求先迁移或清空挂载内容。",
                ),
            ),
            DocSectionSpec(
                level=2,
                heading="2.3 账号认证与双因素令牌登录",
                paragraphs=(
                    "运维人员与作者登录必须提供高强度口令（至少 10 位含大小写字母与数字）并校验基于时间的一次性双因素令牌（TOTP 6 位动态码）。",
                    "登录成功后签发 HttpOnly 会话凭证，默认有效期为 24 小时，支持主动注销踢出当前设备。",
                ),
            ),
            DocSectionSpec(
                level=2,
                heading="2.4 友情链接互换与页脚站点展示",
                paragraphs=(
                    "支持站点管理员录入合作伙伴的友情链接名称、站点图标与跳转地址，审批启用后统一渲染在全站页脚导航区。",
                    "友情链接支持拖拽调整展示权重与一键下线失效站点。",
                ),
            ),
        ],
    )

    interface_md = """# 接口规约

## 1.1 文章创作与归档分页接口（BLOG-101 / BLOG-104）

- `POST /api/v1/articles`：提交标题、Markdown 正文、分类 ID 与标签列表，返回 `article_id` 与永久 Slug。
- `GET /api/v1/articles?cursor=<ts_id>&limit=20`：采用 `(published_at DESC, id DESC)` 复合游标分页，修复仅按时间戳排序导致的跨页重复记录问题。

## 1.2 分类树与标签接口（BLOG-102）

- `GET /api/v1/categories/tree`：返回完整三级分类树与关联计数。
- `POST /api/v1/tags`：幂等创建或复用已有标签（忽略大小写去重）。
"""

    design_md = """# 架构与存储概要设计

## 1.1 撰稿存储与归档游标设计（BLOG-101 / BLOG-104）

- 核心实体：`articles`（索引 `(status, published_at DESC, id DESC)`）、`categories`（`parent_id` + 深度字段 `depth <= 3`）、`tags` 与 `article_tags` 关联表。
- 归档分页修复：将原先单一 `OFFSET` 改为基于 `(published_at, id)` 联合比较的 Keyset 游标查询，并发新增写操作下翻页零重复、零漏行。
"""

    return _build_zip_bytes(
        {
            "交付清单_V1.0.0.xlsx": manifest_xlsx,
            "个人博客_需求规格.docx": spec_docx,
            "个人博客_接口文档.md": interface_md.encode("utf-8"),
            "个人博客_概要设计.md": design_md.encode("utf-8"),
        }
    )


def _v110_archive_bytes() -> bytes:
    """Construct V1.1.0 incremental delivery package designed to trigger all diff classes."""
    # Note: Revision table & remarks carefully keep vocabulary isolated from 2.3 and 2.5
    # so deterministic offline matching classifies BLOG-103 as continued_doc_changed
    # and keeps section 2.5 (dark palette & scroll progress) as unclaimed!
    manifest_xlsx = build_xlsx_bytes(
        [
            ("单号", "变更备注说明"),
            ("BLOG-101", "文章发布与Markdown编辑器新增定时发布与草稿自动保存"),
            ("BLOG-105", "新增评论审核队列与敏感词反垃圾过滤"),
            ("BLOG-106", "修复草稿自动保存导致外链图片丢失缺陷"),
            ("BLOG-107", "修复RSS订阅XML特殊字符转义异常缺陷"),
        ]
    )

    spec_docx = build_docx_bytes(
        doc_title="轻量个人主页软件工程基线文档",
        revisions=[
            ("V1.0.0", "2026-10-15", "林知行", "1, 2.1-2.4", "建立基线版本，覆盖撰稿、分类、双因素登录、归档分页修复与友情链接展示"),
            ("V1.1.0", "2026-12-05", "陈思远", "2.1, 2.4", "BLOG-101 定时发布与自动保存；BLOG-105 评论审核敏感词；BLOG-106 修复草稿丢图；BLOG-107 修复 RSS XML 转义"),
        ],
        sections=[
            DocSectionSpec(
                level=1,
                heading="1 总体目标与角色矩阵",
                paragraphs=(
                    "为创作者提供轻量化、可私有化部署的内容创作与阅读门户，支持站内检索与多端响应式排版。",
                    "核心角色分为访客读者、专栏作者与系统管理员三类，权限边界清晰隔离。",
                ),
                table=(
                    ("角色", "权限范围", "认证要求"),
                    ("访客读者", "浏览公开内容、按分类与主题筛选阅读", "无需鉴权"),
                    ("专栏作者", "撰写草稿、发布正文、配置栏目归属", "密文口令 + 动态码"),
                    ("系统管理员", "维护平台基础参数、运维安全与全局数据", "动态码强校验"),
                ),
            ),
            DocSectionSpec(
                level=1,
                heading="2 核心功能模块",
                paragraphs=("以下章节定义基线核心模块的业务规则与验收约束。",),
            ),
            DocSectionSpec(
                level=2,
                heading="2.1 文章发布与Markdown编辑器",
                paragraphs=(
                    "作者可在双栏 Markdown 编辑器中撰写正文并实时预览渲染效果，支持代码块高亮与目录大纲提取。",
                    "【V1.1.0 变更 BLOG-101】新增定时发布调度与 30 秒草稿自动保存机制：作者可设定未来任意整点或分钟触发自动上线，草稿版本与正式已发布正文严格分表隔离。",
                    "【V1.1.0 修复 BLOG-106】草稿自动保存序列化载荷时，完整保留第三方图床外链图片 Markdown 语法与宽高属性，禁止静默清空未经转存的图片节点，并在网络恢复后幂等合并本地快照。",
                    "【V1.1.0 修复 BLOG-107】全站 RSS 订阅（/rss.xml）生成引擎对标题、摘要与正文中的 `&`、`<>`、引号等 XML 特殊字符执行标准 CDATA 包裹与实体转义，确保 Feed 阅读器零解析报错。",
                ),
                table=(
                    ("功能项", "V1.1.0 规则约束", "异常与边界处理"),
                    ("定时发布时间", "必须严格晚于当前服务端 UTC 时间至少 60 秒", "早于或等于当前时间直接拦截并返回 422"),
                    ("草稿自动保存", "每 30 秒静默触发一次差异提交，保留外链图片节点", "断网期间暂存本地，重连后按版本号防覆盖合并"),
                    ("RSS XML 输出", "摘要与正文使用 UTF-8 XML 转义与 CDATA 封装", "含非法控制字符时过滤 0x00-0x08 保留合规文本"),
                ),
            ),
            DocSectionSpec(
                level=2,
                heading="2.2 标签归类与多级分类树管理",
                paragraphs=(
                    "支持最多 3 级嵌套分类目录树（技术专栏 / 工程实践 / 读书随笔），每篇允许绑定 1 个主分类与最多 5 个横向标签。",
                    "删除存在子分类的非空节点前，系统校验并拦截删除操作，要求先迁移或清空挂载内容。",
                ),
            ),
            DocSectionSpec(
                level=2,
                heading="2.3 账号认证与双因素令牌登录",
                paragraphs=(
                    "运维人员与作者登录必须提供高强度口令（至少 10 位含大小写字母与数字）并校验基于时间的一次性双因素令牌（TOTP 6 位动态码）。",
                    "登录成功后签发 HttpOnly 会话凭证，默认有效期为 24 小时，支持主动注销踢出当前设备。",
                    "配套 8 组一次性备用救援口令用于手机遗失应急验证；若同一账户连续 5 次验签失败则触发 15 分钟冷却锁定并向安全审计日志写入异地风险告警。",
                ),
            ),
            # Note: 2.4 "友情链接互换与页脚站点展示" intentionally removed in V1.1.0 -> BLOG-108 removed!
            DocSectionSpec(
                level=2,
                heading="2.4 评论审核队列与敏感词反垃圾过滤",
                paragraphs=(
                    "【V1.1.0 新增 BLOG-105】所有访客提交的评论默认进入「待审核队列（pending）」，经站点管理员或作者审核通过（approved）后方可公开展示。",
                    "内置 DFA 前缀树敏感词词库与链接密度反垃圾规则：命中高危违禁词直接拒绝写入并提示原因；单 IP 每分钟提交超过 5 条评论自动触发 429 频控拦截并折叠疑似广告灌水内容。",
                ),
                table=(
                    ("审核状态", "触发条件", "前端可见性"),
                    ("pending", "新提交评论默认态（未命中高危词）", "仅提交者本地气泡可见提示待审核"),
                    ("approved", "后台审核通过或可信白名单作者发布", "全站访客可见并参与计数"),
                    ("rejected", "命中违禁敏感词或人工驳回垃圾广告", "彻底隐藏，返回明确违规提示"),
                ),
            ),
            DocSectionSpec(
                level=2,
                heading="2.5 护眼深色配色切换与顶部滚动进度指示",
                paragraphs=(
                    "桌面端与移动端页面统一引入浅色、深色双套 CSS 主题变量体系，遵循浏览器 prefers-color-scheme 偏好实时切换夜间护眼对比度。",
                    "视图顶部悬停显示 2px 线性阅读进度指示条，随垂直滚动位置平滑插值更新百分比，手工选中的主题模式写入浏览器本地持久化偏好。",
                ),
            ),
        ],
    )

    interface_md = """# 接口规约

## 1.1 文章创作与归档分页接口（BLOG-101 / BLOG-104）

- `POST /api/v1/articles`：提交标题、Markdown 正文、分类 ID 与标签列表，返回 `article_id` 与永久 Slug。
- `GET /api/v1/articles?cursor=<ts_id>&limit=20`：采用 `(published_at DESC, id DESC)` 复合游标分页，修复仅按时间戳排序导致的跨页重复记录问题。

## 1.2 分类树与标签接口（BLOG-102）

- `GET /api/v1/categories/tree`：返回完整三级分类树与关联计数。
- `POST /api/v1/tags`：幂等创建或复用已有标签（忽略大小写去重）。

## 1.3 定时发布、草稿自动保存与 RSS XML 订阅接口（BLOG-101 / BLOG-106 / BLOG-107）

- `PUT /api/v1/articles/{id}/draft`：30 秒草稿自动保存专用接口，接收结构化 Markdown 与外链图片清单字段 `external_images`，严禁遗漏未转存外链图片 URL。
- `POST /api/v1/articles/{id}/schedule`：设置 `scheduled_publish_at`（ISO8601 UTC 时间），校验必须晚于当前时间 >= 60s。
- `GET /rss.xml`：输出 `application/rss+xml; charset=utf-8`，对标题和摘要执行标准 XML 实体转义与 `<![CDATA[...]]>` 包裹。

## 1.4 评论审核与反垃圾接口（BLOG-105）

- `POST /api/v1/articles/{id}/comments`：提交访客评论，实时运行敏感词 DFA 与 IP 限流（5 次/分钟），合规评论入库为 `pending` 状态进入审核队列。
- `POST /api/v1/comments/{comment_id}/audit`：管理员审核动作（`approve` / `reject`），并记录审核原因。
"""

    design_md = """# 架构与存储概要设计

## 1.1 撰稿存储与归档游标设计（BLOG-101 / BLOG-104）

- 核心实体：`articles`（索引 `(status, published_at DESC, id DESC)`）、`categories`（`parent_id` + 深度字段 `depth <= 3`）、`tags` 与 `article_tags` 关联表。
- 归档分页修复：将原先单一 `OFFSET` 改为基于 `(published_at, id)` 联合比较的 Keyset 游标查询，并发新增写操作下翻页零重复、零漏行。

## 1.2 定时调度、草稿防丢图与评论反垃圾设计（BLOG-101 / BLOG-105 / BLOG-106 / BLOG-107）

- 定时发布：使用 `scheduled_publish_jobs` 任务表配合每 15 秒扫描队列，确保幂等切换状态并刷新站点地图与 RSS Feed 缓存。
- 外链图片防丢图：`article_drafts` 单独保存完整 AST/Markdown 源码与外链图片白名单校验，取消不安全的同步抓图覆盖草稿字段行为。
- 评论审核流水线：入口经过 `RateLimiter(5/min/ip) -> DFASensitiveFilter -> CommentQueue(pending)`，审核通过后异步通知订阅作者。
"""

    return _build_zip_bytes(
        {
            "交付清单_V1.1.0.xlsx": manifest_xlsx,
            "个人博客_需求规格.docx": spec_docx,
            "个人博客_接口文档.md": interface_md.encode("utf-8"),
            "个人博客_概要设计.md": design_md.encode("utf-8"),
        }
    )


def generate_demo_archives(output_dir: Path) -> dict[str, Path]:
    """Write V1.0.0 and V1.1.0 delivery zip archives to ``output_dir``."""
    output_dir.mkdir(parents=True, exist_ok=True)
    v100_path = output_dir / "blog-V1.0.0.zip"
    v110_path = output_dir / "blog-V1.1.0.zip"
    v100_path.write_bytes(_v100_archive_bytes())
    v110_path.write_bytes(_v110_archive_bytes())
    return {"V1.0.0": v100_path, "V1.1.0": v110_path}


def _resolve_target_project(session: Session, *, project_id: int | None, project_name: str) -> Project:
    if project_id is not None:
        proj = session.get(Project, project_id)
        if proj is None:
            raise ValueError(f"未找到 project_id={project_id} 的项目空间")
        return proj
    proj = session.exec(select(Project).where(Project.name == project_name)).first()
    if proj is None:
        raise ValueError(f"未找到名称为 {project_name!r} 的项目空间，请先在项目管理中确认空间名称")
    return proj


def _ensure_project_wiki_space(session: Session, project: Project) -> int:
    if project.default_wiki_space_id:
        ws = session.get(WikiSpace, project.default_wiki_space_id)
        if ws is not None:
            return int(ws.id or 0)
    ws = session.exec(
        select(WikiSpace).where(WikiSpace.project_id == project.id).order_by(col(WikiSpace.id).asc())
    ).first()
    if ws is not None and ws.id is not None:
        if not project.default_wiki_space_id:
            project.default_wiki_space_id = ws.id
            session.add(project)
            session.commit()
        return int(ws.id)
    now = _utcnow()
    ws = WikiSpace(
        name=f"{project.name}知识库",
        slug=f"wiki-proj-{project.id}",
        description="演示空间默认 Wiki 知识库",
        status="active",
        scope="project",
        project_id=project.id,
        created_at=now,
        updated_at=now,
    )
    session.add(ws)
    session.flush()
    project.default_wiki_space_id = ws.id
    session.add(project)
    session.commit()
    return int(ws.id or 0)


def _upsert_demo_monitor_config(session: Session, project_id: int) -> MonitorConfig:
    cfg = session.exec(select(MonitorConfig).where(MonitorConfig.project_id == project_id)).first()
    now = _utcnow()
    if cfg is None:
        cfg = MonitorConfig(
            project_id=project_id,
            enabled=False,
            artifactory_url=SAFE_ARTIFACTORY_BASE,
            artifactory_repo="blog-releases",
            path_pattern="blog-system/V*/blog-*.zip",
            version_regex=r"(V?\d+\.\d+\.\d+)",
            quiet_window_minutes=5,
            jira_url=SAFE_JIRA_BASE,
            jira_auth_type="pat",
            jira_removed_statuses_json=json.dumps(["Won't Do", "Rejected", "Cancelled"], ensure_ascii=False),
            noise_headings_json=json.dumps(["目录", "修订记录", "变更记录", "版本历史"], ensure_ascii=False),
            diff_similarity_threshold=0.45,
            first_version_top_k=10,
            low_confidence_threshold=0.6,
            low_confidence_tag="AI待确认",
            gitlab_enabled=False,
            notify_webhook_url="",
            created_at=now,
            updated_at=now,
        )
        session.add(cfg)
        session.commit()
        session.refresh(cfg)
    else:
        # Fill non-secret placeholder URLs if empty, keeping offline safety flags off.
        if not cfg.jira_url:
            cfg.jira_url = SAFE_JIRA_BASE
        if not cfg.artifactory_url:
            cfg.artifactory_url = SAFE_ARTIFACTORY_BASE
        if not cfg.artifactory_repo:
            cfg.artifactory_repo = "blog-releases"
        if not cfg.path_pattern:
            cfg.path_pattern = "blog-system/V*/blog-*.zip"
        cfg.enabled = False
        cfg.gitlab_enabled = False
        cfg.notify_webhook_url = ""
        cfg.updated_at = now
        session.add(cfg)
        session.commit()
        session.refresh(cfg)
    return cfg


def _cleanup_existing_demo_data(session: Session, project_id: int) -> None:
    """Idempotently remove previously seeded Blog E2E demo rows inside ``project_id`` only."""
    deliveries = list(
        session.exec(
            select(MonitorDelivery).where(
                MonitorDelivery.project_id == project_id,
                col(MonitorDelivery.version).in_(DEMO_VERSION_NAMES),
            )
        ).all()
    )
    delivery_ids = [int(d.id) for d in deliveries if d.id is not None]

    demo_versions = list(
        session.exec(
            select(DeliveryVersion).where(
                DeliveryVersion.project_id == project_id,
                col(DeliveryVersion.name).in_(DEMO_VERSION_NAMES),
            )
        ).all()
    )
    version_ids = [int(v.id) for v in demo_versions if v.id is not None]

    # Collect demo requirements by version_id or BLOG-* external_key within this project.
    reqs = list(
        session.exec(
            select(Requirement).where(Requirement.project_id == project_id)
        ).all()
    )
    target_req_ids = [
        int(r.id)
        for r in reqs
        if r.id is not None
        and (
            r.version_id in version_ids
            or (r.external_key or "").upper().startswith(DEMO_EXTERNAL_PREFIX)
        )
    ]

    # Clean monitor deliveries & children first (Clear snapshot FK before requirements).
    if delivery_ids:
        snaps = list(
            session.exec(
                select(MonitorReqSnapshot).where(col(MonitorReqSnapshot.delivery_id).in_(delivery_ids))
            ).all()
        )
        snap_ids = [int(s.id) for s in snaps if s.id is not None]
        if snap_ids:
            for lnk in session.exec(
                select(MonitorReqChangeLink).where(col(MonitorReqChangeLink.snapshot_id).in_(snap_ids))
            ).all():
                session.delete(lnk)
            for lnk in session.exec(
                select(MonitorReqSectionLink).where(col(MonitorReqSectionLink.snapshot_id).in_(snap_ids))
            ).all():
                session.delete(lnk)
        for s in snaps:
            session.delete(s)
        for u in session.exec(
            select(MonitorChangeUnit).where(col(MonitorChangeUnit.delivery_id).in_(delivery_ids))
        ).all():
            session.delete(u)
        for sec in session.exec(
            select(MonitorDocSection).where(col(MonitorDocSection.delivery_id).in_(delivery_ids))
        ).all():
            session.delete(sec)
        for doc in session.exec(
            select(MonitorDocument).where(col(MonitorDocument.delivery_id).in_(delivery_ids))
        ).all():
            session.delete(doc)
        for mi in session.exec(
            select(MonitorManifestItem).where(col(MonitorManifestItem.delivery_id).in_(delivery_ids))
        ).all():
            session.delete(mi)
        for d in deliveries:
            session.delete(d)

    # Clean RequirementBaseline rows for BLOG-* keys in this project.
    for bl in session.exec(
        select(RequirementBaseline).where(
            RequirementBaseline.project_id == project_id,
            col(RequirementBaseline.jira_key).startswith(DEMO_EXTERNAL_PREFIX),
        )
    ).all():
        session.delete(bl)

    # Clean downstream tasks, drafts, reviews, test cases & op logs for target requirements.
    if target_req_ids:
        tasks = list(
            session.exec(
                select(GenerationTask).where(col(GenerationTask.requirement_id).in_(target_req_ids))
            ).all()
        )
        task_ids = [int(t.id) for t in tasks if t.id is not None]
        if task_ids:
            for t in tasks:
                if t.finalized_draft_id is not None:
                    t.finalized_draft_id = None
                    session.add(t)
            session.flush()
            for rr in session.exec(
                select(ReviewResult).where(col(ReviewResult.task_id).in_(task_ids))
            ).all():
                session.delete(rr)
            for ev in session.exec(
                select(TaskEvent).where(col(TaskEvent.task_id).in_(task_ids))
            ).all():
                session.delete(ev)
            for dr in session.exec(
                select(CaseDraft).where(col(CaseDraft.task_id).in_(task_ids))
            ).all():
                session.delete(dr)
            for t in tasks:
                session.delete(t)

        tcs = list(
            session.exec(
                select(TestCase).where(col(TestCase.requirement_id).in_(target_req_ids))
            ).all()
        )
        tc_ids = [int(c.id) for c in tcs if c.id is not None]
        if tc_ids:
            for log in session.exec(
                select(TestCaseOperationLog).where(col(TestCaseOperationLog.test_case_id).in_(tc_ids))
            ).all():
                session.delete(log)
        for tc in tcs:
            session.delete(tc)

        for r in reqs:
            if r.id in target_req_ids:
                session.delete(r)

    for ver in demo_versions:
        session.delete(ver)

    session.commit()


def _create_and_run_delivery(
    *,
    project_id: int,
    config_id: int | None,
    version: str,
    archive_filename: str,
    archive_bytes: bytes,
    base_delivery_id: int | None = None,
    use_llm: bool = False,
) -> MonitorDelivery:
    storage = get_blob_storage()
    archive_key = make_version_key(project_id, version, "raw", archive_filename)
    storage.put_bytes(archive_key, archive_bytes, content_type="application/zip")

    with Session(get_engine()) as session:
        delivery = MonitorDelivery(
            project_id=project_id,
            config_id=config_id,
            version=version,
            trigger_source="manual_upload",
            archive_filename=archive_filename,
            archive_key=archive_key,
            sha256=sha256_bytes(archive_bytes),
            status="DETECTED",
            base_delivery_id=base_delivery_id,
            evidence_mode="diff" if base_delivery_id is not None else "fulltext",
            skip_jira=True,
            use_llm=bool(use_llm),
        )
        session.add(delivery)
        session.commit()
        session.refresh(delivery)
        delivery_id = int(delivery.id or 0)

    run_delivery_pipeline(delivery_id, from_stage="DOWNLOADING")

    with Session(get_engine()) as session:
        finished = session.get(MonitorDelivery, delivery_id)
        if finished is None:
            raise RuntimeError(f"Delivery {delivery_id} disappeared after pipeline execution")
        if finished.status != "DONE":
            raise RuntimeError(
                f"流水线执行失败 ({version}): status={finished.status}, "
                f"failed_stage={finished.failed_stage}, error={finished.error_message}"
            )
        return finished


def _enrich_versions_and_seed_downstream(
    session: Session,
    *,
    project: Project,
    wiki_space_id: int,
) -> dict[str, Any]:
    now = _utcnow()
    v100 = session.exec(
        select(DeliveryVersion).where(
            DeliveryVersion.project_id == project.id,
            DeliveryVersion.name == "V1.0.0",
        )
    ).first()
    v110 = session.exec(
        select(DeliveryVersion).where(
            DeliveryVersion.project_id == project.id,
            DeliveryVersion.name == "V1.1.0",
        )
    ).first()

    if v100 is not None:
        v100.status = "released"
        v100.target_date = "2026-10-15"
        v100.released_at = datetime(2026, 10, 15, 18, 0, 0)
        v100.description = (
            "个人博客系统 V1.0.0 基线发布：包含 Markdown 文章发布、多级分类标签、"
            "双因素令牌登录、友情链接管理及归档游标分页修复。"
        )
        v100.artifact_url = f"{SAFE_ARTIFACTORY_BASE}/artifactory/blog-releases/blog-system/V1.0.0/blog-V1.0.0.zip"
        v100.requirement_links_json = json.dumps(
            [
                {"label": "Jira V1.0.0 需求看板", "url": f"{SAFE_JIRA_BASE}/projects/BLOG/versions/10000"},
                {"label": "基线制品下载包", "url": f"{SAFE_ARTIFACTORY_BASE}/blog-releases/V1.0.0"},
            ],
            ensure_ascii=False,
        )
        v100.defect_links_json = json.dumps(
            [{"label": "V1.0.0 缺陷过滤器", "url": f"{SAFE_JIRA_BASE}/issues/?jql=project=BLOG+AND+fixVersion=V1.0.0+AND+issuetype=Bug"}],
            ensure_ascii=False,
        )
        v100.updated_at = now
        session.add(v100)

    if v110 is not None:
        v110.status = "testing"
        v110.target_date = "2026-12-05"
        v110.description = (
            "个人博客系统 V1.1.0 增量版本：新增定时发布/30秒草稿自动保存、评论审核反垃圾队列，"
            "修复草稿丢图与 RSS XML 转义缺陷（含认证恢复码未关联改动与深色模式未报备章节演示）。"
        )
        v110.artifact_url = f"{SAFE_ARTIFACTORY_BASE}/artifactory/blog-releases/blog-system/V1.1.0/blog-V1.1.0.zip"
        v110.requirement_links_json = json.dumps(
            [{"label": "Jira V1.1.0 迭代需求池", "url": f"{SAFE_JIRA_BASE}/projects/BLOG/versions/10100"}],
            ensure_ascii=False,
        )
        v110.defect_links_json = json.dumps(
            [{"label": "V1.1.0 待验证缺陷单", "url": f"{SAFE_JIRA_BASE}/issues/?jql=project=BLOG+AND+fixVersion=V1.1.0+AND+issuetype=Bug"}],
            ensure_ascii=False,
        )
        v110.updated_at = now
        session.add(v110)

    # Add manual planning version V1.2.0 to showcase mixed manual + monitored versions.
    v120 = DeliveryVersion(
        project_id=int(project.id or 0),
        name="V1.2.0",
        description="个人博客系统 V1.2.0 手工规划版本：全站全文检索与移动端代码块适配计划。",
        status="planning",
        target_date="2027-01-20",
        source="manual",
        requirement_links_json=json.dumps(
            [{"label": "Jira V1.2.0 规划里程碑", "url": f"{SAFE_JIRA_BASE}/projects/BLOG/versions/10200"}],
            ensure_ascii=False,
        ),
        defect_links_json=json.dumps(
            [{"label": "移动端缺陷追踪", "url": f"{SAFE_JIRA_BASE}/browse/BLOG-202"}],
            ensure_ascii=False,
        ),
        created_at=now,
        updated_at=now,
    )
    session.add(v120)
    session.flush()

    manual_reqs = [
        Requirement(
            project_id=project.id,
            version_id=v120.id,
            external_key="BLOG-201",
            title="全站文章全文检索与阅读目录大纲锚点导航",
            description=(
                "支持基于 SQLite FTS5 / 倒排索引的标题+正文高亮检索，并在长文阅读页右侧自动生成跟随滚动的层级目录锚点导航。"
            ),
            focus_tags_json=json.dumps(["全文检索", "目录大纲", "V1.2规划"], ensure_ascii=False),
            requirement_type="feature",
            status="active",
            requirement_links_json=json.dumps(
                [{"label": "BLOG-201", "url": f"{SAFE_JIRA_BASE}/browse/BLOG-201"}],
                ensure_ascii=False,
            ),
            defect_links_json="[]",
            created_at=now,
            updated_at=now,
        ),
        Requirement(
            project_id=project.id,
            version_id=v120.id,
            external_key="BLOG-202",
            title="修复移动端代码块横向滚动遮挡悬浮返回顶部按钮缺陷",
            description=(
                "修复窄屏（<= 414px）浏览器中超长代码片段横向溢出容器并遮挡右下角悬浮按钮的问题，调整 overflow-x 与 z-index 层级。"
            ),
            focus_tags_json=json.dumps(["缺陷", "移动端适配", "样式回归"], ensure_ascii=False),
            requirement_type="bugfix",
            status="active",
            requirement_links_json="[]",
            defect_links_json=json.dumps(
                [{"label": "BLOG-202", "url": f"{SAFE_JIRA_BASE}/browse/BLOG-202"}],
                ensure_ascii=False,
            ),
            created_at=now,
            updated_at=now,
        ),
    ]
    for mr in manual_reqs:
        session.add(mr)
    session.flush()

    # Ensure external Jira links are populated cleanly on synced V1.0.0 & V1.1.0 requirements too.
    synced_reqs = list(
        session.exec(
            select(Requirement).where(
                Requirement.project_id == project.id,
                col(Requirement.version_id).in_(
                    [vid for vid in (v100.id if v100 else None, v110.id if v110 else None) if vid]
                ),
            )
        ).all()
    )
    req_by_ver_key: dict[tuple[int, str], Requirement] = {}
    for req in synced_reqs:
        key = (req.external_key or "").strip().upper()
        if req.version_id and key:
            req_by_ver_key[(int(req.version_id), key)] = req
            if req.requirement_type == "bugfix":
                req.defect_links_json = json.dumps(
                    [{"label": key, "url": f"{SAFE_JIRA_BASE}/browse/{key}"}],
                    ensure_ascii=False,
                )
            else:
                req.requirement_links_json = json.dumps(
                    [{"label": key, "url": f"{SAFE_JIRA_BASE}/browse/{key}"}],
                    ensure_ascii=False,
                )
            session.add(req)

    # Seed downstream GenerationTask, CaseDraft, ReviewResult, and finalized TestCase rows on V1.1.0.
    downstream_specs = [
        {
            "key": "BLOG-101",
            "task_status": "finalized",
            "review_score": 92,
            "review_summary": "用例完整覆盖定时发布调度窗口、30秒自动保存与非法过去时间边界拦截。",
            "cases": [
                (
                    "TC-BLOG-101-01",
                    "文章定时发布到达预定时间后准时上线且出现在归档首页",
                    "P0",
                    "## 前置条件\n- 作者已登录编辑器并完成标题与 Markdown 正文编写\n\n## 操作步骤\n1. 选择「定时发布」，设定 2 分钟后的 UTC 时间并提交。\n2. 立即访问游客首页与 `/rss.xml`。\n3. 等待调度任务触发后再次刷新首页。\n\n## 预期结果\n- 到达预定时间前文章状态为 `scheduled`，访客不可见。\n- 调度触发后文章状态转为 `published`，出现在列表首位。",
                ),
                (
                    "TC-BLOG-101-02",
                    "编辑器每30秒自动保存草稿并与已发布线上版本严格隔离",
                    "P1",
                    "## 前置条件\n- 已存在一篇线上已发布文章（版本 v1）\n\n## 操作步骤\n1. 打开编辑页修改正文但保持未发布，停留 35 秒。\n2. 检查访客端看到的线上文章内容。\n3. 刷新编辑器页查看草稿恢复内容。\n\n## 预期结果\n- `PUT /api/v1/articles/{id}/draft` 自动保存成功，访客端仍展示旧版正式内容。\n- 刷新编辑器后可恢复最新草稿段落。",
                ),
                (
                    "TC-BLOG-101-03",
                    "设定早于当前时间60秒内的定时发布时间被边界校验拦截",
                    "P2",
                    "## 前置条件\n- 作者打开定时发布弹窗\n\n## 操作步骤\n1. 输入当前系统时间之前 1 分钟或未来 30 秒的时间戳并提交。\n\n## 预期结果\n- 接口返回 HTTP 422 参数校验错误，提示须晚于当前时间至少 60 秒，任务不入库。",
                ),
            ],
        },
        {
            "key": "BLOG-105",
            "task_status": "finalized",
            "review_score": 89,
            "review_summary": "覆盖访客评论默认进入 pending、管理员审核通过放行与 DFA 敏感词/频控拦截。",
            "cases": [
                (
                    "TC-BLOG-105-01",
                    "访客提交合规评论默认进入待审核队列，审核通过后全站可见",
                    "P0",
                    "## 前置条件\n- 文章处于已发布状态且开启评论功能\n\n## 操作步骤\n1. 访客提交不含违禁词的正常评论。\n2. 其他匿名访客刷新文章详情页。\n3. 管理员在审核队列点击「通过」。\n\n## 预期结果\n- 评论初始状态为 `pending`，其他访客不可见。\n- 审核动作完成后状态流转为 `approved`，全站展示且评论数 +1。",
                ),
                (
                    "TC-BLOG-105-02",
                    "命中DFA敏感词与单IP每分钟超5次评论频控时阻断写入",
                    "P1",
                    "## 前置条件\n- 敏感词词库已加载高危广告词\n\n## 操作步骤\n1. 提交包含高危敏感词的评论正文。\n2. 同一 IP 在 60 秒内连续提交第 6 条正常评论。\n\n## 预期结果\n- 敏感词评论直接拒绝并提示违规原因。\n- 第 6 次请求返回 HTTP 429 频控提示，不进入审核队列。",
                ),
            ],
        },
        {
            "key": "BLOG-106",
            "task_status": "reviewed",
            "review_score": 86,
            "review_summary": "精准回归草稿自动保存后外链图片 URL 丢失问题与断网重连合并保护。",
            "cases": [
                (
                    "TC-BLOG-106-01",
                    "草稿自动保存序列化后完整保留外链图片Markdown与尺寸属性",
                    "P0",
                    "## 前置条件\n- 编辑器正文中插入至少 2 张第三方图床外链图片（https://cdn.example.invalid/demo.png）\n\n## 操作步骤\n1. 继续输入文本触发一次 30 秒自动保存。\n2. 模拟短暂断网修改另一段落，恢复网络后再触发一次保存并刷新页面。\n\n## 预期结果\n- 服务端 `external_images` 与 Markdown 正文中的外链图片节点完整保留无丢失。\n- 重新打开草稿时图片可正常渲染。",
                ),
            ],
        },
    ]

    seeded_tasks = 0
    seeded_reviews = 0
    seeded_cases = 0

    if v110 is not None and v110.id is not None:
        v110_id = int(v110.id)
        for spec in downstream_specs:
            req = req_by_ver_key.get((v110_id, spec["key"]))
            if req is None or req.id is None:
                continue

            draft_md_blocks = [
                f"### {ck}: {ctitle}\n**优先级**: {cprio}\n\n{cbody}"
                for ck, ctitle, cprio, cbody in spec["cases"]
            ]
            draft_md = f"# {req.external_key} {req.title} 测试用例草稿\n\n" + "\n\n---\n\n".join(draft_md_blocks)

            task = GenerationTask(
                requirement_id=int(req.id),
                project_id=project.id,
                wiki_space_id=wiki_space_id,
                status=spec["task_status"],
                generation_granularity="standard",
                test_dimensions_json=json.dumps(["positive", "negative", "boundary"]),
                created_at=now,
                updated_at=now,
            )
            session.add(task)
            session.flush()
            seeded_tasks += 1

            draft = CaseDraft(
                task_id=int(task.id or 0),
                version=1,
                content_md=draft_md,
                prompt_version_ref="demo-seed-v1",
                created_at=now,
            )
            session.add(draft)
            session.flush()

            if spec["task_status"] == "finalized":
                task.finalized_draft_id = draft.id
                task.finalized_at = now
                session.add(task)

            session.add(
                TaskEvent(
                    task_id=int(task.id or 0),
                    step="completed",
                    message=f"已完成 AI 用例生成与独立评审（评分 {spec['review_score']}）",
                    detail_json=json.dumps({"score": spec["review_score"]}, ensure_ascii=False),
                    created_at=now,
                )
            )
            session.add(
                ReviewResult(
                    task_id=int(task.id or 0),
                    draft_id=int(draft.id or 0),
                    score=spec["review_score"],
                    verdict="pass",
                    payload_json=json.dumps(
                        {
                            "score": spec["review_score"],
                            "verdict": "pass",
                            "summary": spec["review_summary"],
                            "missing_scenarios": [],
                            "suggestions": ["建议补充并发定时发布压测场景"],
                        },
                        ensure_ascii=False,
                    ),
                    created_at=now,
                )
            )
            seeded_reviews += 1

            for ck, ctitle, cprio, cbody in spec["cases"]:
                tc = TestCase(
                    requirement_id=int(req.id),
                    case_key=ck,
                    title=ctitle,
                    content_md=cbody,
                    priority=cprio,
                    status="active",
                    revision=1,
                    source_task_id=int(task.id or 0),
                    source_draft_id=int(draft.id or 0),
                    source_case_key=ck,
                    created_at=now,
                    updated_at=now,
                )
                session.add(tc)
                session.flush()
                seeded_cases += 1

                after_hash = hashlib.sha256(cbody.encode("utf-8")).hexdigest()
                session.add(
                    TestCaseOperationLog(
                        test_case_id=int(tc.id or 0),
                        operation="import",
                        diff_text="",
                        diff_json="{}",
                        changed_fields_json=json.dumps(["title", "content_md", "priority"]),
                        after_hash=after_hash,
                        after_length=len(cbody),
                        added_lines=len(cbody.splitlines()),
                        deleted_lines=0,
                        title_changed=True,
                        diff_summary=f"从任务 #{task.id} 采纳并导入基线用例 {ck}",
                        operator="e2e-demo-seeder",
                        source_task_id=int(task.id or 0),
                        source_draft_id=int(draft.id or 0),
                        source_case_key=ck,
                        created_at=now,
                    )
                )

    session.commit()
    return {
        "seeded_tasks": seeded_tasks,
        "seeded_reviews": seeded_reviews,
        "seeded_cases": seeded_cases,
    }


def seed_blog_e2e_demo(
    *,
    project_id: int | None = None,
    project_name: str = "竞价测试",
    output_dir: Path | None = None,
    import_to_db: bool = True,
    use_llm: bool = False,
) -> dict[str, Any]:
    """Build blog E2E zip packages and (optionally) import them through CaseGen pipeline."""
    resolved_output = output_dir or (REPO_ROOT / "fixtures" / "blog_e2e_demo")
    archive_paths = generate_demo_archives(resolved_output)

    if not import_to_db:
        return {
            "archives": {k: str(v) for k, v in archive_paths.items()},
            "imported": False,
        }

    init_db()
    engine = get_engine()

    with Session(engine) as session:
        project = _resolve_target_project(session, project_id=project_id, project_name=project_name)
        target_project_id = int(project.id or 0)
        target_project_name = project.name
        wiki_space_id = _ensure_project_wiki_space(session, project)
        cfg = _upsert_demo_monitor_config(session, target_project_id)
        cfg_id = cfg.id
        _cleanup_existing_demo_data(session, target_project_id)

    d100 = _create_and_run_delivery(
        project_id=target_project_id,
        config_id=cfg_id,
        version="V1.0.0",
        archive_filename="blog-V1.0.0.zip",
        archive_bytes=archive_paths["V1.0.0"].read_bytes(),
        base_delivery_id=None,
        use_llm=use_llm,
    )
    d110 = _create_and_run_delivery(
        project_id=target_project_id,
        config_id=cfg_id,
        version="V1.1.0",
        archive_filename="blog-V1.1.0.zip",
        archive_bytes=archive_paths["V1.1.0"].read_bytes(),
        base_delivery_id=d100.id,
        use_llm=use_llm,
    )

    with Session(engine) as session:
        project = session.get(Project, target_project_id)
        assert project is not None
        downstream_counts = _enrich_versions_and_seed_downstream(
            session,
            project=project,
            wiki_space_id=wiki_space_id,
        )

        v110_snaps = list(
            session.exec(
                select(MonitorReqSnapshot).where(MonitorReqSnapshot.delivery_id == d110.id)
            ).all()
        )
        v110_unclaimed = list(
            session.exec(
                select(MonitorChangeUnit).where(
                    MonitorChangeUnit.delivery_id == d110.id,
                    MonitorChangeUnit.is_unclaimed == True,  # noqa: E712
                )
            ).all()
        )

    return {
        "imported": True,
        "project_id": target_project_id,
        "project_name": target_project_name,
        "archives": {k: str(v) for k, v in archive_paths.items()},
        "deliveries": {
            "V1.0.0": {
                "delivery_id": d100.id,
                "platform_version_id": d100.platform_version_id,
                "evidence_mode": d100.evidence_mode,
                "summary_counts": json.loads(d100.summary_counts_json or "{}"),
            },
            "V1.1.0": {
                "delivery_id": d110.id,
                "platform_version_id": d110.platform_version_id,
                "evidence_mode": d110.evidence_mode,
                "base_delivery_id": d110.base_delivery_id,
                "summary_counts": json.loads(d110.summary_counts_json or "{}"),
                "snapshot_classes": {s.jira_key: s.change_class for s in v110_snaps},
                "unclaimed_headings": [u.heading_path for u in v110_unclaimed],
            },
        },
        **downstream_counts,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="构建并导入个人博客系统 E2E 演示数据")
    parser.add_argument("--project-id", type=int, default=None, help="目标项目 ID（优先于 --project-name）")
    parser.add_argument("--project-name", type=str, default="竞价测试", help="目标项目名称（默认：竞价测试）")
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=REPO_ROOT / "fixtures" / "blog_e2e_demo",
        help="交付包输出目录（默认：fixtures/blog_e2e_demo）",
    )
    parser.add_argument("--no-import", action="store_true", help="仅生成 .zip 交付包，不导入数据库")
    parser.add_argument("--use-llm", action="store_true", help="启用已配置的默认模型执行 LLM 关联确认与汇总")
    args = parser.parse_args(argv)

    result = seed_blog_e2e_demo(
        project_id=args.project_id,
        project_name=args.project_name,
        output_dir=args.output_dir,
        import_to_db=not args.no_import,
        use_llm=args.use_llm,
    )
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
