from pathlib import Path
import shutil
import re

p = Path("kxko.py")
source = p.read_text(encoding="utf-8-sig")

backup = Path("kxko.py.backup_03")
shutil.copy2(p, backup)
print("Backup created:", backup)

# Imports
source = source.replace(
    "import time\n",
    "import time\nimport os\nimport subprocess\nimport ctypes\nimport re\n"
)

# Timeout
source = source.replace(
    "timeout=300",
    "timeout=600"
)

# Application controller
marker = "# ---------------- WORKSPACE TOOLS ----------------"

controller = r'''
# ---------------- WINDOWS APPLICATION TOOLS ----------------

def discover_applications():
    folders = [
        Path(os.environ.get("APPDATA", "")) /
        "Microsoft/Windows/Start Menu/Programs",
        Path(os.environ.get("PROGRAMDATA", "")) /
        "Microsoft/Windows/Start Menu/Programs"
    ]

    applications = {}

    for folder in folders:
        if not folder.exists():
            continue

        for shortcut in folder.rglob("*.lnk"):
            name = shortcut.stem.strip()
            if name:
                applications[name.lower()] = {
                    "name": name,
                    "path": str(shortcut)
                }

    return applications


def active_window():
    try:
        user32 = ctypes.windll.user32
        hwnd = user32.GetForegroundWindow()

        if not hwnd:
            return "No active window detected."

        length = user32.GetWindowTextLengthW(hwnd)
        buffer = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buffer, length + 1)

        return buffer.value or "Untitled window"

    except Exception as error:
        return "Window observation unavailable: " + str(error)


def application_action(action):
    kind = action.get("type")

    if kind == "list_applications":
        apps = discover_applications()

        return [
            app["name"]
            for app in sorted(
                apps.values(),
                key=lambda item: item["name"].lower()
            )
        ][:150]

    if kind == "get_active_window":
        return active_window()

    if kind == "open_application":
        requested = str(action.get("name", "")).strip()
        reason = str(action.get("reason", "")).strip()

        if not requested:
            return "Rejected: application name missing."

        apps = discover_applications()
        app = apps.get(requested.lower())

        if not app:
            return (
                "Application not found in the Start Menu. "
                "Use list_applications first."
            )

        print("\n" + "=" * 45)
        print("KXKO APPLICATION NOTIFICATION")
        print("Opening:", app["name"])
        print("Reason:", reason or "No reason supplied")
        print("=" * 45)

        # Only launches an existing Start Menu shortcut.
        # Does not execute arbitrary commands or scripts.
        os.startfile(app["path"])

        remember(
            "application_opened",
            json.dumps({
                "name": app["name"],
                "reason": reason
            }, ensure_ascii=False)
        )

        return "Launch requested for " + app["name"]

    return "Unsupported application action."


'''

if marker not in source:
    raise RuntimeError("Workspace tools marker not found.")

source = source.replace(marker, controller + marker, 1)

# Connect tools to executor
needle = '    kind = action.get("type")\n\n    if kind in ("browser_search", "browser_open"):'

replacement = '''    kind = action.get("type")

    if kind in (
        "list_applications",
        "open_application",
        "get_active_window"
    ):
        return application_action(action)

    if kind in ("browser_search", "browser_open"):'''

if needle not in source:
    raise RuntimeError("execute_action insertion point not found.")

source = source.replace(needle, replacement, 1)

# Add application instructions to the AI
prompt_marker = "INTERNET RESEARCH:\n"

app_prompt = '''WINDOWS APPLICATION ACCESS:

You can discover and launch installed applications.

list_applications:
{"type":"list_applications"}

open_application:
{"type":"open_application","name":"Application Name","reason":"Why you want to open it"}

get_active_window:
{"type":"get_active_window"}

Rules:
- Discover applications before attempting to open them.
- Only launch applications returned by list_applications.
- Always provide a meaningful reason for opening an application.
- You may open applications to create, explore or work on projects.
- Do not claim to have interacted with an application beyond launching it.
- You currently have observation and launching capabilities, not keyboard
  or mouse control.
- Never attempt to access passwords, private accounts or sensitive data.

'''

if prompt_marker not in source:
    raise RuntimeError("AI prompt insertion point not found.")

source = source.replace(prompt_marker, app_prompt + prompt_marker, 1)

# Context display and cycle timings
start = source.index("def autonomous_cycle():")
end = source.index("# ---------------- MAIN ----------------", start)

new_cycle = r'''
def autonomous_cycle():
    cycle_start = time.perf_counter()
    decision_time = 0.0
    execution_time = 0.0
    evaluation_time = 0.0

    print("\n" + "=" * 45)
    print("KXKO AUTONOMOUS CYCLE")
    print("Time:", now())
    print("=" * 45)

    files = execute_action({"type": "list_files"})
    goals = get_goals()
    projects = get_projects()
    memory = get_memory(30)

    with sqlite3.connect(DB) as con:
        previous_decisions = con.execute(
            "SELECT content FROM events WHERE category='decision' ORDER BY id DESC LIMIT 3"
        ).fetchall()

        previous_evaluations = con.execute(
            "SELECT content FROM events WHERE category='evaluation' ORDER BY id DESC LIMIT 3"
        ).fetchall()

    recent_actions = []

    for row in previous_decisions:
        try:
            previous = json.loads(row[0])
            previous_action = previous.get("action", {})
            recent_actions.append(json.dumps(
                previous_action,
                sort_keys=True,
                ensure_ascii=False
            ))
        except (ValueError, TypeError):
            continue

    context = {
        "recent_history": memory,
        "previous_evaluations": [row[0] for row in previous_evaluations],
        "recent_actions": recent_actions,
        "active_and_previous_goals": goals,
        "projects": projects,
        "workspace_files": files,
        "instruction": (
            "Review your history and evaluations. Choose a useful action. "
            "Do not repeat recent actions. An empty workspace is not a problem. "
            "You may discover entirely new interests and directions."
        )
    }

    print("\n" + "=" * 45)
    print("WHAT KXKO KNOWS")
    print("=" * 45)
    print("Workspace files:", files[:15])
    print("Goals:", goals[:5])
    print("Projects:", projects[:5])
    print("Recent activity:")

    for item in memory[:5]:
        print("-", str(item[1]) + ":", str(item[2])[:180])

    print("\nPrevious evaluations:")

    for item in previous_evaluations[:2]:
        print("-", str(item[0])[:250])

    print("\nCurrent instruction:", context["instruction"])
    print("\nKxko is deciding...")

    decision = None
    action = None

    allowed_actions = {
        "write_file", "read_file", "list_files", "diary",
        "create_goal", "update_goal", "complete_goal",
        "register_project", "update_project",
        "browser_search", "browser_open",
        "list_applications", "open_application",
        "get_active_window"
    }

    for attempt in range(5):
        decision_start = time.perf_counter()
        decision = AI.generate_json(SYSTEM, context)
        decision_time += time.perf_counter() - decision_start

        action = decision.get("action", {})

        if not isinstance(action, dict):
            action = {}

        kind = action.get("type", "")

        if kind not in allowed_actions:
            print("\nINVALID ACTION:", action)
            context["instruction"] = (
                "Your previous action was invalid or unsupported. "
                "Choose exactly one action from the AVAILABLE ACTIONS. "
                "Return a valid JSON object with a valid action."
            )
            continue

        signature = json.dumps(
            action,
            sort_keys=True,
            ensure_ascii=False
        )

        if signature not in recent_actions:
            break

        print("\nREPETITION DETECTED:", kind)

        context["rejected_decision"] = decision
        context["instruction"] = (
            "Your previous action was rejected because it repeated a recent "
            "action. Choose a genuinely different action or a new direction."
        )

    else:
        remember("blocked_action", "No valid, non-repeating action after five attempts.")
        print("\nACTION BLOCKED. No valid decision was produced.")
        print("Total elapsed:", round(time.perf_counter() - cycle_start, 2), "seconds")
        return

    goal = decision.get("goal", "Unspecified goal")
    summary = decision.get("summary", "")

    print("\nGOAL:", goal)
    print("PLAN:", summary)
    print("ACTION:", action.get("type"))

    remember("decision", json.dumps(decision, ensure_ascii=False))

    execution_start = time.perf_counter()

    try:
        result = execute_action(action)
    except Exception as error:
        result = "Action failed: " + str(error)

    execution_time = time.perf_counter() - execution_start

    print("\nRESULT:", result)
    remember("result", result)

    evaluation_system = """
You are Kxko evaluating your latest action.

Be honest and concise.
Do not claim success if the result does not support it.
Do not recommend repeating actions that failed to make progress.

Return JSON:
{
 "assessment": "What happened",
 "usefulness": "low, medium or high",
 "next_direction": "A concrete recommendation"
}
"""

    evaluation = {
        "assessment": "Evaluation unavailable.",
        "usefulness": "low",
        "next_direction": "Review the result before continuing."
    }

    try:
        evaluation_start = time.perf_counter()
        evaluation = AI.generate_json(
            evaluation_system,
            {
                "goal": goal,
                "planned_action": action,
                "actual_result": str(result)[:8000],
                "reflection": decision.get("reflection", ""),
                "previous_evaluations": [
                    row[0] for row in previous_evaluations
                ]
            }
        )
        evaluation_time = time.perf_counter() - evaluation_start

    except Exception as error:
        print("\nEVALUATION ERROR:", error)

    print("\nSELF-EVALUATION:")
    print(evaluation)

    remember("evaluation", json.dumps(evaluation, ensure_ascii=False))

    total = time.perf_counter() - cycle_start

    print("\n" + "=" * 45)
    print("CYCLE COMPLETE")
    print("=" * 45)
    print("Decision:  ", round(decision_time, 2), "seconds")
    print("Execution: ", round(execution_time, 2), "seconds")
    print("Evaluation:", round(evaluation_time, 2), "seconds")
    print("TOTAL:     ", round(total, 2), "seconds")
    print("=" * 45)


'''

source = source[:start] + new_cycle + source[end:]

source = source.replace(
    'print("KXKO 0.2")',
    'print("KXKO 0.3")'
)

p.write_text(source, encoding="utf-8")

print("\nKxko 0.3 changes written.")


