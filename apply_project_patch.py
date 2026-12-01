from pathlib import Path
import shutil
import sys
import py_compile

path = Path("kxko.py")
original = path.read_text(encoding="utf-8")
source = original

def replace_once(old, new, label):
    global source
    count = source.count(old)
    if count != 1:
        raise RuntimeError(
            f"{label}: expected exactly one matching source block, found {count}. "
            "No changes have been written."
        )
    source = source.replace(old, new, 1)
    print("Prepared:", label)

# ---------------------------------------------------------
# 1. Persistent project task tables
# ---------------------------------------------------------

anchor = '''        con.execute("""
            CREATE TABLE IF NOT EXISTS schema_migrations (
'''

insert = '''        con.execute("""
            CREATE TABLE IF NOT EXISTS project_tasks (
                id INTEGER PRIMARY KEY,
                project_id INTEGER NOT NULL,
                title TEXT NOT NULL,
                description TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT 'pending',
                result TEXT NOT NULL DEFAULT '',
                sequence INTEGER NOT NULL DEFAULT 0,
                created TEXT NOT NULL,
                updated TEXT NOT NULL,
                completed TEXT,
                FOREIGN KEY(project_id) REFERENCES projects(id) ON DELETE CASCADE
            )
        """)

        con.execute("""
            CREATE TABLE IF NOT EXISTS project_plans (
                project_id INTEGER PRIMARY KEY,
                completion_criteria TEXT NOT NULL DEFAULT '',
                blender_project_id TEXT,
                updated TEXT NOT NULL,
                FOREIGN KEY(project_id) REFERENCES projects(id) ON DELETE CASCADE
            )
        """)

        con.execute("""
            CREATE TABLE IF NOT EXISTS schema_migrations (
'''

replace_once(anchor, insert, "Persistent project tables")

# ---------------------------------------------------------
# 2. Project retrieval includes task progress
# ---------------------------------------------------------

old = '''def get_projects():
    with database_connection() as con:
        return con.execute(
            "SELECT id, name, description, status FROM projects ORDER BY id DESC"
        ).fetchall()
'''

new = '''def get_projects():
    """Return persistent projects together with their plans and task progress."""
    with database_connection() as con:
        projects = con.execute(
            "SELECT id, name, description, status FROM projects ORDER BY id DESC"
        ).fetchall()

        output = []
        for project_id, name, description, status in projects:
            plan = con.execute(
                "SELECT completion_criteria, blender_project_id "
                "FROM project_plans WHERE project_id=?",
                (project_id,)
            ).fetchone()

            tasks = con.execute(
                "SELECT id, title, description, status, result, sequence "
                "FROM project_tasks WHERE project_id=? ORDER BY sequence, id",
                (project_id,)
            ).fetchall()

            output.append({
                "id": project_id,
                "name": name,
                "description": description,
                "status": status,
                "completion_criteria": plan[0] if plan else "",
                "blender_project_id": plan[1] if plan else None,
                "tasks": [
                    {
                        "id": row[0],
                        "title": row[1],
                        "description": row[2],
                        "status": row[3],
                        "result": row[4],
                        "sequence": row[5],
                    }
                    for row in tasks
                ],
            })
        return output
'''

replace_once(old, new, "Project retrieval")

# ---------------------------------------------------------
# 3. Add project actions to the action schema
# ---------------------------------------------------------

old = '''    "register_project": {"name", "description"},
    "update_project": {"id", "status"},
'''

new = '''    "register_project": {"name", "description"},
    "create_project_plan": {
        "name", "description", "completion_criteria", "tasks"
    },
    "update_project_task": {"task_id", "status", "result"},
    "save_blender_project": {
        "project_db_id", "blender_project_id"
    },
    "update_project": {"id", "status"},
'''

replace_once(old, new, "Project action definitions")

# ---------------------------------------------------------
# 4. Extend validation safely
# ---------------------------------------------------------

replace_once(
'''        "project_id": 32,
    }
''',
'''        "project_id": 32,
        "completion_criteria": 2000,
        "result": 4000,
        "blender_project_id": 32,
    }
''',
"Project validation limits"
)

replace_once(
'''        if field in {"scene", "objects"}:
            continue
''',
'''        if field in {"scene", "objects", "tasks", "task_id", "project_db_id"}:
            continue
''',
"Structured project action fields"
)

anchor = '''    if "id" in action and (
        isinstance(action["id"], bool)
        or not isinstance(action["id"], int)
        or action["id"] <= 0
    ):
        raise ValueError("Field 'id' must be a positive integer.")
'''

addition = anchor + '''
    for integer_field in ("task_id", "project_db_id"):
        if integer_field in action and (
            isinstance(action[integer_field], bool)
            or not isinstance(action[integer_field], int)
            or action[integer_field] <= 0
        ):
            raise ValueError(
                "Field '" + integer_field + "' must be a positive integer."
            )

    if kind == "create_project_plan":
        tasks = action["tasks"]
        if not isinstance(tasks, list) or not 1 <= len(tasks) <= 40:
            raise ValueError("A project plan must contain between 1 and 40 tasks.")

        for task in tasks:
            if not isinstance(task, dict) or set(task) != {"title", "description"}:
                raise ValueError(
                    "Each project task must contain title and description only."
                )
            if not isinstance(task["title"], str) or not task["title"].strip():
                raise ValueError("Project task titles cannot be empty.")
            if len(task["title"]) > 160:
                raise ValueError("Project task title is too long.")
            if not isinstance(task["description"], str):
                raise ValueError("Project task descriptions must be strings.")
            if len(task["description"]) > 1000:
                raise ValueError("Project task description is too long.")

    if kind == "update_project_task":
        if action["status"] not in (
            "pending", "in_progress", "completed", "blocked"
        ):
            raise ValueError("Invalid project task status.")

    if kind == "save_blender_project":
        if not blender_tools.PROJECT_ID_PATTERN.fullmatch(
            action["blender_project_id"]
        ):
            raise ValueError("Invalid Blender project ID.")
'''

replace_once(anchor, addition, "Project action validation")

# ---------------------------------------------------------
# 5. Add project action execution
# ---------------------------------------------------------

anchor = '''    if kind == "register_project":
        with database_connection() as con:
'''

insert = '''    if kind == "create_project_plan":
        timestamp = now()
        with database_connection() as con:
            cursor = con.execute(
                "INSERT INTO projects(created, name, description, status) "
                "VALUES (?, ?, ?, ?)",
                (timestamp, action["name"], action["description"], "active")
            )
            project_id = cursor.lastrowid

            con.execute(
                "INSERT INTO project_plans(project_id, completion_criteria, updated) "
                "VALUES (?, ?, ?)",
                (project_id, action["completion_criteria"], timestamp)
            )

            for sequence, task in enumerate(action["tasks"], start=1):
                con.execute(
                    "INSERT INTO project_tasks("
                    "project_id, title, description, status, sequence, created, updated"
                    ") VALUES (?, ?, ?, 'pending', ?, ?, ?)",
                    (
                        project_id,
                        task["title"].strip(),
                        task["description"].strip(),
                        sequence,
                        timestamp,
                        timestamp,
                    )
                )

        return json.dumps({
            "status": "created",
            "project_id": project_id,
            "task_count": len(action["tasks"]),
            "message": "Project and persistent task plan created."
        }, ensure_ascii=False)

    if kind == "update_project_task":
        timestamp = now()
        status = action["status"]
        completed = timestamp if status == "completed" else None

        with database_connection() as con:
            cursor = con.execute(
                "UPDATE project_tasks SET status=?, result=?, updated=?, "
                "completed=CASE WHEN ?='completed' THEN ? "
                "WHEN ?='completed' THEN NULL ELSE completed END "
                "WHERE id=?",
                (
                    status,
                    action["result"],
                    timestamp,
                    status,
                    completed,
                    status,
                    action["task_id"],
                )
            )

        if not cursor.rowcount:
            return "Project task not found."

        return "Project task updated: " + status

    if kind == "save_blender_project":
        with database_connection() as con:
            cursor = con.execute(
                "UPDATE project_plans SET blender_project_id=?, updated=? "
                "WHERE project_id=?",
                (
                    action["blender_project_id"],
                    now(),
                    action["project_db_id"],
                )
            )

        return (
            "Blender project ID saved."
            if cursor.rowcount else "Project plan not found."
        )

    if kind == "register_project":
        with database_connection() as con:
'''

replace_once(anchor, insert, "Project action execution")

# ---------------------------------------------------------
# 6. Give the model project workflow information
# ---------------------------------------------------------

anchor = '''    "projects": projects,
'''

addition = '''    "projects": projects,
    "project_action_schema": {
        "create_project_plan": {
            "type": "create_project_plan",
            "name": "Project name",
            "description": "Overall project objective",
            "completion_criteria": "What must be true before completion",
            "tasks": [
                {"title": "Task name", "description": "Specific work"}
            ]
        },
        "update_project_task": {
            "type": "update_project_task",
            "task_id": 1,
            "status": "in_progress",
            "result": "Concise record of actual progress"
        },
        "save_blender_project": {
            "type": "save_blender_project",
            "project_db_id": 1,
            "blender_project_id": "ID returned by Blender"
        }
    },
    "project_workflow": (
        "PERSISTENT PROJECT RULES: When an owner requests substantial work, "
        "create one project plan with create_project_plan. Break it into "
        "small, meaningful tasks. On later cycles, inspect the existing "
        "project and continue its next unfinished task. Update task status "
        "and record actual results. Do not mark work completed merely because "
        "one action succeeded. Use completion_criteria to judge the whole "
        "project. For Blender, create the scene once, preserve its returned "
        "Blender project ID, save that ID using save_blender_project, and "
        "continue with add_blender_objects using the same ID. Do not create "
        "a replacement scene when an existing project can be continued. "
        "Unfinished projects persist across restarts. Balance project work "
        "with occasional exploration, but do not abandon active owner requests."
    ),
'''

replace_once(anchor, addition, "Project workflow context")

# ---------------------------------------------------------
# 7. Make V2 Thoughts more reliable and useful
# ---------------------------------------------------------

anchor = '''    phone_notice = decision.get("phone_notification")
'''

insert = '''    # Publish a concise decision summary, not private chain-of-thought.
    if phone_enabled() and isinstance(summary, str) and summary.strip():
        thought_text = (
            "Goal: " + str(goal)[:500] +
            "\\\\nPlan: " + summary.strip()[:2500]
        )
        thought_hash = hashlib.sha256(
            thought_text.lower().encode("utf-8")
        ).hexdigest()

        queue_phone_command(
            "thought",
            {
                "source_event_id": "decision:" + thought_hash,
                "category": "reflection",
                "body": redact_sensitive(thought_text)[:3000],
                "source_kind": "generated",
            },
            event_id="thought:decision:" + thought_hash,
        )

    phone_notice = decision.get("phone_notification")
'''

replace_once(anchor, insert, "Decision summaries for V2 Thoughts")

# ---------------------------------------------------------
# 8. Improve phone outbox delivery and diagnostics
# ---------------------------------------------------------

start = source.find("def flush_phone_outbox(limit=5):")
end = source.find("\ndef receive_phone_messages()", start)

if start < 0 or end < 0:
    raise RuntimeError("Could not locate phone outbox function.")

new_function = '''def flush_phone_outbox(limit=5):
    """Deliver a small batch of queued phone events with visible diagnostics."""
    if not phone_enabled():
        return 0

    with database_connection() as con:
        rows = con.execute(
            "SELECT id, command, payload FROM phone_outbox WHERE sent_at IS NULL "
            "ORDER BY CASE command "
            "WHEN 'permission_request' THEN 0 "
            "WHEN 'message' THEN 1 "
            "WHEN 'notification' THEN 2 "
            "WHEN 'thought' THEN 3 ELSE 4 END, created_at LIMIT ?",
            (min(max(int(limit), 1), 10),)
        ).fetchall()

    sent = 0

    for event_id, command, payload in rows:
        try:
            decoded = json.loads(payload)
            if not isinstance(decoded, dict):
                raise ValueError("Outbox payload is not an object.")
            PHONE.request(command, **decoded)

        except (PhoneBridgeError, ValueError, TypeError) as error:
            with database_connection() as con:
                con.execute(
                    "UPDATE phone_outbox SET attempts=attempts+1 WHERE id=?",
                    (event_id,)
                )

            print(
                "PHONE OUTBOX DELIVERY FAILED:",
                command,
                "-",
                redact_sensitive(str(error))[:250]
            )
            # Stop this batch on a transport failure. Keep the event queued.
            break

        with database_connection() as con:
            con.execute(
                "UPDATE phone_outbox SET sent_at=?, attempts=attempts+1, "
                "payload='{}' WHERE id=? AND sent_at IS NULL",
                (now(), event_id)
            )

        sent += 1

    if sent:
        print("PHONE OUTBOX: delivered", sent, "queued event(s).")

    return sent
'''

source = source[:start] + new_function + source[end:]
print("Prepared: Phone outbox batch delivery")

replace_once(
'''def sync_phone_outbox():
    if not phone_enabled():
        return
    flush_phone_outbox(limit=1)
''',
'''def sync_phone_outbox():
    if not phone_enabled():
        return
    flush_phone_outbox(limit=5)
''',
"Normal phone sync batch size"
)

# ---------------------------------------------------------
# 9. Ensure all expected edits are present before writing
# ---------------------------------------------------------

required = [
    "CREATE TABLE IF NOT EXISTS project_tasks",
    "CREATE TABLE IF NOT EXISTS project_plans",
    "def get_projects():",
    '"create_project_plan"',
    '"update_project_task"',
    '"save_blender_project"',
    '"project_workflow"',
    "PHONE OUTBOX DELIVERY FAILED",
]

for item in required:
    if item not in source:
        raise RuntimeError("Final verification failed: " + item)

# Write atomically. Original remains available in backup.
temporary = path.with_suffix(".py.patchtmp")
temporary.write_text(source, encoding="utf-8")

try:
    py_compile.compile(str(temporary), doraise=True)
    temporary.replace(path)
    py_compile.compile(str(path), doraise=True)
except Exception:
    if temporary.exists():
        temporary.unlink()
    path.write_text(original, encoding="utf-8")
    raise

print("\\nPATCH APPLIED AND PYTHON COMPILE PASSED.")


