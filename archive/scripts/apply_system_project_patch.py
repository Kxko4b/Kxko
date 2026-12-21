from pathlib import Path
import py_compile

path = Path("kxko.py")
source = path.read_text(encoding="utf-8")
original = source

anchor = '''PHONE COMMUNICATION:
'''

addition = '''PERSISTENT PROJECT ACTIONS:

create_project_plan:
{"type":"create_project_plan","name":"Project name","description":"Overall objective","completion_criteria":"Measurable conditions for completion","tasks":[{"title":"Research","description":"Specific research task"},{"title":"Build","description":"Specific construction task"}]}

update_project_task:
{"type":"update_project_task","task_id":1,"status":"in_progress","result":"Accurate record of actual progress"}

save_blender_project:
{"type":"save_blender_project","project_db_id":1,"blender_project_id":"ID returned by Blender"}

add_blender_objects:
{"type":"add_blender_objects","project_id":"Existing Blender project ID","objects":[{"name":"Component","type":"cube","location":[0,0,0],"dimensions":[1,1,1],"color":[0.8,0.2,0.08,1]}]}

PROJECT CONTINUATION RULES:
- Create one persistent project for substantial owner requests.
- Break complex work into ordered, manageable tasks.
- Retrieve and continue existing active projects across cycles and restarts.
- Mark tasks in_progress when work actually begins.
- Record meaningful results using update_project_task.
- Never mark a task completed merely because an action succeeded.
- Preserve the original Blender project ID and use add_blender_objects to continue modelling.
- Do not create duplicate projects for work already represented by an active project.
- When all tasks are finished, evaluate the overall completion criteria before completing the project.
- Balance continued project work with occasional independent exploration.

'''

if source.count(anchor) != 1:
    raise RuntimeError(
        "Could not uniquely locate PHONE COMMUNICATION in SYSTEM. "
        "No changes made."
    )

source = source.replace(anchor, addition + anchor, 1)

backup = path.with_name("kxko.py.before-system-project-actions")
if not backup.exists():
    backup.write_text(original, encoding="utf-8")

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

print("SYSTEM project actions added.")
print("Python compilation passed.")
print("Backup:", backup)
