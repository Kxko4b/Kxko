"""Keep persistent tasks moving from one work chunk to the next."""

from __future__ import annotations

from .completion import has_work_evidence

CHUNK_MARKER = "NEXT WORK CHUNK OF A PERSISTENT TASK."
_BLENDER_WRITES = frozenset({
    "create_blender_scene", "add_blender_objects",
    "add_blender_objects_to_file", "blender_edit",
})


def next_chunk_message(blender_file: str = "") -> dict:
    """Instruction appended when a finished chunk is resumed."""
    text = (
        CHUNK_MARKER + " The previous chunk is done and no longer counts as progress. "
        "Inspect the current state, compare it with the owner's request, choose the one "
        "most important missing or weak part, change it, then verify the change."
    )
    if blender_file:
        text += (
            " Blender file: " + str(blender_file) + ". Inspect it, then edit that exact file. "
            "Name the part you are working on. Do not create a second scene and do not "
            "add parts that already exist."
        )
    return {"role": "system", "content": text}


def current_chunk(messages) -> list:
    """Messages after the newest chunk marker, or all of them for a first chunk."""
    messages = list(messages or [])
    for index in range(len(messages) - 1, -1, -1):
        message = messages[index]
        if isinstance(message, dict) and str(message.get("content") or "").startswith(CHUNK_MARKER):
            return messages[index + 1:]
    return messages


def changed_model(messages) -> bool:
    """True when a Blender write succeeded; looking at the file is not progress."""
    writes = []
    for message in messages or []:
        if not isinstance(message, dict) or message.get("role") != "tool":
            continue
        name = str(message.get("name") or "")
        # Wrapped calls carry the real capability name in the result.
        content = str(message.get("content") or "")
        if name in _BLENDER_WRITES or (
            name == "invoke_capability"
            and any(mark in content for mark in ('"blender.edit"', '"blender.blender_edit"',
                                                 '"blender.create_scene"', '"blender.add_objects'))
        ):
            writes.append(message)
    return has_work_evidence(writes)
