"""Bounded audio admission for exact-revision public document capabilities."""

from __future__ import annotations

from hashlib import sha256

from sqlalchemy import select

from cognis.core.audio_jobs import AudioJobService
from cognis.core.speech_models import AudioJobCreate, AudioJobView
from cognis.store.models import AudioJobRow

# Marks what visitors asked for among the recordings of the owner.
_VISITORS = "public-audio:"


def is_for_visitors(idempotency_key: str | None) -> bool:
    """Whether a key belongs to recordings that visitors asked for. Nobody here may use one."""
    # SQLite compares prefixes without regard to case, so this does as well.
    return idempotency_key is not None and idempotency_key.lower().startswith(_VISITORS)


def public_audio_request(ref: str, digest: str, payload: AudioJobCreate) -> AudioJobCreate:
    """Deduplicate all visitors across shares into at most four paid source plans."""
    if payload.source_ref != ref or payload.voice is not None or payload.target_minutes is not None:
        raise ValueError("Public audio accepts only the shared source and default voice.")
    if payload.mode == "narration" and payload.length is not None:
        raise ValueError("Narration does not accept a podcast length.")
    length = (payload.length or "default") if payload.mode == "podcast" else None
    key = sha256(f"{ref}:{digest}:{payload.mode}:{length}".encode()).hexdigest()
    return AudioJobCreate(
        content_ref=ref,
        mode=payload.mode,
        length=length,
        idempotency_key=f"{_VISITORS}{key}",
    )


async def public_audio_job(
    service: AudioJobService, owner: str, ref: str, job_id: str
) -> AudioJobView:
    """Check the pinned source before signing any job output URLs."""
    async with service.sessions() as db:
        row = await db.get(AudioJobRow, job_id)
    if row is None or row.owner_email != owner or row.deliverable_id != ref:
        raise PermissionError("Audio job not found")
    return await service.view(owner, job_id)


async def visitors_recordings(service: AudioJobService, owner: str, ref: str) -> list[AudioJobView]:
    """Return the recordings of a revision that visitors asked for, the newest first.

    None that the owner made for themselves, because its existence says what they listened to.
    """
    async with service.sessions() as db:
        job_ids = await db.scalars(
            select(AudioJobRow.job_id)
            .where(
                AudioJobRow.owner_email == owner,
                AudioJobRow.deliverable_id == ref,
                AudioJobRow.idempotency_key.startswith(_VISITORS, autoescape=True),
            )
            .order_by(AudioJobRow.created_at.desc())
        )
        found = list(job_ids)
    return [await service.view(owner, job_id) for job_id in found]
