"""External file/object storage integration helpers."""

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from urllib.parse import urlsplit
from uuid import UUID

from django.conf import settings
from django.utils.timezone import is_aware
from django.utils.http import url_has_allowed_host_and_scheme

PHOTO_TTL = 60


@dataclass(frozen=True)
class SignedPhoto:
    run_id: UUID
    evidence_id: str
    url: str = field(repr=False)
    expires_at: datetime

    def valid_for(self, run_id: UUID, evidence_id: str, now: datetime) -> bool:
        origin = urlsplit(settings.SUPABASE_URL)
        return (
            self.run_id == run_id and self.evidence_id == evidence_id
            and isinstance(self.expires_at, datetime) and is_aware(self.expires_at)
            and now < self.expires_at <= now + timedelta(seconds=PHOTO_TTL)
            and origin.scheme == "https" and bool(origin.netloc)
            and isinstance(self.url, str) and self.url.startswith("https://")
            and url_has_allowed_host_and_scheme(self.url, {origin.netloc}, require_https=True)
        )
