from pathlib import Path
import py_compile

path = Path("kxko.py")
original = path.read_text(encoding="utf-8")
source = original

anchor = '''    }

    print("\\n" + "=" * 45)
    print("WHAT KXKO KNOWS")
'''

addition = '''    }

    # Select the next unfinished task from persistent owner projects.
    active_project_focus = []

    for project in projects:
        if not isinstance(project, dict) or project.get("status") != "active":
            continue

        tasks = project.get("tasks", [])
        if not isinstance(tasks, list):
            continue

        unfinished = [
            task for task in tasks
            if isinstance(task, dict)
            and task.get("status") in ("in_progress", "pending")
        ]

        current_task = next(
            (task for task in unfinished if task.get("status") == "in_progress"),
            None
        )

        if current_task is None:
            current_task = next(
                (task for task in unfinished if task.get("status") == "pending"),
                None
            )

        active_project_focus.append({
            "project_id": project["id"],
            "project_name": project["name"],
            "project_description": project["description"],
            "completion_criteria": project.get("completion_criteria", ""),
            "blender_project_id": project.get("blender_project_id"),
            "task": current_task,
            "all_tasks_finished": current_task is None,
        })

    context["active_project_focus"] = active_project_focus

    if phone_messages:
        # Owner messages always take precedence.
        context["instruction"] = (
            "IMPORTANT: Prioritise the newest owner message. If it creates "
            "or changes a substantial project, preserve it as a persistent "
            "project. Existing projects must not be silently abandoned."
        )

    elif active_project_focus:
        context["instruction"] = (
            "PERSISTENT PROJECT CONTINUATION HAS PRIORITY. Review "
            "active_project_focus. Continue the listed unfinished task "
            "using the existing project's files and Blender project ID. "
            "Prefer the task already marked in_progress; otherwise begin "
            "the next pending task. Perform actual work, not merely planning. "
            "After making progress, update_project_task with the correct "
            "task_id and an accurate result. Only mark a task completed "
            "when its work is genuinely finished. If all tasks are finished, "
            "check the project's completion criteria before completing the "
            "project. Do not create duplicate projects. Occasional exploration "
            "is allowed only when it does not displace meaningful progress "
            "on active owner projects."
        )

    print("\\n" + "=" * 45)
    print("WHAT KXKO KNOWS")
'''

if source.count(anchor) != 1:
    raise RuntimeError(
        "Could not uniquely locate the autonomous-cycle context boundary. "
        "No changes written."
    )

source = source.replace(anchor, addition, 1)

temporary = path.with_suffix(".py.tmp")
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

print("Project continuation patch applied.")
print("Python compilation passed.")
