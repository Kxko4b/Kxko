import sqlite3, json

c = sqlite3.connect(r'C:\Users\halea\Kxko\memory\kxko.db')
tables = c.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
print('Tables:', [t[0] for t in tables])
for t in tables:
    name = t[0]
    if any(k in name.lower() for k in ['image', 'chat', 'supabase', 'blob', 'upload']):
        print(f'\nTable: {name}')
        try:
            schema = c.execute(f'SELECT sql FROM sqlite_master WHERE name="{name}"').fetchone()[0]
            print(f'  Schema: {schema}')
        except Exception as e:
            print(f'  Error: {e}')

# Also check the kxko.py code for image/Supabase handling
print('\n\n===== kxko.py image/Supabase references =====')
with open('kxko.py', 'r', encoding='utf-8') as f:
    content = f.read()
lines = content.splitlines()
for i, l in enumerate(lines, 1):
    lower = l.lower()
    if any(k in lower for k in ['supabase', 'image', 'chat', 'upload', 'blob', 'vision', '_download_and_analyse']):
        print(f'{i}: {l.strip()[:200]}')