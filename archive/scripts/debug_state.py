import sqlite3
import json

c = sqlite3.connect(r'C:\Users\halea\Kxko\memory\kxko.db')

# Check table schema
for r in c.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='runtime_tasks'"):
    print("SCHEMA:", r[0])

# Check recent tasks
print("\nRecent tasks:")
for r in c.execute("SELECT task_id, status, updated_at FROM runtime_tasks ORDER BY updated_at DESC LIMIT 5"):
    print("  ", r)

# Check current state
print("\nCurrent desktop status:")
import json
with open(r'C:\Users\halea\AppData\Local\KxkoSync\desktop_status.json', 'r') as f:
    ds = json.load(f)
    print("  ", ds)

# Check recent events for this task
print("\nRecent events for task db1f180f:")
for r in c.execute("SELECT id, time, category, substr(content,1,100) FROM events WHERE time > '2026-12-20T21:00:00' ORDER BY id DESC LIMIT 20"):
    print("  ", r)
