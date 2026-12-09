"""Amazon Music metadata and timeline access through Windows GSMTC."""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone


def _is_amazon_session(session) -> bool:
    app_id = str(getattr(session, "source_app_user_model_id", "") or "")
    return "amazon" in app_id.casefold()


def select_amazon_session(manager):
    """Select only an Amazon-owned media session; never expose another app's track."""
    sessions = list(manager.get_sessions() or [])
    current = manager.get_current_session()
    ordered = ([current] if current is not None else []) + [
        item for item in sessions if item is not current
    ]
    return next((item for item in ordered if _is_amazon_session(item)), None)


async def _read_snapshot():
    from winrt.windows.media.control import (
        GlobalSystemMediaTransportControlsSessionManager as SessionManager,
        GlobalSystemMediaTransportControlsSessionPlaybackStatus as PlaybackStatus,
    )

    manager = await SessionManager.request_async()
    session = select_amazon_session(manager)
    if session is None:
        return {
            "available": False,
            "message": "No Amazon Music playback session detected. Start playing something in the Amazon Music Windows app.",
        }

    properties = await session.try_get_media_properties_async()
    timeline = session.get_timeline_properties()
    playback = session.get_playback_info()

    start = timeline.start_time.total_seconds()
    position = max(0.0, timeline.position.total_seconds() - start)
    duration = max(0.0, timeline.end_time.total_seconds() - start)
    status = playback.playback_status
    status_name = getattr(status, "name", str(status)).casefold()
    updated = timeline.last_updated_time
    if updated is not None and getattr(status, "value", None) == PlaybackStatus.PLAYING.value:
        try:
            age = (datetime.now(timezone.utc) - updated).total_seconds()
            position += max(0.0, min(age, 10.0))
        except (TypeError, ValueError):
            pass

    return {
        "available": True,
        "app": "Amazon Music",
        "title": str(properties.title or ""),
        "artist": str(properties.artist or properties.album_artist or ""),
        "album": str(properties.album_title or ""),
        "playback": status_name,
        "is_playing": status == PlaybackStatus.PLAYING,
        "position_seconds": min(position, duration) if duration else position,
        "duration_seconds": duration,
        "updated_at": updated.isoformat() if updated else None,
    }


def get_amazon_music_snapshot():
    """Return a safe, compact snapshot; gracefully degrade if WinRT is unavailable."""
    try:
        return asyncio.run(asyncio.wait_for(_read_snapshot(), timeout=5))
    except ImportError:
        return {
            "available": False,
            "message": "Windows media integration is not installed. Run the phone-control installer again to install its media component.",
        }
    except Exception:
        return {
            "available": False,
            "message": "Amazon Music media details are temporarily unavailable. Make sure the Windows app is open and try again.",
        }
