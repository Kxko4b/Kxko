import sys
sys.path.insert(0, 'C:\\Users\\halea\\Kxko')
from kxko import PHONE, CONFIG
print("PHONE.endpoint:", PHONE.endpoint)
import urllib.parse
parsed = urllib.parse.urlparse(PHONE.endpoint)
print(f"  hostname={parsed.hostname}, port={parsed.port}")
print("\nCONFIG keys:", list(CONFIG.keys()))
print("CONFIG endpoint:", CONFIG.get("endpoint", "http://localhost:11434"))