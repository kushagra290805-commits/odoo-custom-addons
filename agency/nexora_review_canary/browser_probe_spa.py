"""Private worker for Chrome; accepts bytes only, never a workspace/preview URL."""
import json, os, sys, types
from pathlib import Path
from hashlib import sha256
from playwright.sync_api import sync_playwright

root=Path(__file__).parent
pkg=types.ModuleType('review_capture')
pkg.__path__=[str(root)]
sys.modules['review_capture']=pkg
from review_capture.generated_spa_capture import accept_spa,capture_spa
packet=json.load(sys.stdin)
files=accept_spa(packet['members'])
proof=sha256(json.dumps(packet,sort_keys=True,separators=(',',':')).encode()).hexdigest()
with sync_playwright() as p, p.chromium.launch(
    executable_path=sys.argv[1],headless=True,args=['--disable-background-networking']) as browser:
    images=capture_spa(browser,files,proof,lambda:proof,routes=packet['routes'])
assert len(images)==2*len(packet['routes'])
print(json.dumps({'digest':proof,'captures':len(images)},separators=(',',':')))
