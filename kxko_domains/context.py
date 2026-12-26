"""Bounded model-context construction and session redaction helpers."""

from __future__ import annotations

from kxko_core import redaction as _core_redaction

import json
import re

from kxko_core.redaction import REDACTION_PATTERNS as _REDACTION_PATTERNS



MAX_MEMORY_CONTENT_CHARS = 20000


def redact_sensitive(content):
    return _core_redaction.redact_sensitive(content, MAX_MEMORY_CONTENT_CHARS)


def compact_gateway_user_context(user, task="complex_work"):
    """Trim cloud prompts while preserving the active task and essential evidence."""
    if not isinstance(user, dict):
        return {"input": str(user)[:6000]}

    if task == "decision_eval":
        return {
            "goal": str(user.get("goal", ""))[:500],
            "planned_action": user.get("planned_action"),
            "actual_result": str(user.get("actual_result", ""))[:2200],
            "reflection": str(user.get("reflection", ""))[:500],
            "previous_evaluations": [
                str(item)[:220] for item in user.get("previous_evaluations", [])[:2]
            ] if isinstance(user.get("previous_evaluations"), list) else [],
        }

    if task == "problem_escalation":
        # Incident reports have a different shape from normal owner-task context.
        # Preserve the evidence that NVIDIA needs instead of compacting it away.
        raw_failures = user.get("provider_failures", [])
        if not isinstance(raw_failures, list):
            raw_failures = [raw_failures] if raw_failures else []
        raw_fields = user.get("required_fields", [])
        if not isinstance(raw_fields, list):
            raw_fields = []
        task_excerpt = user.get("task_excerpt", "")
        if not isinstance(task_excerpt, str):
            task_excerpt = json.dumps(task_excerpt, ensure_ascii=False, default=str)
        return {
            "incident_kind": str(user.get("kind", ""))[:120],
            "requested_profile": str(user.get("requested_profile", ""))[:80],
            "required_fields": [str(item)[:80] for item in raw_fields[:12]],
            "provider_failures": [str(item)[:1200] for item in raw_failures[:10]],
            "task_excerpt": task_excerpt[:6000],
        }

    def clipped(value, string_limit=300, list_limit=5, depth=0):
        if depth > 4:
            return str(value)[:120]
        if isinstance(value, str):
            return value[:string_limit]
        if isinstance(value, dict):
            return {
                str(key)[:80]: clipped(item, string_limit, list_limit, depth + 1)
                for key, item in list(value.items())[:12]
            }
        if isinstance(value, (list, tuple)):
            return [
                clipped(item, string_limit, list_limit, depth + 1)
                for item in list(value)[:list_limit]
            ]
        if value is None or isinstance(value, (bool, int, float)):
            return value
        return str(value)[:120]

    def compact_inspection(value, object_limit=32):
        if not isinstance(value, dict):
            return clipped(value, 1200, 4)
        result = {
            "path": str(value.get("path", ""))[:500],
            "truncated": bool(value.get("truncated", False)),
        }
        raw = value.get("result")
        if isinstance(raw, str):
            try:
                parsed = json.loads(raw)
            except (TypeError, ValueError):
                result["result"] = raw[:4200]
                result["truncated"] = True
                return result
            if isinstance(parsed, dict):
                items = parsed.get("objects", [])
                if not isinstance(items, list):
                    items = []
                keywords = (
                    "kop", "train", "car", "body", "bogie", "wheel", "axle",
                    "chassis", "coach", "icm", "rail", "frame", "cab",
                )
                ranked = sorted(
                    enumerate(items),
                    key=lambda pair: (
                        0 if isinstance(pair[1], dict) and any(
                            word in str(pair[1].get("name", "")).casefold()
                            for word in keywords
                        ) else 1,
                        pair[0],
                    ),
                )
                selected = []
                for _, obj in ranked[:object_limit]:
                    if not isinstance(obj, dict):
                        continue
                    entry = {
                        key: obj[key] for key in (
                            "name", "type", "location", "dimensions",
                            "vertices", "polygons",
                        ) if key in obj
                    }
                    if isinstance(obj.get("materials"), list):
                        entry["materials"] = obj["materials"][:3]
                    selected.append(entry)
                compact = {
                    key: parsed[key] for key in (
                        "scene", "object_count", "objects_truncated", "camera",
                        "render_file", "render_error", "status", "blend_file",
                    ) if key in parsed
                }
                compact["objects"] = selected
                if len(items) > len(selected):
                    compact["objects_truncated"] = True
                result["result"] = json.dumps(
                    compact, ensure_ascii=False, separators=(",", ":")
                )
                result["truncated"] = result["truncated"] or len(items) > len(selected)
                return result
        result["result"] = clipped(raw, 4200, 4)
        return result

    blender_mode = bool(user.get("preferred_blender_file"))
    compact = {
        # The instruction is the owner's actual task specification, not
        # expendable context. Keep it intact; size reduction below removes
        # secondary history and inspection metadata first.
        "instruction": str(user.get("instruction", "")),
        "cycle_number": user.get("cycle_number"),
        "preferred_blender_file": str(user.get("preferred_blender_file", ""))[:500],
        "preferred_blender_project_id": str(user.get("preferred_blender_project_id", ""))[:120],
        "preferred_blender_project_name": str(user.get("preferred_blender_project_name", ""))[:180],
    }

    messages = user.get("phone_messages")
    if isinstance(messages, list) and messages:
        compact["phone_messages"] = [
            {
                "message_id": item.get("message_id"),
                "type": item.get("type"),
                "text": str(item.get("text", ""))[:1100],
            }
            for item in messages[-2:] if isinstance(item, dict)
        ]

    goals = user.get("active_and_previous_goals")
    if isinstance(goals, list):
        active = [item for item in goals if isinstance(item, dict) and item.get("status") == "active"]
        selected_goals = (active or [item for item in goals if isinstance(item, dict)])[:3]
        compact["active_and_previous_goals"] = [
            {
                "id": item.get("id"),
                "description": str(item.get("description", ""))[:650],
                "status": item.get("status"),
            }
            for item in selected_goals
        ]

    inspection = user.get("previous_blender_inspection")
    if inspection:
        compact["previous_blender_inspection"] = compact_inspection(inspection)

    if not blender_mode:
        if user.get("previous_file_read"):
            compact["previous_file_read"] = clipped(user["previous_file_read"], 12000, 3)
        if user.get("projects"):
            compact["projects"] = clipped(user["projects"], 260, 3)
        if user.get("active_project_focus"):
            compact["active_project_focus"] = clipped(user["active_project_focus"], 300, 3)

    if isinstance(user.get("recent_actions"), list):
        compact["recent_actions"] = [
            str(item)[:360] for item in user["recent_actions"][-3:]
        ]
    if isinstance(user.get("previous_evaluations"), list):
        compact["previous_evaluations"] = [
            str(item)[:240] for item in user["previous_evaluations"][:2]
        ]
    if isinstance(user.get("recent_history"), list):
        compact["recent_history"] = clipped(user["recent_history"][:4], 180, 4)
    if isinstance(user.get("workspace"), (list, tuple)):
        compact["workspace"] = clipped(user["workspace"][:14], 100, 14)
    if not blender_mode and isinstance(user.get("recently_failed_actions"), list):
        compact["recently_failed_actions"] = [
            str(item)[:180] for item in user["recently_failed_actions"][:5]
        ]

    # Keep a hard character budget for the user payload so 8K-TPM providers
    # are not sent the entire local memory and inspection history.
    def payload_size():
        return len(json.dumps(compact, ensure_ascii=False, separators=(",", ":")))

    if payload_size() > 9000:
        compact.pop("workspace", None)
    if payload_size() > 9000:
        compact.pop("recent_history", None)
    if payload_size() > 9000:
        compact.pop("recent_actions", None)
    if payload_size() > 9000:
        compact.pop("previous_evaluations", None)
    if payload_size() > 9000 and "previous_blender_inspection" in compact:
        compact["previous_blender_inspection"] = compact_inspection(inspection, object_limit=20)
    if payload_size() > 9000:
        compact.pop("active_and_previous_goals", None)
    if payload_size() > 9000 and "phone_messages" in compact:
        compact["phone_messages"][-1]["text"] = compact["phone_messages"][-1]["text"][:500]
    if payload_size() > 9000:
        compact.pop("previous_blender_inspection", None)
    return compact


def _v2_redact_text(value, max_string_chars=200000):
    """Redact secrets while preserving ISO dates and JSON numeric literals.

    Message content often carries a serialized task payload or tool arguments.
    Replacing a bare JSON number with an unquoted token would break parsing and
    can also mangle epoch timestamps. Quoted strings (including phone numbers
    inside JSON) are still redacted normally.
    """
    text_value = str(value)
    protected = {}

    def protect_value(original):
        token = "__KXKO_PROTECTED_" + str(len(protected)) + "__"
        protected[token] = original
        return token

    def protect(match):
        return protect_value(match.group(0))

    text_value = re.sub(
        r"\b\d{4}-\d{2}-\d{2}(?:[T ](?:[01]\d|2[0-3]):[0-5]\d"
        r"(?::[0-5]\d(?:\.\d+)?)?(?:Z|[+-](?:0\d|1\d|2[0-3]):[0-5]\d)?)?\b",
        protect,
        text_value,
    )
    text_value = re.sub(
        r"(?<=[:\[,])(\s*)(-?\d{8,14}(?:\.\d+)?(?:[eE][+-]?\d+)?)(?=\s*[,}\]])",
        lambda m: m.group(1) + protect_value(m.group(2)),
        text_value,
    )
    text_value = _core_redaction.apply_redaction_patterns(text_value)
    for token, original in protected.items():
        text_value = text_value.replace(token, original)
    return text_value[:max_string_chars]


def _v2_redact_value(value, max_string_chars=200000):
    """Redact secrets recursively without corrupting task dates or tool-call JSON."""
    if isinstance(value, str):
        return _v2_redact_text(value, max_string_chars)
    if isinstance(value, dict):
        return {
            str(key): _v2_redact_value(item, max_string_chars)
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [_v2_redact_value(item, max_string_chars) for item in value]
    if isinstance(value, tuple):
        return [_v2_redact_value(item, max_string_chars) for item in value]
    if value is None or isinstance(value, (bool, int, float)):
        return value
    return _v2_redact_value(str(value), max_string_chars)


def _v2_sanitise_messages(messages):
    """Redact secrets recursively while preserving native tool-call JSON."""
    safe = []
    for message in list(messages or [])[-220:]:
        if not isinstance(message, dict):
            continue
        safe.append(_v2_redact_value(message))
    return safe


def _v2_find_approval_tool_reference(messages, action_hash):
    """Find the exact native tool call corresponding to one approval result."""
    for result_message in reversed(list(messages or [])):
        if not isinstance(result_message, dict) or result_message.get("role") != "tool":
            continue
        try:
            result = json.loads(result_message.get("content", ""))
        except (TypeError, ValueError):
            continue
        if not isinstance(result, dict) or (
            result.get("status") != "approval_required"
            or result.get("approval_id") != action_hash
        ):
            continue
        call_id = str(result_message.get("tool_call_id") or "")
        if not call_id:
            continue
        for assistant_message in reversed(list(messages or [])):
            if not isinstance(assistant_message, dict) or assistant_message.get("role") != "assistant":
                continue
            for call in assistant_message.get("tool_calls", []):
                if not isinstance(call, dict) or str(call.get("id") or "") != call_id:
                    continue
                function = call.get("function")
                if not isinstance(function, dict):
                    continue
                name = str(function.get("name") or "")
                try:
                    arguments = json.loads(function.get("arguments") or "{}")
                except (TypeError, ValueError):
                    continue
                if not name or not isinstance(arguments, dict):
                    continue
                action = {"type": name, **arguments}
                # The tool result already binds this approval hash to this exact
                # tool_call_id. Re-hashing reconstructed arguments is brittle
                # because adapters may normalize optional fields.
                return {
                    "tool_call_id": call_id,
                    "tool_name": name,
                    "action": action,
                }
    return None


def _v2_bounded_context(value, *, string_limit=2000, list_limit=8, depth=0):
    """Bound arbitrary context data while keeping its useful structure."""
    if depth > 5:
        return str(value)[:300]
    if isinstance(value, str):
        return value[:string_limit]
    if isinstance(value, dict):
        return {
            str(key)[:100]: _v2_bounded_context(
                item,
                string_limit=string_limit,
                list_limit=list_limit,
                depth=depth + 1,
            )
            for key, item in list(value.items())[:32]
        }
    if isinstance(value, (list, tuple)):
        return [
            _v2_bounded_context(
                item,
                string_limit=string_limit,
                list_limit=list_limit,
                depth=depth + 1,
            )
            for item in list(value)[-list_limit:]
        ]
    if value is None or isinstance(value, (bool, int, float)):
        return value
    return str(value)[:300]


def _v2_resume_needs_task_refresh(resume_messages, current_task_payload):
    """Detect a stale saved transcript whose owner task brief was clipped or changed."""
    if not isinstance(current_task_payload, dict):
        return False
    current_instruction = str(current_task_payload.get("owner_instruction", ""))
    current_goal = str(current_task_payload.get("current_goal", ""))
    latest_task_payload = None
    for message in list(resume_messages or []):
        if not isinstance(message, dict) or message.get("role") != "user":
            continue
        try:
            payload = json.loads(str(message.get("content") or ""))
        except (TypeError, ValueError):
            continue
        if isinstance(payload, dict) and (
            "owner_instruction" in payload or "current_goal" in payload
        ):
            latest_task_payload = payload
    if latest_task_payload is None:
        return True
    return (
        str(latest_task_payload.get("owner_instruction", "")) != current_instruction
        or str(latest_task_payload.get("current_goal", "")) != current_goal
    )

def _v2_build_task_payload(context, owner_task_messages, task_instruction, goal_text):
    """Create a compact, secret-redacted starting prompt for a long-running task."""
    base_context = dict(context or {})
    base_context["instruction"] = str(task_instruction or "")
    compact = compact_gateway_user_context(base_context, task="complex_work")

    # The legacy compactor predates the native tool-use runtime. Preserve the
    # specific evidence the continuous agent needs without forwarding the
    # entire local memory/workspace inventory on every new task.
    for key in ("current_time", "cycle_number"):
        if key in base_context:
            compact[key] = _v2_bounded_context(base_context[key], string_limit=500)

    approvals = base_context.get("pending_owner_approvals")
    if isinstance(approvals, list):
        compact["pending_owner_approvals"] = [
            _v2_bounded_context(item, string_limit=600, list_limit=6)
            for item in approvals[-8:]
        ]

    conversation = base_context.get("recent_phone_conversation")
    if isinstance(conversation, list):
        compact["recent_phone_conversation"] = [
            {
                "speaker": str(item.get("speaker", ""))[:30],
                "time": str(item.get("time", ""))[:60],
                "text": str(item.get("text", ""))[:1000],
            }
            for item in conversation[-8:]
            if isinstance(item, dict)
        ]

    # A new owner request can explicitly exclude the topic of the previous
    # conversation. In that case, old project state and integration snapshots
    # are actively misleading, so retain only the latest owner instruction.
    latest_owner_text = ""
    if owner_task_messages and isinstance(owner_task_messages[-1], (list, tuple)) and len(owner_task_messages[-1]) > 3:
        latest_owner_text = str(owner_task_messages[-1][3]).casefold()
    excludes_previous_topic = bool(re.search(
        r"\b(?:not|no|never|shouldn't|should not|doesn't|does not|isn't|is not)\b"
        r".{0,100}\b(?:trains?|blender|roblox|rail builder|previous project|old task)\b",
        latest_owner_text,
    ))
    if excludes_previous_topic:
        for key in (
            "previous_file_read", "previous_blender_inspection",
            "previous_roblox_explorer", "previous_roblox_script_read",
            "previous_roblox_action", "projects", "active_project_focus",
            "active_and_previous_goals", "workspace", "recent_history",
            "recent_actions", "previous_evaluations", "recently_failed_actions",
        ):
            compact.pop(key, None)
        # Keep the latest owner statement but not stale assistant replies or
        # earlier instructions from the conversation being replaced.
        if isinstance(conversation, list):
            compact["recent_phone_conversation"] = [
                {
                    "speaker": str(conversation[-1].get("speaker", ""))[:30],
                    "time": str(conversation[-1].get("time", ""))[:60],
                    "text": str(conversation[-1].get("text", ""))[:1000],
                }
            ] if conversation and isinstance(conversation[-1], dict) else []

    # These integration-specific snapshots carry information that is not
    # present in the generic project/goal summary.
    special_limits = {
        "previous_roblox_explorer": 7000,
        "previous_roblox_script_read": 16000,
        "previous_roblox_action": 3500,
        # Idle autonomy needs its real previous-work snapshot; the generic
        # compactor would otherwise drop this key entirely.
        "self_directed_work": 900,
    }
    if not excludes_previous_topic:
        for key, limit in special_limits.items():
            if key in base_context and base_context[key] is not None:
                compact[key] = _v2_bounded_context(
                    base_context[key],
                    string_limit=limit,
                    list_limit=16,
                )

    owner_messages = []
    for row in list(owner_task_messages or [])[-4:]:
        if not isinstance(row, (list, tuple)) or len(row) < 4:
            continue
        owner_messages.append({
            "message_id": str(row[0])[:100],
            "conversation_id": str(row[1])[:100],
            "type": str(row[2])[:40],
            "text": redact_sensitive(str(row[3])),
        })

    payload = {
        "owner_instruction": redact_sensitive(str(task_instruction or "")),
        "owner_messages": owner_messages,
        "current_goal": redact_sensitive(str(goal_text or ""))[:2000],
        "current_context": _v2_redact_value(compact, max_string_chars=20000),
    }

    # Keep one predictable request ceiling. If an unusual source snapshot is
    # still large, discard older history before dropping task-specific evidence.
    if len(json.dumps(payload, ensure_ascii=False, default=str)) > 65000:
        payload["current_context"].pop("recent_history", None)
        payload["current_context"].pop("recent_actions", None)
        payload["current_context"].pop("workspace", None)
    if len(json.dumps(payload, ensure_ascii=False, default=str)) > 65000:
        payload["current_context"]["previous_roblox_script_read"] = _v2_bounded_context(
            base_context.get("previous_roblox_script_read", ""),
            string_limit=8000,
            list_limit=8,
        )
        payload["owner_messages"] = owner_messages[-2:]
    if len(json.dumps(payload, ensure_ascii=False, default=str)) > 65000:
        payload["current_context"].pop("previous_roblox_explorer", None)
        payload["current_context"].pop("previous_roblox_action", None)

    return _v2_redact_value(payload, max_string_chars=40000)
