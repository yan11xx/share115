import inspect
from p115client import P115Client

print("INIT", inspect.signature(P115Client.__init__))
print("SHARE METHODS:", [m for m in dir(P115Client) if "share" in m.lower()])
for name in [m for m in dir(P115Client) if "share" in m.lower()]:
    try:
        print(name, inspect.signature(getattr(P115Client, name)))
    except Exception as exc:
        print(name, "sig-error", exc)
