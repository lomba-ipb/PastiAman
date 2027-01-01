"""Database writes for authorized inspection runs."""

from django.db import transaction

from . import persistence
from .models import InspectionRunBase, InspectionStepBase
from .schemas import PresellProgress


def save_presell_attempt(
    run: InspectionRunBase, before: PresellProgress, after: PresellProgress,
) -> InspectionStepBase | None:
    """Persist one completed attempt for an authorized run, or skip unchanged progress."""
    step = persistence.step_fields(run.pk, before, after)
    if step is None:
        return None
    persistence.restore_step(step, run_id=run.pk, progress=after)
    fields = persistence.run_fields(after)
    with transaction.atomic():
        locked = type(run).objects.select_for_update().get(pk=run.pk)
        saved = persistence.restore_run(
            vars(locked), run_id=run.pk, deal_id=before.deal_id,
            revision_id=before.revision_id, photos=before.photos,
        )
        if saved != before:
            raise ValueError("Inspection progress has changed")
        locked.status = fields["status"]
        locked.checkpoint = fields["checkpoint"]
        locked.save(update_fields=["status", "checkpoint", "updated_at"])
        return locked.steps.create(**step)
