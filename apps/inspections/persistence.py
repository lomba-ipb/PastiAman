"""Map authorized presell progress to database columns without performing I/O."""

import json
from collections.abc import Mapping
from uuid import UUID

from .agent import build_execution_record, plan_presell_progress, restore_checkpoint, serialize_checkpoint
from .schemas import InspectionExecutionRecord, InspectionFailure, InspectionPhoto, PresellProgress


def _run_columns(progress: PresellProgress, schema_version: int) -> dict:
    return {
        "deal_id": progress.deal_id, "revision_id": progress.revision_id, "stage": "PRESELL",
        "status": plan_presell_progress(progress).status, "schema_version": schema_version,
    }


def run_fields(progress: PresellProgress) -> dict:
    checkpoint = serialize_checkpoint(progress)
    return _run_columns(progress, checkpoint["schema_version"]) | {"checkpoint": checkpoint}


def _check_columns(row: Mapping, expected: dict) -> None:
    for key, value in expected.items():
        actual = row.get(key)
        # UUID foreign keys come back as UUID objects, while checkpoint IDs are strings.
        if key in {"deal_id", "revision_id", "evidence_id"} and isinstance(actual, UUID):
            actual = str(actual)
        if key not in row or actual != value:
            raise ValueError("Inspection columns disagree with the expected scope or snapshot")


def restore_run(
    row: Mapping, *, run_id: UUID, deal_id: str, revision_id: str, photos: tuple[InspectionPhoto, ...],
) -> PresellProgress:
    """Check a values() row against the caller's authorized revision and ordered photos."""
    _check_columns(row, {"id": run_id, "deal_id": deal_id, "revision_id": revision_id})
    progress = restore_checkpoint(row["checkpoint"])
    _check_columns(row, _run_columns(progress, row["checkpoint"]["schema_version"]))
    if progress.photos != photos:
        raise ValueError("Checkpoint photos do not match the authorized revision")
    return progress


def _step_columns(run_id: UUID, record: InspectionExecutionRecord) -> dict:
    metadata = record.step.model_dump(include={
        "evidence_id", "action", "tool", "function_name", "outcome", "error_code", "started_at", "duration_ms",
    })
    return {"run_id": run_id, "sequence": record.sequence, **metadata}


def step_fields(run_id: UUID, before: PresellProgress, after: PresellProgress) -> dict | None:
    """Map exactly one attempt to a row. Waiting or completed calls produce no row."""
    record = build_execution_record(before, after)
    if record is None:
        return None
    return _step_columns(run_id, record) | {"record": record.model_dump(mode="json")}


def restore_step(row: Mapping, *, run_id: UUID, progress: PresellProgress) -> InspectionExecutionRecord:
    """Read one attempt against the restored checkpoint of its original run."""
    record = InspectionExecutionRecord.model_validate_json(json.dumps(row["record"]))
    _check_columns(row, _step_columns(run_id, record))
    validate_execution_record(progress, record)
    return record


def validate_execution_record(progress: PresellProgress, record: InspectionExecutionRecord) -> None:
    """Match an attempt to the revision, history and active results of its checkpoint."""
    key = record.step.evidence_id
    if (
        record.deal_id != progress.deal_id or record.revision_id != progress.revision_id
        or key not in progress.results or not 1 <= record.sequence <= len(progress.steps)
        or progress.steps[record.sequence - 1] != record.step
    ):
        raise ValueError("Execution record does not belong to this inspection")

    # A retry replaces the active result, but the earlier failure still belongs in history.
    if any(step.evidence_id == key for step in progress.steps[record.sequence:]):
        if not isinstance(record.result, InspectionFailure) or record.result.error_code != record.step.error_code:
            raise ValueError("Historical retry failure does not match its step")
    elif progress.results[key] != record.result:
        raise ValueError("Execution result does not match the checkpoint")
