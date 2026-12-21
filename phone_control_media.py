"""Amazon Music metadata and timeline access through Windows GSMTC."""
from __future__ import annotations

import asyncio
import base64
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


async def _read_artwork(properties):
    """Read the session thumbnail as a small data URI; artwork is optional."""
    thumbnail = getattr(properties, "thumbnail", None)
    if thumbnail is None:
        return None
    stream = None
    reader = None
    try:
        from winrt.windows.storage.streams import DataReader
        stream = await thumbnail.open_read_async()
        size = int(stream.size)
        if size <= 0 or size > 2 * 1024 * 1024:
            return None
        reader = DataReader(stream.get_input_stream_at(0))
        await reader.load_async(size)
        payload = bytearray(size)
        reader.read_bytes(payload)
        content_type = str(getattr(stream, "content_type", "") or "image/jpeg")
        if not content_type.startswith("image/"):
            content_type = "image/jpeg"
        return "data:" + content_type + ";base64," + base64.b64encode(payload).decode("ascii")
    except Exception:
        return None
    finally:
        try:
            if reader is not None:
                reader.close()
        except Exception:
            pass
        try:
            if stream is not None:
                stream.close()
        except Exception:
            pass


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
    updated_iso = None
    # WinRT may return its zero/default FILETIME (1601-01-01). Ignore it.
    if updated is not None:
        try:
            if updated.year >= 2000:
                updated_iso = updated.isoformat()
                if status == PlaybackStatus.PLAYING:
                    age = (datetime.now(timezone.utc) - updated).total_seconds()
                    position += max(0.0, min(age, 5.0))
        except (TypeError, ValueError, OverflowError):
            updated_iso = None

    artwork = await _read_artwork(properties)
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
        "updated_at": updated_iso,
        "artwork_data_uri": artwork,
    }

async def _control_amazon_session(action: str):
    from winrt.windows.media.control import (
        GlobalSystemMediaTransportControlsSessionManager as SessionManager,
        GlobalSystemMediaTransportControlsSessionPlaybackStatus as PlaybackStatus,
    )
    manager = await SessionManager.request_async()
    session = select_amazon_session(manager)
    if session is None:
        return {"ok": False, "message": "No Amazon Music playback session detected."}
    playback = session.get_playback_info()
    status = playback.playback_status
    if action == "play_pause":
        if status == PlaybackStatus.PLAYING:
            success = await session.try_pause_async()
            verb = "Paused"
        else:
            success = await session.try_play_async()
            verb = "Playing"
    elif action == "next":
        success = await session.try_skip_next_async()
        verb = "Skipped to the next track"
    elif action == "previous":
        success = await session.try_skip_previous_async()
        verb = "Skipped to the previous track"
    else:
        raise ValueError("Unsupported Amazon Music action.")
    return {
        "ok": bool(success),
        "message": verb + "." if success else "Amazon Music did not accept the playback command.",
    }


def control_amazon_music(action: str):
    """Control only the detected Amazon Music GSMTC session, never another media app."""
    action = str(action or "").strip().lower()
    if action not in {"play_pause", "next", "previous"}:
        return {"ok": False, "message": "Unsupported Amazon Music action."}
    try:
        return asyncio.run(asyncio.wait_for(_control_amazon_session(action), timeout=6))
    except ImportError:
        return {"ok": False, "message": "Windows media integration is not installed."}
    except Exception:
        return {"ok": False, "message": "Amazon Music playback is temporarily unavailable."}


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


class RepeatFiveController:
    """Repeat one Amazon track five times using the session seek API.

    The controller seeks back to the beginning only after observing the same
    track reach its end. It stops if the session or track changes.
    """
    def __init__(self):
        import threading
        self._lock = threading.Lock()
        self._state = {
            "active": False, "current_play": 0, "target_plays": 5,
            "track": None, "message": "Not running",
        }
        self._thread = None
        self._stop = threading.Event()

    def state(self):
        with self._lock:
            return dict(self._state)

    def _set(self, **values):
        with self._lock:
            self._state.update(values)

    def start(self):
        if self.state()["active"]:
            return {"ok": False, "message": "A five-play repeat is already running."}
        try:
            prepared = asyncio.run(asyncio.wait_for(self._prepare(), timeout=6))
        except ImportError:
            return {"ok": False, "message": "Windows media integration is not installed."}
        except Exception:
            return {"ok": False, "message": "Could not access the Amazon Music session."}
        if not prepared.get("ok"):
            return {"ok": False, "message": prepared.get("message", "Amazon Music is not ready.")}
        self._stop.clear()
        self._set(
            active=True, current_play=1, target_plays=5,
            track=prepared["track"], message="Playing 1 of 5",
        )
        import threading
        self._thread = threading.Thread(target=self._run, name="AmazonMusicRepeatFive", daemon=True)
        self._thread.start()
        return {"ok": True, "message": "Restarted the current track. Playing 1 of 5."}

    async def _prepare(self):
        from winrt.windows.media.control import GlobalSystemMediaTransportControlsSessionManager as SessionManager
        manager = await SessionManager.request_async()
        session = select_amazon_session(manager)
        if session is None:
            return {"ok": False, "message": "No Amazon Music playback session detected."}
        props = await session.try_get_media_properties_async()
        timeline = session.get_timeline_properties()
        start = timeline.start_time.total_seconds()
        duration = timeline.end_time.total_seconds() - start
        if duration <= 0:
            return {"ok": False, "message": "Amazon Music has not provided a usable track duration."}
        if not props.title:
            return {"ok": False, "message": "Amazon Music has not provided the current track title."}
        seeked = await session.try_change_playback_position_async(
            int(timeline.start_time.total_seconds() * 10_000_000)
        )
        if not seeked:
            return {"ok": False, "message": "Amazon Music did not allow seeking this track."}
        playback = session.get_playback_info()
        status_name = str(getattr(playback.playback_status, "name", playback.playback_status)).casefold()
        if "playing" not in status_name:
            await session.try_play_async()
        return {
            "ok": True,
            "track": {
                "title": str(props.title or ""),
                "artist": str(props.artist or props.album_artist or ""),
                "album": str(props.album_title or ""),
                "duration_seconds": duration,
            },
        }

    async def _tick(self):
        from winrt.windows.media.control import GlobalSystemMediaTransportControlsSessionManager as SessionManager
        manager = await SessionManager.request_async()
        session = select_amazon_session(manager)
        if session is None:
            return {"stop": "Amazon Music session disappeared."}
        props = await session.try_get_media_properties_async()
        signature = (
            str(props.title or ""),
            str(props.artist or props.album_artist or ""),
            str(props.album_title or ""),
        )
        state = self.state()
        expected = state["track"]
        if signature != (expected["title"], expected["artist"], expected["album"]):
            return {"stop": "Track changed; repeat-five stopped to avoid repeating the wrong song."}
        playback = session.get_playback_info()
        status_name = str(getattr(playback.playback_status, "name", playback.playback_status)).casefold()
        if "playing" not in status_name:
            return {}
        timeline = session.get_timeline_properties()
        start = timeline.start_time.total_seconds()
        duration = timeline.end_time.total_seconds() - start
        position = timeline.position.total_seconds() - start
        if duration <= 0 or position < duration - 1.0:
            return {}
        completed = state["current_play"]
        if completed >= 5:
            return {"finished": True}
        seeked = await session.try_change_playback_position_async(
            int(timeline.start_time.total_seconds() * 10_000_000)
        )
        if not seeked:
            return {"stop": "Amazon Music refused the seek request; repeat-five stopped."}
        return {"next_play": completed + 1}

    def _run(self):
        while not self._stop.wait(0.5):
            try:
                result = asyncio.run(asyncio.wait_for(self._tick(), timeout=5))
            except Exception:
                self._set(active=False, message="Media session unavailable; repeat-five stopped.")
                return
            if result.get("stop"):
                self._set(active=False, message=result["stop"])
                return
            if result.get("finished"):
                self._set(active=False, current_play=5, message="Finished: 5 plays completed.")
                return
            if result.get("next_play"):
                play = result["next_play"]
                self._set(current_play=play, message=f"Playing {play} of 5")
        self._set(active=False, message="Repeat-five cancelled.")

    def cancel(self):
        self._stop.set()
        self._set(active=False, message="Repeat-five cancelled.")
        return {"ok": True, "message": "Repeat-five cancelled."}
