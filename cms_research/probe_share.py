"""Probe p115client share enumeration without login."""
import traceback
from p115client.tool import share_iterdir
from p115client.util import share_extract_payload

# Various share link formats; replace with a real one to test.
links = [
    "https://115.com/s/swxxxxx",
]

for link in links:
    print("LINK", link)
    try:
        payload = share_extract_payload(link)
        print("PAYLOAD", payload)
        it = share_iterdir(None, payload["share_code"], payload.get("receive_code", ""))
        count = 0
        for node in it:
            print("NODE", node.get("name"), node.get("is_dir"), node.get("size"))
            count += 1
            if count >= 5:
                break
        print("TOTAL shown", count)
    except Exception as exc:
        print("ERROR", type(exc).__name__, str(exc)[:500])
        traceback.print_exc()
