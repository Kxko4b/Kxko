"""Provider retry, NVIDIA recovery handoff and owner status helpers."""

from __future__ import annotations

from kxko_core import redaction as _core_redaction

import json
import sqlite3
import time
import os
from contextlib import closing, contextmanager

from pathlib import Path



MAX_MEMORY_CONTENT_CHARS = 20000


def redact_sensitive(content):
    return _core_redaction.redact_sensitive(content, MAX_MEMORY_CONTENT_CHARS)


def _v2_owner_review_retry_due(runtime_task, active_goal, current_time=None):
    """Check whether any active owner goal has reached its scheduled review retry."""
    if not isinstance(runtime_task, dict) or runtime_task.get("status") != "paused":
        return False
    checkpoint = runtime_task.get("checkpoint", {})
    if not isinstance(checkpoint, dict) or not checkpoint.get("owner_review_hold_reported"):
        return False
    goal_is_active = (
        isinstance(active_goal, (list, tuple))
        and len(active_goal) >= 3
        and str(active_goal[2]).casefold() == "active"
    )
    if not goal_is_active:
        return False
    try:
        retry_after = float(checkpoint.get("owner_review_retry_after") or 0)
    except (TypeError, ValueError):
        retry_after = 0
    now_value = time.time() if current_time is None else float(current_time)
    return retry_after <= now_value



def _v2_should_park_owner_review_hold(
    runtime_task, active_goal, owner_task_messages=None, current_time=None,
):
    """Park an owner task only after its one clean retry was used or is unavailable.

    A reported review hold intentionally allows one fresh-session retry of an
    active owner goal. The scheduler must not hide that retry behind its own
    hold guard; doing so strands the task in a no-work loop.
    """
    if not isinstance(runtime_task, dict) or runtime_task.get("status") != "paused":
        return False
    checkpoint = runtime_task.get("checkpoint", {})
    if not isinstance(checkpoint, dict) or not checkpoint.get("owner_review_hold_reported"):
        return False
    if owner_task_messages:
        return False
    if _v2_owner_review_retry_due(runtime_task, active_goal, current_time=current_time):
        return False

    goal_is_active = (
        isinstance(active_goal, (list, tuple))
        and len(active_goal) >= 3
        and str(active_goal[2]).casefold() == "active"
    )
    clean_retry_available = (
        goal_is_active and not bool(checkpoint.get("owner_goal_resume_attempted"))
    )
    return not clean_retry_available


def continuous_agent_enabled():
    """Use the continuous owner-task executor by default when its gateway is configured.

    An explicit false environment setting remains an emergency rollback switch.
    """
    setting = os.environ.get("KXKO_V2_AGENT_ENABLED", "").strip().casefold()
    if setting in {"0", "false", "no", "off"}:
        return False
    return bool(os.environ.get("KXKO_AGENT_SECRET", "").strip())


def _v2_provider_retry_remaining(runtime_task, current_time=None):
    """Avoid hammering exhausted AI providers after a transport-wide failure."""
    checkpoint = runtime_task.get("checkpoint") if isinstance(runtime_task, dict) else {}
    session = checkpoint.get("agent_session") if isinstance(checkpoint, dict) else {}
    if not isinstance(session, dict):
        return 0
    reason = str(session.get("reason") or "")
    if not reason.startswith((
        "model_transport_failed",
        "model_transport_failed_after_nvidia_escalation",
    )):
        return 0
    try:
        retry_seconds = int(os.environ.get("KXKO_V2_PROVIDER_FAILURE_BACKOFF_SECONDS", "15"))
    except (TypeError, ValueError):
        retry_seconds = 15
    # Keep a short cooldown so recovery is responsive without instantly
    # hammering providers that have just returned quota/transport failures.
    retry_seconds = max(5, min(600, retry_seconds))
    try:
        failed_at = float(session.get("updated_at") or runtime_task.get("updated_at") or 0)
    except (TypeError, ValueError):
        failed_at = 0
    if failed_at <= 0:
        return 0
    now_value = time.time() if current_time is None else float(current_time)
    return max(0, int(retry_seconds - (now_value - failed_at)))


def _v2_nvidia_verified_recovery_waiting():
    """Wake the autonomous scheduler early when NVIDIA has verified a recovery handoff."""
    state_dir = Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "KxkoSync"
    incident_db = state_dir / "recovery_incidents.sqlite3"
    if not incident_db.exists():
        return False
    try:
        with closing(sqlite3.connect(
            f"file:{incident_db.as_posix()}?mode=ro", uri=True, timeout=1
        )) as con:
            row = con.execute(
                "SELECT 1 FROM incidents WHERE status IN "
                "('verified_diagnosis_safe_to_resume','verified_main_push_owner_review') "
                "AND updated_at >= ? ORDER BY updated_at DESC LIMIT 1",
                (time.time() - 1800,),
            ).fetchone()
        return bool(row)
    except (sqlite3.Error, OSError):
        return False


def _v2_nvidia_recovery_incident(task_id, pause_reason):
    """Read the latest independent NVIDIA incident record for this exact paused task."""
    state_dir = Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "KxkoSync"
    incident_db = state_dir / "recovery_incidents.sqlite3"
    if not incident_db.exists():
        return None
    try:
        with closing(sqlite3.connect(f"file:{incident_db.as_posix()}?mode=ro", uri=True, timeout=2)) as con:
            row = con.execute(
                "SELECT status,diagnosis_json,updated_at FROM incidents "
                "WHERE task_id=? AND reason=? ORDER BY updated_at DESC LIMIT 1",
                (str(task_id), str(pause_reason)),
            ).fetchone()
    except (sqlite3.Error, OSError):
        return None
    if not row:
        return None
    status, raw, updated_at = row
    try:
        stored = json.loads(raw or "{}")
    except (TypeError, ValueError):
        stored = {}
    if not isinstance(stored, dict):
        stored = {}
    return {
        "status": str(status or "unknown"),
        "diagnosis": stored,
        "updated_at": float(updated_at or 0),
    }


def _v2_nvidia_restricted_alternative_handoff(incident, stored, analysis):
    """Allow a fresh task only around a specifically denied shell action, never through it."""
    if (
        not isinstance(incident, dict)
        or incident.get("status") != "diagnosed_owner_review_required"
        or not isinstance(analysis, dict)
        or analysis.get("requires_owner_approval") is not True
        or analysis.get("code_change_required") is not False
        or str(analysis.get("confidence") or "").casefold() != "high"
        or not isinstance(analysis.get("safe_repair_plan"), list)
        or not analysis.get("safe_repair_plan")
        or not analysis.get("verification_plan")
    ):
        return None

    evidence = json.dumps({
        "root_cause": analysis.get("root_cause", ""),
        "evidence": analysis.get("evidence", ""),
        "safe_repair_plan": analysis.get("safe_repair_plan", []),
    }, ensure_ascii=False, default=str).casefold()
    # Match only a concrete host-preflight denial. Plain word co-occurrence is
    # not enough: a diagnosis can mention "host preflight" or "run_shell" while
    # explicitly saying no denial was recorded.
    denial_markers = (
        "host_preflight",
        "host preflight denied",
        "host preflight denial",
        "host preflight blocked",
        "host preflight restriction",
        "blocked by host preflight",
    )
    denies_preflight = any(marker in evidence for marker in denial_markers)
    negated = (
        "no host preflight" in evidence
        or "no host_preflight" in evidence
        or "not blocked by host preflight" in evidence
        or "no run_shell denial" in evidence
    )
    if "run_shell" not in evidence or not denies_preflight or negated:
        return None

    # This is deliberately not an approval-free repair. It only lets the primary
    # agent make progress with unrelated, already-authorised tools. Any external
    # file operation must still go through the normal exact-action owner approval.
    return {
        **analysis,
        "verified_recovery": {
            "mode": "restricted_alternative",
            "code_change_required": False,
            "owner_approval_required": True,
            "blocked_operations": ["run_shell"],
            "nvidia_model": stored.get("model"),
            "verified_at": incident.get("updated_at"),
        },
    }


def _v2_nvidia_safe_recovery_diagnosis(task_id, pause_reason):
    """Return a verified recovery handoff or a tightly restricted alternative path."""
    incident = _v2_nvidia_recovery_incident(task_id, pause_reason)
    if not incident:
        return None
    stored = incident.get("diagnosis", {})
    if not isinstance(stored, dict):
        return None
    analysis = stored.get("analysis", {})
    if not isinstance(analysis, dict):
        return None

    restricted = _v2_nvidia_restricted_alternative_handoff(incident, stored, analysis)
    if restricted is not None:
        return restricted

    strict_gate = (
        analysis.get("requires_owner_approval") is False
        and str(analysis.get("confidence") or "").casefold() == "high"
    )
    approved_repair_gate = (
        incident.get("status") == "verified_main_push_owner_review"
        and stored.get("owner_approval_active") is True
        and isinstance(analysis.get("confidence_score"), (int, float))
        and not isinstance(analysis.get("confidence_score"), bool)
        and 25 <= analysis.get("confidence_score") <= 100
    )
    common_gate = (
        (strict_gate or approved_repair_gate)
        and isinstance(analysis.get("safe_repair_plan"), list)
        and bool(analysis.get("safe_repair_plan"))
        and bool(analysis.get("verification_plan"))
    )
    if not common_gate:
        return None

    if incident.get("status") in {
        "verified_diagnosis_safe_to_resume",
        "diagnosed_no_code_change_required",
    }:
        if analysis.get("code_change_required") is not False:
            return None
        return {
            **analysis,
            "verified_recovery": {
                "mode": "diagnosis_only",
                "code_change_required": False,
                "nvidia_model": stored.get("model"),
                "verified_at": incident.get("updated_at"),
            },
        }

    if incident.get("status") == "verified_main_push_owner_review":
        repair = stored.get("repair", {})
        if (
            not isinstance(repair, dict)
            or analysis.get("code_change_required") is not True
            or repair.get("pushed_to_main") is not True
            or repair.get("force_pushed") is not False
        ):
            return None
        return {
            **analysis,
            "verified_recovery": {
                "mode": "tested_code_repair",
                "branch": "main",
                "changed_files": repair.get("changed_files", []),
                "verification": repair.get("verification"),
                "nvidia_model": stored.get("model"),
                "verified_at": incident.get("updated_at"),
            },
        }
    return None


def _v2_nvidia_recovery_hold_details(task_id, pause_reason):
    """Describe why the supervisor has not authorised a recovery handoff."""
    incident = _v2_nvidia_recovery_incident(task_id, pause_reason)
    if not incident:
        return "No matching incident record is available in the supervisor journal."
    stored = incident.get("diagnosis", {})
    analysis = stored.get("analysis", {}) if isinstance(stored, dict) else {}
    repair = stored.get("repair", {}) if isinstance(stored, dict) else {}
    parts = ["supervisor_status=" + str(incident.get("status") or "unknown")]
    if isinstance(analysis, dict):
        if analysis.get("confidence") is not None:
            parts.append("confidence=" + str(analysis.get("confidence")))
        if analysis.get("requires_owner_approval") is not None:
            parts.append("requires_owner_approval=" + str(analysis.get("requires_owner_approval")))
        if analysis.get("code_change_required") is not None:
            parts.append("code_change_required=" + str(analysis.get("code_change_required")))
        root_cause = str(analysis.get("root_cause") or analysis.get("diagnosis") or "").strip()
        if root_cause:
            parts.append("diagnosis=" + redact_sensitive(root_cause)[:350])
    if isinstance(repair, dict) and repair.get("error"):
        parts.append("repair=" + redact_sensitive(str(repair.get("error")))[:500])
    return " | ".join(parts)


def _v2_owner_status_reply(result, goal_text):
    """Return an honest owner-facing update when a V2 session has no final text."""
    def value(name, default=""):
        return result.get(name, default) if isinstance(result, dict) else getattr(result, name, default)

    content = value("content", "")
    status = str(value("status", "paused") or "paused")
    reason = str(value("reason", "") or "").strip().casefold()
    goal = str(goal_text or "the active task").strip()[:240]
    provider_markers = (
        "openrouter", "groq", "gemini", "cohere", "requesty",
        "free-models-per-day", "rate limit", "quota exhausted",
        "add 10 credits", "add credits", "purchase credits",
        "http 429", "http 502", "http 503", "http 504",
        "provider gateway", "native tool gateway",
    )
    if isinstance(content, str) and content.strip():
        public_content = content.strip()
        if status == "paused" and any(
            marker in public_content.casefold() for marker in provider_markers
        ):
            return (
                "I’m temporarily unable to continue " + goal +
                " because the AI service is unavailable. Your task and progress checkpoint "
                "are preserved; no payment or account changes are needed."
            )
        return redact_sensitive(public_content).strip()[:4000]
    # Internal transport/provider diagnostics are for the developer console,
    # never the owner-facing chat. In particular, never repeat upstream
    # billing or quota advice as if it were a required owner action.
    provider_unavailable = any(marker in reason for marker in (
        "provider", "gateway", "openrouter", "groq", "gemini", "cohere",
        "requesty", "rate limit", "quota", "http 429", "http 502",
        "http 503", "http 504", "credit", "billing", "ollama",
        "model_transport_failed",
    ))
    if status == "approval_required":
        return (
            "I’m paused at an owner-permission checkpoint while I verify the live status "
            "of an earlier operation for " + goal + ". I have not repeated the protected "
            "operation. I’ll continue once its permission state is resolved."
        )
    if status == "paused":
        if provider_unavailable:
            return (
                "I’m temporarily unable to continue " + goal +
                " because the AI service is unavailable. Your task and progress checkpoint "
                "are preserved; no payment or account changes are needed."
            )
        if "blender_geometry_not_changed" in reason:
            return (
                "I couldn't verify a real geometry change in the current Blender session for "
                + goal + ". The task is saved; the next attempt must inspect the existing scene "
                "and diagnose the failed edit before trying a different modelling action."
            )
        return (
            "I’ve paused " + goal + " at a safe checkpoint. Your progress is preserved, "
            "and I’ll continue from that point rather than starting over."
        )
    if status == "cancelled":
        return "I stopped the current session for " + goal + ". No further operation was started."
    if status == "completed":
        return (
            "The session for " + goal +
            " ended, but it did not return a written summary. I’m checking the saved activity "
            "before claiming the work is complete."
        )
    return (
        "The session for " + goal + " ended before completion. The saved task checkpoint "
        "is preserved, and no completion is being claimed."
    )
