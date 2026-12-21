import sqlite3
con = sqlite3.connect("memory/kxko.db")
rows = con.execute("SELECT command, attempts, sent_at IS NOT NULL, created_at FROM phone_outbox ORDER BY created_at DESC LIMIT 10").fetchall()
print("queued rows:", len(rows))
for r in rows:
    print(r)
