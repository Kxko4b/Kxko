with open('kxko.py', 'r', encoding='utf-8') as f:
    lines = f.readlines()
# Show lines 944-990 for chat image analysis
for i in range(943, 992):
    if i < len(lines):
        print(f'{i+1}: {lines[i]}', end='')
print("\n\n=== Check for SUPABASE_URL env ===")
import os
print("SUPABASE_URL:", os.environ.get('SUPABASE_URL', 'NOT SET'))
print("SUPABASE_KEY:", os.environ.get('SUPABASE_KEY', 'NOT SET'))
print("SERVICE_ROLE_KEY:", os.environ.get('SERVICE_ROLE_KEY', 'NOT SET'))