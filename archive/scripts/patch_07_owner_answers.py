"""Patch kxko.py so owner phone messages get direct answers and cannot block the queue.

Run once from the Kxko project folder:  py patch_07_owner_answers.py

Changes:
1. Owner messages are answered directly in a separate model call that only returns
   phone_reply. No work action is chosen for them in that cycle.
2. Each message has an attempt counter. After three failed answers, Kxko sends one
   honest failure reply and marks the message processed, so a bad message cannot
   block the queue forever.

The script refuses to run if its anchor text is not found exactly once, so it
cannot half-apply. A backup is written to kxko.py.bak first.
"""

from pathlib import Path
import shutil

ROOT = Path(__file__).resolve().parent
TARGET = ROOT / "kxko.py"
MARKER = "def answer_owner_messages"

NEW_FUNCTIONS = '''MESSAGE_ATTEMPT_LIMIT = 3

ANSWER_SYSTEM = (
    'You are Kxko, an autonomous assistant on a local computer, answering your owner by phone. '
    'Answer the latest owner message directly, briefly and truthfully, in the language the owner used. '
    'Use only the context provided. Never claim that you did work, opened something, or finished a task '
    'unless recent_activity shows it. If the owner asks you to do something, say you have noted it and '
    'have not started it yet. Return JSON with goal (short text), summary (short text) and phone_reply (your answer).'
)


def owner_message_attempts(message_id, increment=False):
    key = "msg_attempts:" + str(message_id)
    with database_connection() as con:
        con.execute(
            "CREATE TABLE IF NOT EXISTS agent_state (key TEXT PRIMARY KEY, value TEXT NOT NULL)"
        )
        row = con.execute("SELECT value FROM agent_state WHERE key=?", (key,)).fetchone()
        count = int(row[0]) if row else 0
        if increment:
            count += 1
            con.execute(
                "INSERT INTO agent_state(key, value) VALUES(?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (key, str(count))
            )
    return count


def answer_owner_messages(messages):
    """Answer pending owner messages directly, without choosing a work action."""
    goals = [
        {"id": row[0], "description": str(row[1])[:240], "status": row[2]}
        for row in get_goals()[:10] if row[2] == "active"
    ]
    projects = [
        {"name": project.get("name"), "status": project.get("status")}
        for project in get_projects()[:8] if isinstance(project, dict)
    ]
    recent = compact_memory(get_memory(8), limit=8, chars=300)

    for message_id, conversation_id, message_type, body in messages:
        try:
            reply = AI.generate_json(
                ANSWER_SYSTEM,
                {
                    "owner_message": body,
                    "active_goals": goals,
                    "projects": projects,
                    "recent_activity": recent,
                },
                required_fields=("goal", "summary"),
            )
            text = reply.get("phone_reply")
            if not isinstance(text, str) or not text.strip():
                raise ValueError("The answer was empty.")
            answer = redact_sensitive(text)[:4000]
        except Exception as error:
            attempts = owner_message_attempts(message_id, increment=True)
            print(
                "OWNER MESSAGE ANSWER FAILED:", attempts, "/", MESSAGE_ATTEMPT_LIMIT,
                redact_sensitive(str(error))[:200]
            )
            if attempts < MESSAGE_ATTEMPT_LIMIT:
                continue
            answer = (
                "I could not form an answer to your last message after several tries. "
                "Please send it again."
            )

        queue_phone_command(
            "message",
            {
                "id": str(uuid.uuid4()),
                "conversation_id": conversation_id,
                "body": answer,
                "message_type": "message",
            },
            event_id="message:answer:" + str(message_id),
        )
        mark_phone_messages_processed([message_id])


'''

OLD_NOTIFY = "def queue_phone_notification(kind, title, body, dedupe_key):"

OLD_CYCLE = (
    '    phone_messages = pending_phone_messages()\n'
    '\n'
    '    files = execute_action({"type": "list_files"}, budget=budget)'
)

NEW_CYCLE = (
    '    phone_messages = pending_phone_messages()\n'
    '\n'
    '    if phone_messages:\n'
    '        answer_owner_messages(phone_messages)\n'
    '        sync_phone_outbox()\n'
    '        return True\n'
    '\n'
    '    files = execute_action({"type": "list_files"}, budget=budget)'
)


def main():
    if not TARGET.exists():
        raise SystemExit("kxko.py not found next to this script.")

    raw = TARGET.read_text(encoding="utf-8")
    crlf = "\r\n" in raw
    source = raw.replace("\r\n", "\n")

    if MARKER in source:
        print("Patch already applied. Nothing changed.")
        return

    for anchor in (OLD_NOTIFY, OLD_CYCLE):
        count = source.count(anchor)
        if count != 1:
            raise SystemExit(
                "Anchor found " + str(count) + " times, expected 1. "
                "kxko.py differs from what this patch expects; nothing was changed."
            )

    patched = source.replace(OLD_NOTIFY, NEW_FUNCTIONS + OLD_NOTIFY)
    patched = patched.replace(OLD_CYCLE, NEW_CYCLE)

    shutil.copyfile(TARGET, TARGET.with_name("kxko.py.bak"))
    output = patched.replace("\n", "\r\n") if crlf else patched
    TARGET.write_text(output, encoding="utf-8")
    print("Patched kxko.py. Backup saved as kxko.py.bak.")
    print("Next: run the tests in tests/ and a short manual check with a test message.")


if __name__ == "__main__":
    main()
