"""Fixed-format delivery manifest parser (CSV and XLSX via stdlib zipfile/XML)."""

from __future__ import annotations

import csv
import io
import re
import xml.etree.ElementTree as ET
import zipfile
from dataclasses import dataclass

JIRA_KEY_RE = re.compile(r"^[A-Z][A-Z0-9]+-\d+$")
_CELL_REF_RE = re.compile(r"^([A-Z]+)(\d+)$")


@dataclass(frozen=True, slots=True)
class ManifestRow:
    row_no: int
    jira_key: str
    remark: str


def _decode_csv_text(data: bytes) -> str:
    for enc in ("utf-8-sig", "utf-8", "gbk", "gb18030"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace")


def _col_letters_to_index(letters: str) -> int:
    idx = 0
    for ch in letters:
        idx = idx * 26 + (ord(ch.upper()) - ord("A") + 1)
    return idx - 1


def _parse_xlsx_first_sheet(data: bytes) -> list[list[str]]:
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        names = set(zf.namelist())
        shared_strings: list[str] = []
        if "xl/sharedStrings.xml" in names:
            ss_root = ET.fromstring(zf.read("xl/sharedStrings.xml"))
            for si in ss_root.iter():
                if si.tag.endswith("}si") or si.tag == "si":
                    parts = [t.text or "" for t in si.iter() if t.tag.endswith("}t") or t.tag == "t"]
                    shared_strings.append("".join(parts))

        sheet_name = "xl/worksheets/sheet1.xml"
        if sheet_name not in names:
            candidates = sorted(n for n in names if n.startswith("xl/worksheets/sheet") and n.endswith(".xml"))
            if not candidates:
                raise ValueError("XLSX archive contains no worksheet XML")
            sheet_name = candidates[0]

        sheet_root = ET.fromstring(zf.read(sheet_name))
        rows: list[list[str]] = []
        for row_el in sheet_root.iter():
            if not (row_el.tag.endswith("}row") or row_el.tag == "row"):
                continue
            row_cells: dict[int, str] = {}
            max_col = -1
            for cell_el in row_el:
                if not (cell_el.tag.endswith("}c") or cell_el.tag == "c"):
                    continue
                ref = cell_el.attrib.get("r", "")
                m = _CELL_REF_RE.match(ref)
                col_idx = _col_letters_to_index(m.group(1)) if m else (max_col + 1)
                max_col = max(max_col, col_idx)
                cell_type = cell_el.attrib.get("t", "")
                val = ""
                if cell_type == "inlineStr":
                    val = "".join(
                        t.text or ""
                        for t in cell_el.iter()
                        if t.tag.endswith("}t") or t.tag == "t"
                    )
                else:
                    v_el = next(
                        (child for child in cell_el if child.tag.endswith("}v") or child.tag == "v"),
                        None,
                    )
                    if v_el is not None and v_el.text is not None:
                        raw_v = v_el.text
                        if cell_type == "s":
                            try:
                                val = shared_strings[int(raw_v)]
                            except (ValueError, IndexError):
                                val = raw_v
                        else:
                            val = raw_v
                row_cells[col_idx] = val.strip()
            if row_cells:
                width = max(row_cells.keys()) + 1
                rows.append([row_cells.get(i, "") for i in range(width)])
        return rows


def parse_manifest(data: bytes, filename: str) -> tuple[list[ManifestRow], list[str]]:
    """Parse col 1 (Jira key) and col 2 (remark) from CSV or XLSX without LLM."""
    lower = (filename or "").lower()
    if lower.endswith(".csv"):
        text = _decode_csv_text(data)
        raw_rows = list(csv.reader(io.StringIO(text)))
    elif lower.endswith(".xlsx"):
        raw_rows = _parse_xlsx_first_sheet(data)
    else:
        raise ValueError(f"Unsupported manifest format: {filename}")

    items: list[ManifestRow] = []
    seen_keys: set[str] = set()
    logs: list[str] = []

    for row_idx, cols in enumerate(raw_rows, start=1):
        col1 = (cols[0] if len(cols) > 0 else "").strip().upper()
        col2 = (cols[1] if len(cols) > 1 else "").strip()
        if not col1 and not col2:
            continue
        if not JIRA_KEY_RE.match(col1):
            logs.append(f"[{filename}] 第 {row_idx} 行非 Jira 单号已跳过: {col1!r}")
            continue
        if col1 in seen_keys:
            logs.append(f"[{filename}] 第 {row_idx} 行重复单号已去重: {col1}")
            continue
        seen_keys.add(col1)
        items.append(ManifestRow(row_no=row_idx, jira_key=col1, remark=col2))

    logs.append(f"[{filename}] 解析完成：有效单号 {len(items)} 条")
    return items, logs
