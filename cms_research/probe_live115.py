"""Probe live 115 share enumeration (no login) with a deliberately fake code."""
import sys
from p115client.tool import share_iterdir

code = sys.argv[1] if len(sys.argv) > 1 else "fakeCode000"
recv = sys.argv[2] if len(sys.argv) > 2 else ""
print("TRY", code, recv)
try:
    count = 0
    for node in share_iterdir(None, code, recv, app="web"):
        print("NODE", node.get("name"), node.get("is_dir"), node.get("size"))
        count += 1
        if count >= 3:
            break
    print("DONE count=", count)
except Exception as exc:
    print("ERR", type(exc).__name__, str(exc)[:500])
