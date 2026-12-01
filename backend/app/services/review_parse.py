from __future__ import annotations

import json
import re
from typing import Any

from app import config


_DEFAULTS: dict[str, Any] = {
    "score": 0,
    "verdict": "unknown",
    "issues": [],
    "missing_scenarios": [],
    "prompt_improvement_hints": [],
    "ready_for_final": False,
}
_VERDICTS = {"pass", "revise", "fail", "unknown"}
_SEVERITIES = {"严重", "一般", "建议"}
_SEVERITY_PREFIX_RE = re.compile(r"^\s*[\[【]\s*(严重|一般|建议)\s*[\]】]\s*")
_STRUCTURED_ISSUE_KEYS = {"severity", "message", "case_keys", "point_keys", "citations"}
_STRUCTURED_MISSING_KEYS = {"message", "point_keys", "citations"}


def _is_severe_issue(item: Any) -> bool:
    match = _SEVERITY_PREFIX_RE.match(str(item))
    return bool(match and match.group(1) == "严重")


def _normalize(data: dict[str, Any], *, threshold: int | None = None) -> dict[str, Any]:
    out = dict(_DEFAULTS)
    if "score" in data:
        try:
            out["score"] = max(0, min(100, int(data["score"])))
        except (TypeError, ValueError):
            out["score"] = 0
    if data.get("verdict") is not None:
        verdict = str(data["verdict"]).strip().lower()
        out["verdict"] = verdict if verdict in _VERDICTS else "unknown"
    for key in ("issues", "missing_scenarios", "prompt_improvement_hints"):
        val = data.get(key)
        if isinstance(val, list):
            out[key] = [str(x) for x in val]
    if "ready_for_final" in data:
        out["ready_for_final"] = data["ready_for_final"] is True
    out["ready_for_final"] = bool(
        out["ready_for_final"]
        and out["verdict"] == "pass"
        and out["score"] >= (config.FINAL_SCORE_THRESHOLD if threshold is None else threshold)
        and not any(_is_severe_issue(item) for item in out["issues"])
        and not out["missing_scenarios"]
    )
    return out


def parse_review_payload(text: str) -> dict[str, Any]:
    """Parse LLM review output into a structured dict.

    1. Try json.loads on the whole text.
    2. Else extract a ```json fenced block.
    3. Else return unknown defaults with raw text preserved.
    """
    raw = text if text is not None else ""

    try:
        data = json.loads(raw)
        if isinstance(data, dict):
            return _normalize(data)
    except (json.JSONDecodeError, TypeError):
        pass

    fence = re.search(r"```(?:json)?\s*([\s\S]*?)```", raw, re.IGNORECASE)
    if fence:
        try:
            data = json.loads(fence.group(1).strip())
            if isinstance(data, dict):
                return _normalize(data)
        except (json.JSONDecodeError, TypeError):
            pass

    return {**_DEFAULTS, "raw": raw}


def _validate_ref_list(
    raw_value: Any,
    *,
    allowed: set[str],
    field_error: str,
    membership_error: str,
    allow_bare_citation: bool = False,
) -> list[str]:
    if raw_value is None:
        return []
    if not isinstance(raw_value, list):
        raise ValueError(field_error)
    refs: list[str] = []
    seen: set[str] = set()
    for entry in raw_value:
        if not isinstance(entry, str) or not entry.strip():
            raise ValueError(field_error)
        cleaned = entry.strip()
        upper = cleaned.upper()
        if upper not in allowed and allow_bare_citation and not (cleaned.startswith("[") and cleaned.endswith("]")):
            bracketed = f"[{cleaned}]"
            if bracketed.upper() in allowed:
                cleaned = bracketed
                upper = cleaned.upper()
        if upper not in allowed:
            raise ValueError(membership_error)
        if upper not in seen:
            seen.add(upper)
            refs.append(cleaned)
    return refs


def _normalize_severity(raw_value: Any) -> str:
    if not isinstance(raw_value, str):
        raise ValueError("评审问题缺少合法的严重程度")
    cleaned = raw_value.strip()
    if len(cleaned) >= 2 and (
        (cleaned[0] == "[" and cleaned[-1] == "]")
        or (cleaned[0] == "【" and cleaned[-1] == "】")
    ):
        cleaned = cleaned[1:-1].strip()
    if cleaned not in _SEVERITIES:
        raise ValueError("评审问题严重程度必须是 严重、一般 或 建议")
    return cleaned


def _format_refs_prefix(refs: list[str], message: str) -> str:
    msg_upper = message.upper()
    missing_refs = [ref for ref in refs if ref.upper() not in msg_upper]
    if not missing_refs:
        return message
    return f"{' / '.join(missing_refs)}：{message}"


def _validate_structured_issue(
    item: dict[str, Any],
    *,
    allowed_cases: set[str],
    allowed_points: set[str],
    allowed_labels: set[str],
) -> str:
    if set(item) - _STRUCTURED_ISSUE_KEYS:
        raise ValueError("评审问题对象包含未约定字段")
    severity = _normalize_severity(item.get("severity"))
    raw_message = item.get("message")
    if not isinstance(raw_message, str) or not raw_message.strip():
        raise ValueError("评审问题缺少非空说明")
    message = _SEVERITY_PREFIX_RE.sub("", raw_message.strip(), count=1).strip()
    if not message:
        raise ValueError("评审问题缺少非空说明")
    case_refs = _validate_ref_list(
        item.get("case_keys"),
        allowed=allowed_cases,
        field_error="评审问题的 case_keys 必须是非空字符串数组",
        membership_error="评审引用了本次材料之外的用例编号",
    )
    point_refs = _validate_ref_list(
        item.get("point_keys"),
        allowed=allowed_points,
        field_error="评审问题的 point_keys 必须是非空字符串数组",
        membership_error="评审引用了本次材料之外的测试点编号",
    )
    citation_refs = _validate_ref_list(
        item.get("citations"),
        allowed=allowed_labels,
        field_error="评审问题的 citations 必须是非空字符串数组",
        membership_error="评审引用了本次材料之外的证据编号",
        allow_bare_citation=True,
    )
    body = _format_refs_prefix([*case_refs, *point_refs, *citation_refs], message)
    return f"[{severity}] {body}"


def _validate_structured_missing(
    item: dict[str, Any],
    *,
    allowed_points: set[str],
    allowed_labels: set[str],
) -> str:
    if set(item) - _STRUCTURED_MISSING_KEYS:
        raise ValueError("缺失场景对象包含未约定字段")
    raw_message = item.get("message")
    if not isinstance(raw_message, str) or not raw_message.strip():
        raise ValueError("缺失场景缺少非空说明")
    message = raw_message.strip()
    point_refs = _validate_ref_list(
        item.get("point_keys"),
        allowed=allowed_points,
        field_error="缺失场景的 point_keys 必须是非空字符串数组",
        membership_error="评审引用了本次材料之外的测试点编号",
    )
    citation_refs = _validate_ref_list(
        item.get("citations"),
        allowed=allowed_labels,
        field_error="缺失场景的 citations 必须是非空字符串数组",
        membership_error="评审引用了本次材料之外的证据编号",
        allow_bare_citation=True,
    )
    return _format_refs_prefix([*point_refs, *citation_refs], message)


def _match_key_in_allowed(raw_key: str, *, prefix: str, allowed: set[str]) -> bool:
    upper = raw_key.upper()
    if upper in allowed:
        return True
    cleaned = upper.rstrip("._-")
    if cleaned in allowed:
        return True
    parts = re.split(rf"-(?={prefix}-)", cleaned)
    return len(parts) > 1 and all(part.rstrip("._-") in allowed for part in parts)


def _validate_legacy_text_refs(
    text: str,
    *,
    allowed_cases: set[str],
    allowed_points: set[str],
    allowed_labels: set[str],
    has_numeric_labels: bool,
) -> None:
    for key in re.findall(r"(?<![A-Za-z0-9_])TC-[A-Za-z0-9][A-Za-z0-9_.-]*", text, re.IGNORECASE):
        if not _match_key_in_allowed(key, prefix="TC", allowed=allowed_cases):
            raise ValueError("评审引用了本次材料之外的用例编号")
    for key in re.findall(r"(?<![A-Za-z0-9_])TP-[A-Za-z0-9][A-Za-z0-9_.-]*", text, re.IGNORECASE):
        if not _match_key_in_allowed(key, prefix="TP", allowed=allowed_points):
            raise ValueError("评审引用了本次材料之外的测试点编号")
    for label in re.findall(r"\[[ES]\d+\]", text, re.IGNORECASE):
        if label.upper() not in allowed_labels:
            raise ValueError("评审引用了本次材料之外的证据编号")
    if has_numeric_labels:
        for label in re.findall(r"(?<![A-Za-z0-9_])\[\d+\]", text):
            if label.upper() not in allowed_labels:
                raise ValueError("评审引用了本次材料之外的证据编号")


def _validate_legacy_issue(
    item: str,
    *,
    allowed_cases: set[str],
    allowed_points: set[str],
    allowed_labels: set[str],
    has_numeric_labels: bool,
) -> str:
    match = _SEVERITY_PREFIX_RE.match(item)
    if match is None:
        raise ValueError("评审问题缺少严重程度前缀")
    rest = item[match.end():].strip()
    if not rest:
        raise ValueError("评审问题缺少非空说明")
    normalized = f"[{match.group(1)}] {rest}"
    _validate_legacy_text_refs(
        normalized,
        allowed_cases=allowed_cases,
        allowed_points=allowed_points,
        allowed_labels=allowed_labels,
        has_numeric_labels=has_numeric_labels,
    )
    return normalized


def _extract_single_json_candidate(text: str) -> str:
    """Extract the unique complete JSON object from the final agent answer.

    Accepts:
    1. A bare JSON object.
    2. A single complete Markdown code fence (optionally preceded/followed by
       brief prose, as long as there is only one fence and no stray backticks
       or extra JSON object candidates outside the fence).
    3. Brief prose wrapping a single complete top-level JSON object.

    Rejects truncated fences, multiple fences, or multiple JSON object
    candidates.
    """
    raw = text.strip()
    if not raw:
        raise ValueError("评审结果为空")
    if raw.startswith("{") and raw.endswith("}"):
        return raw

    fence_re = re.compile(r"```(?:\s*json)?\s*\n?([\s\S]*?)\n?```", re.IGNORECASE)
    matches = list(fence_re.finditer(raw))
    if matches:
        if len(matches) != 1:
            raise ValueError("评审结果必须是唯一的完整 JSON 对象")
        outside = (raw[:matches[0].start()] + raw[matches[0].end():]).strip()
        if "```" in outside:
            raise ValueError("评审结果存在未闭合的代码围栏")
        if _find_top_level_json_objects(outside):
            raise ValueError("评审结果包含多个 JSON 对象候选")
        return matches[0].group(1).strip()

    if "```" in raw:
        raise ValueError("评审结果存在未闭合的代码围栏")

    objects = _find_top_level_json_objects(raw)
    if len(objects) != 1:
        raise ValueError("评审结果必须是唯一的完整 JSON 对象")
    return objects[0]


def _find_top_level_json_objects(text: str) -> list[str]:
    decoder = json.JSONDecoder()
    found: list[str] = []
    idx = 0
    length = len(text)
    while idx < length:
        start = text.find("{", idx)
        if start == -1:
            break
        try:
            obj, end = decoder.raw_decode(text, start)
        except json.JSONDecodeError:
            idx = start + 1
            continue
        if isinstance(obj, dict):
            found.append(text[start:end])
        idx = end
    return found


def validate_agent_review_payload(
    text: str,
    *,
    threshold: int,
    case_keys: set[str],
    point_keys: set[str],
    citation_labels: set[str],
) -> dict[str, Any]:
    """Validate the final answer before projecting onto the 6-field storage schema.

    Only a whole object or one whole JSON fence is accepted. In particular,
    never pick an intermediate JSON fragment out of a stream transcript.

    Structured object items in ``issues`` and ``missing_scenarios`` are validated
    directly by field schema and set membership without running regex scans over
    free-form text. Legacy string items remain supported for transition
    compatibility with older installed DSH presets.
    """
    raw = _extract_single_json_candidate(text)

    def unique_object(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("评审结果存在重复字段")
            result[key] = value
        return result

    try:
        data = json.loads(raw, object_pairs_hook=unique_object)
    except (ValueError, TypeError):
        raise ValueError("评审结果不是有效的完整 JSON") from None
    if not isinstance(data, dict) or set(data) != set(_DEFAULTS):
        raise ValueError("评审结果必须完整且仅包含约定的六个字段")
    if type(data["score"]) is not int or not 0 <= data["score"] <= 100:
        raise ValueError("评审分数必须是 0 至 100 的整数")
    if not isinstance(data["verdict"], str):
        raise ValueError("评审结论不合法")
    verdict = data["verdict"].strip().lower()
    if verdict not in _VERDICTS:
        raise ValueError("评审结论不合法")
    if type(data["ready_for_final"]) is not bool:
        raise ValueError("ready_for_final 必须是布尔值")

    hints = data["prompt_improvement_hints"]
    if not isinstance(hints, list) or any(not isinstance(item, str) or not item.strip() for item in hints):
        raise ValueError("prompt_improvement_hints 必须是非空字符串数组")
    normalized_hints = [item.strip() for item in hints]

    allowed_cases = {key.upper() for key in case_keys}
    allowed_points = {key.upper() for key in point_keys}
    allowed_labels = {label.upper() for label in citation_labels}
    has_numeric_labels = any(re.fullmatch(r"\[\d+\]", label) for label in allowed_labels)

    raw_issues = data["issues"]
    if not isinstance(raw_issues, list):
        raise ValueError("评审问题必须是数组")
    normalized_issues: list[str] = []
    for item in raw_issues:
        if isinstance(item, dict):
            normalized_issues.append(
                _validate_structured_issue(
                    item,
                    allowed_cases=allowed_cases,
                    allowed_points=allowed_points,
                    allowed_labels=allowed_labels,
                )
            )
        elif isinstance(item, str) and item.strip():
            normalized_issues.append(
                _validate_legacy_issue(
                    item,
                    allowed_cases=allowed_cases,
                    allowed_points=allowed_points,
                    allowed_labels=allowed_labels,
                    has_numeric_labels=has_numeric_labels,
                )
            )
        else:
            raise ValueError("评审问题项必须是结构化对象或非空字符串")

    raw_missing = data["missing_scenarios"]
    if not isinstance(raw_missing, list):
        raise ValueError("缺失场景必须是数组")
    normalized_missing: list[str] = []
    for item in raw_missing:
        if isinstance(item, dict):
            normalized_missing.append(
                _validate_structured_missing(
                    item,
                    allowed_points=allowed_points,
                    allowed_labels=allowed_labels,
                )
            )
        elif isinstance(item, str) and item.strip():
            cleaned = item.strip()
            _validate_legacy_text_refs(
                cleaned,
                allowed_cases=allowed_cases,
                allowed_points=allowed_points,
                allowed_labels=allowed_labels,
                has_numeric_labels=has_numeric_labels,
            )
            normalized_missing.append(cleaned)
        else:
            raise ValueError("缺失场景项必须是结构化对象或非空字符串")

    normalized_input = {
        "score": data["score"],
        "verdict": verdict,
        "issues": normalized_issues,
        "missing_scenarios": normalized_missing,
        "prompt_improvement_hints": normalized_hints,
        "ready_for_final": data["ready_for_final"],
    }
    return _normalize(normalized_input, threshold=threshold)
