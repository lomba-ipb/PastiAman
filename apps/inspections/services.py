"""Database writes for authorized inspection runs."""

from collections.abc import Callable
from contextlib import suppress
from datetime import datetime, timedelta
from uuid import UUID, uuid4

from django.db import DatabaseError, connection, transaction
from django.db.models import F, Q
from django.utils import timezone

from . import agent, persistence
from .models import InspectionRunBase, InspectionStepBase
from .schemas import PresellProgress

LEASE_DURATION = timedelta(seconds=60)


class PresellConflict(ValueError):
    """Another attempt advanced the checkpoint or this worker lost its lease."""


def _require_current_progress(run: InspectionRunBase, expected: PresellProgress) -> None:
    saved = persistence.restore_run(
        vars(run), run_id=run.pk, deal_id=expected.deal_id,
        revision_id=expected.revision_id, photos=expected.photos,
    )
    if saved != expected:
        raise PresellConflict("Inspection progress has changed")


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
    *, token: UUID | None = None, clock: Callable[[], datetime] = timezone.now,
) -> InspectionStepBase | None:
    """Persist one completed attempt for an authorized run, or skip unchanged progress."""
    step = persistence.step_fields(run.pk, before, after)
    if step is None:
        return None
    persistence.restore_step(step, run_id=run.pk, progress=after)
    fields = persistence.run_fields(after)
    with transaction.atomic():
        rows = type(run).objects.filter(pk=run.pk)
        if connection.vendor == "sqlite":
            # SQLite ignores SELECT FOR UPDATE. Take the writer lock before
            # reading so two deferred transactions cannot deadlock on upgrade.
            rows.update(lease_token=F("lease_token"))
        locked = rows.select_for_update().get()
        if locked.lease_token != token:
            raise PresellConflict("Inspection lease does not match")
        _require_current_progress(locked, before)
        locked.status = fields["status"]
        locked.checkpoint = fields["checkpoint"]
        locked.save(update_fields=["status", "checkpoint", "updated_at"])
        saved = locked.steps.create(**step)
        if token is not None:
            # Check expiry at the final write. A lost lease rolls back both writes.
            if not release_presell_lease(locked, token, now=clock()):
                raise PresellConflict("Inspection lease expired or replaced")
            locked.lease_token = locked.lease_expires_at = None
        return saved


def execute_presell_attempt(
    run: InspectionRunBase, progress: PresellProgress, load_image: Callable[[str], bytes],
    *, clock: Callable[[], datetime] = timezone.now,
) -> InspectionStepBase | None:
    """Claim, execute and save at most one attempt for an authorized revision."""
    if not transaction.get_autocommit():
        raise RuntimeError("Inspection execution requires autocommit")
    token = acquire_presell_lease(run, progress, now=clock())
    if token is None:
        return None
    try:
        after = agent.resume_presell_inspection(progress, load_image, clock=clock)
        saved = save_presell_attempt(run, progress, after, token=token, clock=clock)
    except Exception:
        # Preserve the original error if the database is down. The lease will expire.
        with suppress(DatabaseError):
            release_presell_lease(run, token, now=clock())
        raise
    if saved is None:
        release_presell_lease(run, token, now=clock())
    return saved
