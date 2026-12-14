"""Document conversion to normalized Markdown, revision-table extraction & section trees."""

from __future__ import annotations

import html
import io
import json
import re
import shutil
import subprocess
import tempfile
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from docx import Document as DocxDocument
from pypdf import PdfReader

from app.services.req_monitor.storage import BlobStorage, make_asset_key, sha256_bytes

_NUMBERING_PREFIX_RE = re.compile(
    r"^\s*((?:第[一二三四五六七八九十百零\d]+[章节条款])|(?:\d+(?:\.\d+)*\.?))\s+(.+?)\s*$"
)
_MD_HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*$")
_CHINESE_DATE_LINE_RE = re.compile(r"^\s*(?:版本|日期|发布日期|修订日期|v?\d+\.\d+\.\d+)\s*[:：]?\s*.*$", re.IGNORECASE)
_REVISION_KEYWORDS = ("修订记录", "变更记录", "版本历史", "修改记录", "revision history")
_DEFAULT_NOISE_HEADINGS = ("目录", "contents", "table of contents", "修订记录", "变更记录", "版本历史")


@dataclass(slots=True)
class ParsedSection:
    heading_path: str
    numbering: str
    title_norm: str
    level: int
    sort_order: int
    content_md: str
    content_hash: str
    page_start: int | None = None
    page_end: int | None = None


@dataclass(slots=True)
class ConvertedDocument:
    markdown_text: str
    sections: list[ParsedSection] = field(default_factory=list)
    revision_rows: list[dict[str, str]] = field(default_factory=list)
    preview_bytes: bytes | None = None
    warnings: list[str] = field(default_factory=list)


def normalize_text(text: str) -> str:
    """Normalize whitespace and full-width punctuation for reliable diffing."""
    if not text:
        return ""
    trans = str.maketrans(
        {
            "\u3000": " ",
            "\uff0c": ",",
            "\u3002": ".",
            "\uff1a": ":",
            "\uff1b": ";",
            "\uff08": "(",
            "\uff09": ")",
            "\u201c": '"',
            "\u201d": '"',
            "\u2018": "'",
            "\u2019": "'",
        }
    )
    cleaned = text.replace("\r\n", "\n").replace("\r", "\n").translate(trans)
    lines = [re.sub(r"[ \t]+", " ", ln).strip() for ln in cleaned.split("\n")]
    # Collapse 3+ consecutive blank lines into 2
    out: list[str] = []
    blank_run = 0
    for ln in lines:
        if not ln:
            blank_run += 1
            if blank_run <= 1:
                out.append("")
        else:
            blank_run = 0
            out.append(ln)
    return "\n".join(out).strip()


def split_heading_numbering(raw_title: str) -> tuple[str, str]:
    cleaned = normalize_text(raw_title).lstrip("#").strip()
    m = _NUMBERING_PREFIX_RE.match(cleaned)
    if m:
        return m.group(1).rstrip("."), m.group(2).strip()
    return "", cleaned


def _parse_noise_headings(noise_headings_json: str | None) -> set[str]:
    names = {n.lower() for n in _DEFAULT_NOISE_HEADINGS}
    if not noise_headings_json:
        return names
    try:
        parsed = json.loads(noise_headings_json)
    except (json.JSONDecodeError, TypeError):
        return names
    if isinstance(parsed, list):
        for item in parsed:
            if item and str(item).strip():
                names.add(str(item).strip().lower())
    return names


def _is_revision_table(headers: list[str]) -> bool:
    joined = " ".join(headers).lower()
    hits = sum(1 for kw in ("版本", "日期", "修订", "变更", "说明", "作者", "修订人", "章节", "version", "date") if kw in joined)
    return hits >= 2


def _normalize_revision_row(headers: list[str], cells: list[str]) -> dict[str, str]:
    row: dict[str, str] = {}
    for idx, val in enumerate(cells):
        header = (headers[idx] if idx < len(headers) else f"col_{idx + 1}").strip()
        h_low = header.lower()
        key = header
        if any(k in h_low for k in ("版本", "version")):
            key = "version"
        elif any(k in h_low for k in ("日期", "时间", "date")):
            key = "date"
        elif any(k in h_low for k in ("修订人", "作者", "修改人", "author")):
            key = "author"
        elif any(k in h_low for k in ("章节", "section")):
            key = "section"
        elif any(k in h_low for k in ("内容", "说明", "描述", "摘要", "summary", "desc")):
            key = "summary"
        if key in row and row[key]:
            row[key] = f"{row[key]} {val}".strip()
        else:
            row[key] = val.strip()
    return row


def _serialize_table_to_md(rows: list[list[str]]) -> str:
    if not rows:
        return ""
    max_cols = max(len(r) for r in rows)
    if max_cols == 0:
        return ""
    # Detect merged/complex multi-line cells -> fall back to clean HTML table
    if any(len(r) != max_cols or any("\n" in c for c in r) for r in rows):
        trs = []
        for idx, r in enumerate(rows):
            tag = "th" if idx == 0 else "td"
            tds = "".join(f"<{tag}>{html.escape(c)}</{tag}>" for c in r)
            trs.append(f"<tr>{tds}</tr>")
        return f"<table>{''.join(trs)}</table>"

    header = [c.replace("|", "\\|") for c in rows[0]]
    sep = ["---" for _ in header]
    lines = ["| " + " | ".join(header) + " |", "| " + " | ".join(sep) + " |"]
    for body_row in rows[1:]:
        padded = [(body_row[i] if i < len(body_row) else "").replace("|", "\\|") for i in range(len(header))]
        lines.append("| " + " | ".join(padded) + " |")
    return "\n".join(lines)


def _extract_docx_images(
    docx_bytes: bytes,
    *,
    project_id: int,
    storage: BlobStorage | None,
) -> list[str]:
    if storage is None:
        return []
    placeholders: list[str] = []
    try:
        with zipfile.ZipFile(io.BytesIO(docx_bytes)) as zf:
            for name in sorted(zf.namelist()):
                if not name.startswith("word/media/"):
                    continue
                img_bytes = zf.read(name)
                digest = sha256_bytes(img_bytes)
                ext = Path(name).suffix.lower() or ".png"
                key = make_asset_key(project_id, digest, ext)
                if not storage.exists(key):
                    storage.put_bytes(key, img_bytes, content_type="application/octet-stream")
                placeholders.append(f"![img]({digest})")
    except Exception:  # noqa: BLE001
        return []
    return placeholders


def _convert_via_libreoffice(source_bytes: bytes, source_ext: str, target_ext: str) -> bytes | None:
    soffice = shutil.which("libreoffice") or shutil.which("soffice")
    if not soffice:
        return None
    try:
        with tempfile.TemporaryDirectory() as tmp_dir:
            src_path = Path(tmp_dir) / f"input{source_ext}"
            src_path.write_bytes(source_bytes)
            proc = subprocess.run(
                [soffice, "--headless", "--convert-to", target_ext, "--outdir", tmp_dir, str(src_path)],
                capture_output=True,
                timeout=60,
                check=False,
            )
            out_path = Path(tmp_dir) / f"input.{target_ext}"
            if proc.returncode == 0 and out_path.is_file():
                return out_path.read_bytes()
    except Exception:  # noqa: BLE001
        return None
    return None


def _build_sections_from_markdown_lines(
    lines: list[tuple[str, int | None]],
    *,
    noise_headings: set[str],
    default_title: str,
) -> tuple[str, list[ParsedSection]]:
    stack: list[tuple[int, str]] = []
    raw_sections: list[dict[str, Any]] = []
    cur: dict[str, Any] | None = None
    skip_noise_level: int | None = None

    for text_line, page_no in lines:
        m = _MD_HEADING_RE.match(text_line)
        if m:
            level = len(m.group(1))
            raw_heading = m.group(2).strip()
            numbering, title_norm = split_heading_numbering(raw_heading)
            title_low = title_norm.lower()

            if title_low in noise_headings or any(kw in title_low for kw in _REVISION_KEYWORDS):
                skip_noise_level = level
                cur = None
                continue
            if skip_noise_level is not None:
                if level > skip_noise_level:
                    continue
                skip_noise_level = None

            while stack and stack[-1][0] >= level:
                stack.pop()
            stack.append((level, title_norm or raw_heading))
            heading_path = " > ".join(item[1] for item in stack)
            cur = {
                "heading_path": heading_path,
                "numbering": numbering,
                "title_norm": title_norm or raw_heading,
                "level": level,
                "lines": [],
                "page_start": page_no,
                "page_end": page_no,
            }
            raw_sections.append(cur)
        else:
            if skip_noise_level is not None:
                continue
            if cur is None:
                if not text_line.strip():
                    continue
                if _CHINESE_DATE_LINE_RE.match(text_line.strip()) and len(raw_sections) == 0:
                    continue
                cur = {
                    "heading_path": default_title,
                    "numbering": "",
                    "title_norm": default_title,
                    "level": 1,
                    "lines": [],
                    "page_start": page_no,
                    "page_end": page_no,
                }
                raw_sections.append(cur)
            cur["lines"].append(text_line)
            if page_no is not None:
                if cur["page_start"] is None:
                    cur["page_start"] = page_no
                cur["page_end"] = page_no

    sections: list[ParsedSection] = []
    md_parts: list[str] = []
    for idx, item in enumerate(raw_sections, start=1):
        body = normalize_text("\n".join(item["lines"]))
        heading_label = f"{item['numbering']} {item['title_norm']}".strip() if item["numbering"] else item["title_norm"]
        md_parts.append(f"{'#' * item['level']} {heading_label}\n\n{body}".strip())
        sections.append(
            ParsedSection(
                heading_path=item["heading_path"],
                numbering=item["numbering"],
                title_norm=item["title_norm"],
                level=item["level"],
                sort_order=idx,
                content_md=body,
                content_hash=sha256_bytes(body.encode("utf-8")),
                page_start=item["page_start"],
                page_end=item["page_end"],
            )
        )
    return "\n\n".join(part for part in md_parts if part).strip(), sections


def _parse_docx_document(
    data: bytes,
    filename: str,
    *,
    project_id: int,
    storage: BlobStorage | None,
    noise_headings: set[str],
) -> ConvertedDocument:
    doc = DocxDocument(io.BytesIO(data))
    revision_rows: list[dict[str, str]] = []
    lines: list[tuple[str, int | None]] = []

    # Iterate document body elements in exact reading order (paragraphs + tables)
    from docx.oxml.table import CT_Tbl
    from docx.oxml.text.paragraph import CT_P
    from docx.table import Table
    from docx.text.paragraph import Paragraph

    in_revision_section = False
    for child in doc.element.body.iterchildren():
        if isinstance(child, CT_P):
            para = Paragraph(child, doc)
            text = (para.text or "").strip()
            if not text:
                continue
            style_name = ((para.style.name if para.style else "") or "").strip().lower()
            if style_name.startswith("toc"):
                continue
            heading_match = re.match(r"heading\s*(\d+)", style_name)
            if heading_match:
                level = max(1, min(6, int(heading_match.group(1))))
                in_revision_section = any(kw in text.lower() for kw in _REVISION_KEYWORDS)
                lines.append((f"{'#' * level} {text}", None))
            else:
                if any(kw in text.lower() for kw in _REVISION_KEYWORDS) and len(text) <= 24:
                    in_revision_section = True
                    lines.append((f"# {text}", None))
                else:
                    lines.append((text, None))
        elif isinstance(child, CT_Tbl):
            tbl = Table(child, doc)
            matrix: list[list[str]] = []
            for row in tbl.rows:
                matrix.append([normalize_text(cell.text) for cell in row.cells])
            if not matrix:
                continue
            headers = matrix[0]
            if in_revision_section or _is_revision_table(headers):
                for r in matrix[1:]:
                    if any(cell.strip() for cell in r):
                        revision_rows.append(_normalize_revision_row(headers, r))
                in_revision_section = False
            else:
                md_tbl = _serialize_table_to_md(matrix)
                if md_tbl:
                    lines.append((md_tbl, None))

    img_placeholders = _extract_docx_images(data, project_id=project_id, storage=storage)
    if img_placeholders:
        lines.append(("\n".join(img_placeholders), None))

    md_text, sections = _build_sections_from_markdown_lines(
        lines,
        noise_headings=noise_headings,
        default_title=Path(filename).stem,
    )
    preview_pdf = _convert_via_libreoffice(data, ".docx", "pdf")
    warnings: list[str] = []
    if preview_pdf is None:
        warnings.append("未检测到 LibreOffice，已启用 Markdown 章节阅读视图")
    return ConvertedDocument(
        markdown_text=md_text,
        sections=sections,
        revision_rows=revision_rows,
        preview_bytes=preview_pdf,
        warnings=warnings,
    )


def _parse_pdf_document(data: bytes, filename: str, *, noise_headings: set[str]) -> ConvertedDocument:
    reader = PdfReader(io.BytesIO(data))
    lines: list[tuple[str, int | None]] = []
    revision_rows: list[dict[str, str]] = []
    heading_line_re = re.compile(r"^\s*((?:\d+(?:\.\d+){0,3}))\s+([^\n]{2,60})\s*$")

    for page_idx, page in enumerate(reader.pages, start=1):
        raw = page.extract_text() or ""
        for raw_ln in raw.splitlines():
            ln = raw_ln.strip()
            if not ln:
                continue
            # Skip standalone page numbers
            if re.fullmatch(r"[-—第\s]*\d{1,4}[\s页/]*", ln):
                continue
            m = heading_line_re.match(ln)
            if m and not ln.endswith(("。", ".", "；", ";")):
                depth = min(4, m.group(1).count(".") + 1)
                lines.append((f"{'#' * depth} {m.group(1)} {m.group(2)}", page_idx))
            else:
                lines.append((ln, page_idx))

    md_text, sections = _build_sections_from_markdown_lines(
        lines,
        noise_headings=noise_headings,
        default_title=Path(filename).stem,
    )
    return ConvertedDocument(
        markdown_text=md_text,
        sections=sections,
        revision_rows=revision_rows,
        preview_bytes=data,
        warnings=[],
    )


def _parse_markdown_document(data: bytes, filename: str, *, noise_headings: set[str]) -> ConvertedDocument:
    text = ""
    for enc in ("utf-8-sig", "utf-8", "gbk", "gb18030"):
        try:
            text = data.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    if not text:
        text = data.decode("utf-8", errors="replace")

    lines = [(ln, None) for ln in text.replace("\r\n", "\n").split("\n")]
    revision_rows: list[dict[str, str]] = []
    # Extract Markdown table under revision heading if present
    rev_active = False
    rev_headers: list[str] | None = None
    for ln, _ in lines:
        m = _MD_HEADING_RE.match(ln)
        if m:
            rev_active = any(kw in m.group(2).lower() for kw in _REVISION_KEYWORDS)
            rev_headers = None
            continue
        if rev_active and ln.strip().startswith("|") and ln.strip().endswith("|"):
            cells = [c.strip() for c in ln.strip().strip("|").split("|")]
            if all(re.fullmatch(r":?-{2,}:?", c or "---") for c in cells):
                continue
            if rev_headers is None:
                rev_headers = cells
            elif any(cells):
                revision_rows.append(_normalize_revision_row(rev_headers, cells))

    md_text, sections = _build_sections_from_markdown_lines(
        lines,
        noise_headings=noise_headings,
        default_title=Path(filename).stem,
    )
    return ConvertedDocument(
        markdown_text=md_text,
        sections=sections,
        revision_rows=revision_rows,
        preview_bytes=None,
        warnings=[],
    )


def convert_document_bytes(
    *,
    filename: str,
    data: bytes,
    project_id: int,
    storage: BlobStorage | None = None,
    noise_headings_json: str | None = None,
) -> ConvertedDocument:
    """Convert .docx / .doc / .pdf / .md / .txt bytes into normalized Markdown and section trees."""
    ext = Path(filename).suffix.lower()
    noise_headings = _parse_noise_headings(noise_headings_json)

    if ext == ".doc":
        converted_docx = _convert_via_libreoffice(data, ".doc", "docx")
        if converted_docx is None:
            return ConvertedDocument(
                markdown_text="",
                sections=[],
                warnings=[f"{filename}: 当前环境未安装 LibreOffice，暂无法解析老格式 .doc"],
            )
        return _parse_docx_document(
            converted_docx,
            filename,
            project_id=project_id,
            storage=storage,
            noise_headings=noise_headings,
        )
    if ext == ".docx":
        return _parse_docx_document(
            data,
            filename,
            project_id=project_id,
            storage=storage,
            noise_headings=noise_headings,
        )
    if ext == ".pdf":
        return _parse_pdf_document(data, filename, noise_headings=noise_headings)
    if ext in {".md", ".markdown", ".txt"}:
        return _parse_markdown_document(data, filename, noise_headings=noise_headings)
    return ConvertedDocument(
        markdown_text="",
        sections=[],
        warnings=[f"{filename}: 暂不支持转换该文档格式 ({ext or 'unknown'})"],
    )
