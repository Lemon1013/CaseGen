"""Citation selection shared by task displays and downstream evidence readers."""

from __future__ import annotations

import json
import re
from collections.abc import Iterable

from sqlmodel import Session, col, select

from app.models.entities import TaskCitation, TaskRetrievalCheckpoint


def canonical_citation_label(value: str) -> str:
    """Use the same spelling for labels in snapshots and model answers."""
    label = value.strip().upper()
    bare = label[1:-1].strip() if label.startswith("[") and label.endswith("]") else label
    if re.fullmatch(r"(?:[ES]?\d+|REQ)", bare):
        return f"[{bare}]"
    return label


def task_citation_label_map(rows: Iterable[TaskCitation]) -> dict[int, str]:
    """Keep task-global labels stable even when some citations are deselected."""
    labels: dict[int, str] = {}
    counters: dict[str, int] = {}
    for row in sorted(rows, key=lambda item: int(item.id or 0)):
        if row.id is None:
            continue
        kind = row.citation_type if row.citation_type in {"external", "source"} else "wiki"
        counters[kind] = counters.get(kind, 0) + 1
        prefix = {"external": "E", "source": "S", "wiki": ""}[kind]
        labels[int(row.id)] = f"[{prefix}{counters[kind]}]"
    return labels


def _confirmed_ids(checkpoint: TaskRetrievalCheckpoint | None) -> set[int] | None:
    # Pending checkpoints still expose all candidates for the human decision.
    # Tasks predating retrieval checkpoints retain their saved citations.
    if checkpoint is None or checkpoint.status != "confirmed":
        return None
    return {int(value) for value in json.loads(checkpoint.selected_citation_ids_json or "[]")}


def effective_task_citations(session: Session, task_id: int) -> list[TaskCitation]:
    checkpoint = session.exec(
        select(TaskRetrievalCheckpoint)
        .where(TaskRetrievalCheckpoint.task_id == task_id)
        .order_by(col(TaskRetrievalCheckpoint.attempt).desc(), col(TaskRetrievalCheckpoint.id).desc())
    ).first()
    selected = _confirmed_ids(checkpoint)
    statement = select(TaskCitation).where(TaskCitation.task_id == task_id)
    if selected is not None:
        statement = statement.where(TaskCitation.id.in_(selected))
    return list(session.exec(statement.order_by(col(TaskCitation.id).asc())).all())


def effective_citation_counts(session: Session, task_ids: list[int]) -> dict[int, int]:
    """Count selected citations in bulk, without one query per task."""
    if not task_ids:
        return {}
    checkpoints = session.exec(
        select(TaskRetrievalCheckpoint)
        .where(TaskRetrievalCheckpoint.task_id.in_(task_ids))
        .order_by(col(TaskRetrievalCheckpoint.attempt).desc(), col(TaskRetrievalCheckpoint.id).desc())
    ).all()
    selections: dict[int, set[int] | None] = {}
    for checkpoint in checkpoints:
        if checkpoint.task_id not in selections:
            selections[checkpoint.task_id] = _confirmed_ids(checkpoint)
    rows = session.exec(
        select(TaskCitation.task_id, TaskCitation.id).where(TaskCitation.task_id.in_(task_ids))
    ).all()
    counts: dict[int, int] = {}
    for task_id, citation_id in rows:
        selected = selections.get(task_id)
        if selected is None or citation_id in selected:
            counts[task_id] = counts.get(task_id, 0) + 1
    return counts
