"""Verify new P115ShareSource error handling end to end."""
import sys
sys.path.insert(0, "/app")
from share_organizer.config import ShareConfig
from share_organizer.share_source import P115ShareSource

cases = [
    ("empty", ShareConfig(code="")),
    ("with-password", ShareConfig(code="https://115.com/s/fakeCode000?password=abc123", api_interval=0)),
    ("no-password", ShareConfig(code="fakeCode000", api_interval=0)),
]
for name, cfg in cases:
    print("===", name)
    try:
        files = P115ShareSource(cfg).enumerate()
        print("FILES", len(files))
    except Exception as exc:
        print("ERR", type(exc).__name__, str(exc)[:300])
