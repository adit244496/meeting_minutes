"""Meetings: create, upload audio, browse history, correct speakers."""

from __future__ import annotations

import asyncio
import json
import logging
import uuid
from datetime import datetime, timezone

from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    HTTPException,
    Query,
    Request,
    UploadFile,
    status,
)
from fastapi.responses import FileResponse, StreamingResponse
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session, selectinload

from app import access, features, live, progress, storage
from app.api.series import create_series
from app.config import settings
from app.db import get_db
from app.deps import current_user, require_admin
from app.models import Meeting, MeetingStatus, Participant, Segment, User
from app.security import sign_resource, verify_resource
from app.schemas import (
    MeetingCreate,
    MeetingDetail,
    MeetingOut,
    MeetingUpdate,
    RelabelRequest,
)
from app.worker.tasks import (
    harvest_voiceprint_task,
    process_meeting_task,
    transcode_playback_task,
)

log = logging.getLogger(__name__)
router = APIRouter(prefix="/api/meetings", tags=["meetings"])

# Longer than the longest busy-provider retry wait (10 min), so a meeting that is
# merely waiting to retry is not requeued twice.
STALE_PROCESSING_SECONDS = 15 * 60


def _load(db: Session, meeting_id: uuid.UUID, user: User) -> Meeting:
    meeting = db.execute(
        select(Meeting)
        .where(Meeting.id == meeting_id)
        .options(
            selectinload(Meeting.segments),
            selectinload(Meeting.participants),
            selectinload(Meeting.minutes),
            selectinload(Meeting.series),
            selectinload(Meeting.department),
        )
    ).scalar_one_or_none()
    if meeting is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Meeting not found")
    return access.ensure_view(user, meeting)


@router.post("", response_model=MeetingOut, status_code=status.HTTP_201_CREATED)
def create_meeting(
    payload: MeetingCreate,
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
) -> Meeting:
    series_id = payload.series_id
    if payload.new_series_name:
        series_id = create_series(db, payload.new_series_name, user).id

    meeting = Meeting(
        title=payload.title,
        agenda=(payload.agenda or "").strip() or None,
        source=payload.source,
        language_hint=payload.language_hint,
        asr_provider=payload.asr_provider,
        created_by=user.id,
        series_id=series_id,
        department_id=access.department_for_new_meeting(user, payload.department_id),
    )
    db.add(meeting)
    db.commit()
    return meeting


@router.patch("/{meeting_id}", response_model=MeetingOut)
def update_meeting(
    meeting_id: uuid.UUID,
    payload: MeetingUpdate,
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
) -> Meeting:
    """Edit the title or the agenda.

    The agenda is worth changing after the fact: what a meeting turned out to
    be about is often clearer once it has happened, and regenerating the
    minutes then writes them against the corrected scope.
    """
    meeting = access.load_meeting(db, meeting_id, user)
    changes = payload.model_dump(exclude_unset=True)
    if not changes:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "No fields to update")

    if "title" in changes and changes["title"]:
        meeting.title = changes["title"].strip()
    if "agenda" in changes:
        meeting.agenda = (changes["agenda"] or "").strip() or None
    db.commit()
    db.refresh(meeting)
    return meeting


@router.post("/{meeting_id}/audio", response_model=MeetingOut)
def upload_audio(
    meeting_id: uuid.UUID,
    file: UploadFile = File(...),
    background_ms: float = Form(default=0.0),
    silent_ms: float = Form(default=0.0),
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
) -> Meeting:
    """Attach audio and queue processing.

    Accepts anything ffmpeg can decode - a browser MediaRecorder blob, an m4a
    from a phone, a Zoom cloud recording. Normalisation happens in the worker.
    """
    meeting = access.load_meeting(db, meeting_id, user)
    if meeting.status == MeetingStatus.processing:
        raise HTTPException(status.HTTP_409_CONFLICT, "This meeting is already processing")

    suffix = (file.filename or "audio").rsplit(".", 1)[-1][:8] or "bin"
    key = f"meetings/{meeting_id}/source.{suffix}"
    storage.put_bytes(key, file.file.read(), content_type=file.content_type or "audio/wav")

    # The complete recording supersedes any live preview still running.
    if meeting.is_live:
        meeting.is_live = False
        live.stop(str(meeting_id))

    meeting.audio_key = key
    meeting.status = MeetingStatus.uploaded
    meeting.error = None
    # Reported by the browser that recorded it: see Meeting.background_ms.
    meeting.background_ms = background_ms or None
    meeting.silent_ms = silent_ms or None
    db.commit()

    process_meeting_task.delay(str(meeting.id))
    progress.publish(str(meeting.id), "queued", 0, "Queued for processing")
    return meeting


@router.post("/{meeting_id}/reprocess", response_model=MeetingOut)
def reprocess(
    meeting_id: uuid.UUID,
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
) -> Meeting:
    """Re-run the pipeline - e.g. after enrolling voices that were missing."""
    meeting = access.load_meeting(db, meeting_id, user)
    if not meeting.audio_key:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "This meeting has no audio")
    # "uploaded" is queued-but-not-started; requeueing it would run it twice.
    if meeting.status in (MeetingStatus.uploaded, MeetingStatus.processing):
        # A live job reports at least every few seconds (every few minutes while
        # waiting to retry a busy provider). Silence longer than that means the
        # worker died mid-run - a crash or a restart - and the meeting would
        # otherwise be stuck as "processing" forever.
        quiet = progress.seconds_since_update(str(meeting.id))
        if quiet is not None and quiet < STALE_PROCESSING_SECONDS:
            raise HTTPException(status.HTTP_409_CONFLICT, "This meeting is already processing")
        log.warning("Meeting %s was processing but silent for %ss; requeueing", meeting.id, quiet)

    meeting.status = MeetingStatus.uploaded
    meeting.error = None
    db.commit()

    process_meeting_task.delay(str(meeting.id))
    progress.publish(str(meeting.id), "queued", 0, "Queued for processing")
    return meeting


@router.get("", response_model=list[MeetingOut])
def list_meetings(
    q: str | None = Query(default=None, description="Search titles and transcript text"),
    status_filter: MeetingStatus | None = Query(default=None, alias="status"),
    limit: int = Query(default=50, le=200),
    offset: int = 0,
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
) -> list[Meeting]:
    """Meeting history, limited to what this person may see.

    Search is keyword-based over titles, transcripts and summaries. Semantic
    search across history is the intended next step - see README "Searching
    history"; `minutes.embedding` is already in the schema for it.
    """
    stmt = select(Meeting).options(
        selectinload(Meeting.series), selectinload(Meeting.department)
    )

    allowed = access.visible_clause(user)
    if allowed is not None:
        stmt = stmt.where(allowed)

    if status_filter:
        stmt = stmt.where(Meeting.status == status_filter)

    if q:
        pattern = f"%{q}%"
        matching = select(Segment.meeting_id).where(Segment.text.ilike(pattern))
        stmt = stmt.where(or_(Meeting.title.ilike(pattern), Meeting.id.in_(matching)))

    stmt = stmt.order_by(Meeting.started_at.desc()).limit(limit).offset(offset)
    return list(db.execute(stmt).scalars())


@router.get("/{meeting_id}", response_model=MeetingDetail)
def get_meeting(
    meeting_id: uuid.UUID,
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
) -> Meeting:
    return _load(db, meeting_id, user)


@router.get("/{meeting_id}/audio-url")
def audio_url(
    meeting_id: uuid.UUID,
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
) -> dict:
    """Hand back a short-lived playback URL.

    The token goes in the query string because <audio src> cannot send an
    Authorization header. It is scoped to this one meeting and expires in 15
    minutes, so a leaked URL exposes one recording briefly rather than the
    bearer's whole session. Department access is checked here, when the token
    is issued - the stream endpoint trusts the signature.
    """
    meeting = access.load_meeting(db, meeting_id, user)
    if not meeting.audio_key:
        detail = (
            "The recording was deleted under the retention policy"
            if meeting.audio_deleted_at
            else "No audio for this meeting"
        )
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail)

    # Meetings processed before playback copies existed have none. Build one in
    # the background - this request still answers with the original, which is
    # all some browsers can be given anyway, and the next load gets the copy.
    if not meeting.playback_key:
        transcode_playback_task.delay(str(meeting_id))

    token = sign_resource(str(meeting_id))
    return {"url": f"/api/meetings/{meeting_id}/audio?token={token}"}


@router.get("/{meeting_id}/audio")
def stream_audio(
    meeting_id: uuid.UUID,
    request: Request,
    token: str = Query(...),
    db: Session = Depends(get_db),
):
    """Stream the recording. Authorised by the signed token, not a bearer header.

    Range requests matter here: a browser asks for a byte range to start
    playing and to seek, and Safari on iOS refuses to play a response that
    cannot answer one - the player just shows "Error".
    """
    if not verify_resource(str(meeting_id), token):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Invalid or expired link")

    meeting = db.get(Meeting, meeting_id)
    if meeting is None or not meeting.audio_key:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No audio for this meeting")

    # The AAC copy when there is one: what the browser recorded is often
    # unplayable elsewhere - Chrome's WebM is silent on every iPhone - and
    # carries no duration, which is why the player sits at 0:00.
    key = meeting.playback_key if meeting.playback_key and storage.exists(meeting.playback_key) else meeting.audio_key
    suffix = key.rsplit(".", 1)[-1].lower()
    media_type = {
        "webm": "audio/webm", "m4a": "audio/mp4", "mp4": "audio/mp4",
        "mp3": "audio/mpeg", "wav": "audio/wav", "ogg": "audio/ogg",
    }.get(suffix, "application/octet-stream")

    path = storage.local_path(key)
    if path is not None:
        if not path.exists():
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Recording file is missing")
        # FileResponse answers Range requests and sets Content-Length itself.
        return FileResponse(path, media_type=media_type, headers={"Cache-Control": "private, max-age=3600"})

    range_header = request.headers.get("range")
    try:
        body, length, content_range = storage.open_range(key, range_header)
    except Exception:  # noqa: BLE001 - a missing object, or a range past the end
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Recording file is missing") from None

    headers = {"Accept-Ranges": "bytes", "Cache-Control": "private, max-age=3600"}
    if length is not None:
        headers["Content-Length"] = str(length)
    if content_range:
        headers["Content-Range"] = content_range
    return StreamingResponse(
        body,
        status_code=status.HTTP_206_PARTIAL_CONTENT if content_range else status.HTTP_200_OK,
        media_type=media_type,
        headers=headers,
    )


@router.post("/{meeting_id}/speakers", response_model=MeetingDetail)
def relabel_speaker(
    meeting_id: uuid.UUID,
    payload: RelabelRequest,
    db: Session = Depends(get_db),
    caller: User = Depends(current_user),
) -> Meeting:
    """Correct who a speaker was.

    Corrections are sticky (`is_manual`), so a later reprocess will not undo
    them, and by default the corrected speaker's audio is harvested into a new
    enrollment sample - the system gets better at recognising that person with
    every correction, which is the cheapest possible enrollment path.
    """
    if not features.is_enabled(db, "speaker_relabel_enabled"):
        raise HTTPException(
            status.HTTP_403_FORBIDDEN,
            "Speaker correction is turned off. An administrator can enable it "
            "under Users & Voices.",
        )

    meeting = _load(db, meeting_id, caller)

    participant = next(
        (p for p in meeting.participants if p.speaker_label == payload.speaker_label), None
    )
    if participant is None:
        raise HTTPException(
            status.HTTP_404_NOT_FOUND,
            f"No speaker {payload.speaker_label!r} in this meeting",
        )

    if payload.user_id:
        user = db.get(User, payload.user_id)
        if user is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "User not found")
        participant.user_id = user.id
        participant.display_name = payload.display_name or user.full_name
    else:
        participant.user_id = None
        participant.display_name = payload.display_name or participant.display_name

    participant.is_manual = True
    participant.confidence = 1.0
    db.commit()

    if payload.enroll and participant.user_id:
        harvest_voiceprint_task.delay(
            str(meeting.id), participant.speaker_label, str(participant.user_id)
        )

    return _load(db, meeting_id, caller)


@router.get("/{meeting_id}/events")
async def stream_progress(meeting_id: uuid.UUID) -> StreamingResponse:
    """Server-Sent Events stream of processing progress.

    Note: EventSource cannot set an Authorization header, so this endpoint is
    not behind the JWT dependency. It leaks only stage/percent for a UUID the
    caller must already know. Before production, move this behind a short-lived
    signed query token - see README "Security notes".
    """
    mid = str(meeting_id)

    async def event_stream():
        import redis.asyncio as aioredis

        # Replay the last known state so a late subscriber is not left blank.
        snapshot = progress.last_state(mid)
        if snapshot:
            yield f"data: {json.dumps(snapshot)}\n\n"

        client = aioredis.Redis.from_url(settings.redis_url)
        pubsub = client.pubsub()
        await pubsub.subscribe(progress.channel(mid))
        try:
            while True:
                message = await pubsub.get_message(
                    ignore_subscribe_messages=True, timeout=15.0
                )
                if message is None:
                    yield ": keep-alive\n\n"  # keeps proxies from closing the stream
                    continue

                data = message["data"]
                text = data.decode() if isinstance(data, bytes) else str(data)
                yield f"data: {text}\n\n"

                try:
                    if json.loads(text).get("stage") in (
                        "done", "failed", "minutes_done", "minutes_failed"
                    ):
                        break
                except json.JSONDecodeError:
                    pass
        except asyncio.CancelledError:
            raise
        finally:
            await pubsub.unsubscribe(progress.channel(mid))
            await pubsub.aclose()
            await client.aclose()

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.get("/stats/overview")
def overview(
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
) -> dict:
    """Headline numbers, counting only the meetings this person can open."""
    allowed = access.visible_clause(user)

    def scoped(stmt):
        return stmt if allowed is None else stmt.where(allowed)

    by_status = dict(
        db.execute(
            scoped(select(Meeting.status, func.count(Meeting.id))).group_by(Meeting.status)
        ).all()
    )
    speakers = select(func.count(Participant.id)).where(Participant.user_id.is_not(None))
    if allowed is not None:
        speakers = speakers.join(Meeting, Meeting.id == Participant.meeting_id).where(allowed)
    return {
        "total_meetings": int(sum(by_status.values())),
        "by_status": {k.value: v for k, v in by_status.items()},
        "total_hours": round(
            float(
                db.execute(
                    scoped(select(func.coalesce(func.sum(Meeting.duration_seconds), 0.0)))
                ).scalar_one()
            )
            / 3600,
            2,
        ),
        "identified_speakers": int(db.execute(speakers).scalar_one()),
    }


@router.delete("/{meeting_id}/audio", response_model=MeetingOut)
def delete_recording(
    meeting_id: uuid.UUID,
    db: Session = Depends(get_db),
    admin: User = Depends(require_admin),
) -> Meeting:
    """Delete a meeting's recording, keeping its transcript and minutes.

    Administrators only. The meeting is stamped the same way the retention job
    stamps it, so the page explains that the recording is gone.
    """
    meeting = db.get(Meeting, meeting_id)
    if meeting is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Meeting not found")
    if not meeting.audio_key:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "This meeting has no recording")
    if meeting.status in (MeetingStatus.uploaded, MeetingStatus.processing) or meeting.is_live:
        raise HTTPException(
            status.HTTP_409_CONFLICT, "Wait for processing to finish before deleting the recording"
        )

    storage.delete(meeting.audio_key)
    if meeting.playback_key:
        storage.delete(meeting.playback_key)
        meeting.playback_key = None
    meeting.audio_key = None
    meeting.audio_deleted_at = datetime.now(timezone.utc)
    db.commit()
    log.info("Administrator %s deleted the recording of meeting %s", admin.email, meeting_id)
    return meeting


@router.delete("/{meeting_id}", status_code=status.HTTP_204_NO_CONTENT, response_model=None)
def delete_meeting(
    meeting_id: uuid.UUID,
    db: Session = Depends(get_db),
    admin: User = Depends(require_admin),
) -> None:
    """Delete a meeting with its recording, transcript and minutes. Administrators only."""
    meeting = db.get(Meeting, meeting_id)
    if meeting is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Meeting not found")
    if meeting.audio_key:
        storage.delete(meeting.audio_key)
    if meeting.playback_key:
        storage.delete(meeting.playback_key)
    if meeting.is_live:
        live.stop(str(meeting_id))
    db.delete(meeting)
    db.commit()
    log.info("Administrator %s deleted meeting %s", admin.email, meeting_id)
