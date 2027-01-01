"""Database writes for authorized inspection runs."""

from datetime import datetime, timedelta
from uuid import UUID, uuid4

from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from . import agent, persistence
from .models import InspectionRunBase, InspectionStepBase
from .schemas import PresellProgress

LEASE_DURATION = timedelta(seconds=60)


def _require_current_progress(run: InspectionRunBase, expected: PresellProgress) -> None:
    saved = persistence.restore_run(
        vars(run), run_id=run.pk, deal_id=expected.deal_id,
        revision_id=expected.revision_id, photos=expected.photos,
    )
    if saved != expected:
        raise ValueError("Inspection progress has changed")


def acquire_presell_lease(
    run: InspectionRunBase, progress: PresellProgress, *, now: datetime | None = None,
) -> UUID | None:
    """Reserve one authorized run for the next attempt."""
    now = now or timezone.now()
    if not agent.can_resume_presell_inspection(progress, now):
        return None
    token = uuid4()
    available = Q(lease_token__isnull=True) | Q(lease_expires_at__lte=now)
    rows = type(run).objects.filter(pk=run.pk)
    with transaction.atomic():
        # Claim in one conditional write. A stale checkpoint rolls back the claim.
        if not rows.filter(available).update(lease_token=token, lease_expires_at=now + LEASE_DURATION):
            return None
        _require_current_progress(rows.get(), progress)
    return token


def release_presell_lease(run: InspectionRunBase, token: UUID, *, now: datetime | None = None) -> bool:
    """Clear only the caller's unexpired lease."""
    now = now or timezone.now()
    if timezone.is_naive(now):
        raise ValueError("An aware inspection time is required")
    return bool(type(run).objects.filter(
        pk=run.pk, lease_token=token, lease_expires_at__gt=now,
    ).update(lease_token=None, lease_expires_at=None))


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
        if locked.lease_token is not None:
            raise ValueError("Cannot save a reserved inspection without its lease")
        _require_current_progress(locked, before)
        locked.status = fields["status"]
        locked.checkpoint = fields["checkpoint"]
        locked.save(update_fields=["status", "checkpoint", "updated_at"])
        return locked.steps.create(**step)
