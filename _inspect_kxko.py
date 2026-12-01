import sqlite3
from pathlib import Path

p = Path("memory/kxko.db")
print("db exists", p.exists(), "size", p.stat().st_size if p.exists() else 0)
if p.exists():
    c = sqlite3.connect(str(p))
    print("tables", [r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")])
    for t in ["events", "goals", "projects", "project_tasks", "project_plans"]:
        try:
            print(t, c.execute(f"select count(*) from {t}").fetchone()[0])
        except Exception as e:
            print(t, e)
    print("--- goals ---")
    for r in c.execute("select id,status,substr(description,1,120) from goals order by id desc limit 12"):
        print(r)
    print("--- projects ---")
    for r in c.execute("select id,status,name from projects order by id desc limit 12"):
        print(r)
    print("--- tasks ---")
    for r in c.execute("select id,project_id,status,title,substr(coalesce(result,''),1,80) from project_tasks order by id desc limit 20"):
        print(r)
    print("--- event categories ---")
    for r in c.execute("select category, count(*) from events group by category order by count(*) desc"):
        print(r)
    print("--- recent events ---")
    for r in c.execute(
        "select id, substr(time,1,19), category, substr(replace(content, char(10), ' '),1,200) from events order by id desc limit 40"
    ):
        print(r)
    print("--- last 8 decisions ---")
    for r in c.execute("select substr(content,1,400) from events where category='decision' order by id desc limit 8"):
        print(r)
        print("---")
    print("--- last 8 evaluations ---")
    for r in c.execute("select substr(content,1,300) from events where category='evaluation' order by id desc limit 8"):
        print(r)

ws = Path("workspace")
print("workspace exists", ws.exists())
if ws.exists():
    files = list(ws.rglob("*"))
    print("entries", len(files))
    for f in files[:40]:
        if f.is_file():
            print(f.relative_to(ws), f.stat().st_size)
