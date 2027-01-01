from typing import get_args
from uuid import uuid4

from django.db import models

from .schemas import PresellStatus, StepOutcome


class InspectionRunBase(models.Model):
    """Presell checkpoint. Concrete runs supply the deal and revision."""

    id = models.UUIDField(primary_key=True, default=uuid4, editable=False)
    stage = models.CharField(max_length=16)
    status = models.CharField(max_length=32)
    schema_version = models.PositiveIntegerField()
    checkpoint = models.JSONField()
    lease_token = models.UUIDField(null=True, editable=False)
    lease_expires_at = models.DateTimeField(null=True, editable=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        abstract = True
        constraints = [
            models.CheckConstraint(
                condition=models.Q(stage="PRESELL", status__in=get_args(PresellStatus)),
                name="%(app_label)s_%(class)s_presell_status",
            ),
            models.CheckConstraint(
                condition=models.Q(schema_version__gte=1),
                name="%(app_label)s_%(class)s_positive_version",
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(lease_token__isnull=True, lease_expires_at__isnull=True)
                    | models.Q(lease_token__isnull=False, lease_expires_at__isnull=False)
                ),
                name="%(app_label)s_%(class)s_lease_pair",
            ),
        ]


class InspectionStepBase(models.Model):
    """One execution attempt. Concrete steps supply run and evidence references."""

    sequence = models.PositiveIntegerField()
    action = models.CharField(max_length=32)
    tool = models.CharField(max_length=32)
    function_name = models.CharField(max_length=64, null=True, blank=True)
    outcome = models.CharField(max_length=32)
    error_code = models.CharField(max_length=64, null=True, blank=True)
    started_at = models.DateTimeField()
    duration_ms = models.PositiveIntegerField()
    record = models.JSONField()

    class Meta:
        abstract = True
        constraints = [
            models.UniqueConstraint(
                fields=("run", "sequence"), name="%(app_label)s_%(class)s_run_sequence",
            ),
            models.CheckConstraint(
                condition=models.Q(sequence__gte=1), name="%(app_label)s_%(class)s_positive_sequence",
            ),
            models.CheckConstraint(
                condition=models.Q(outcome__in=get_args(StepOutcome)), name="%(app_label)s_%(class)s_outcome",
            ),
        ]
