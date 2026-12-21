from pathlib import Path
import shutil

p = Path("kxko.py")
src = p.read_text(encoding="utf-8-sig")
shutil.copy2(p, "kxko.py.backup_fix")

src = src.replace('"\\\\nINVALID MODEL RESPONSE', '"\\nINVALID MODEL RESPONSE')
src = src.replace('"\\\\nMODEL CONNECTION ERROR', '"\\nMODEL CONNECTION ERROR')

p.write_text(src, encoding="utf-8")
print("Done. Backup: kxko.py.backup_fix")
