"""Turn config/secrets.json into .dev.vars for local runs.  Usage: python3 tools/make_dev_vars.py [--mock]"""
import json, pathlib, sys

root = pathlib.Path(__file__).resolve().parent.parent
mock = "--mock" in sys.argv
if mock:  # fake keys, fake broker: nothing touches Zerodha
    data = {"APP_PASSWORD": "demo-password-12345", "SESSION_SECRET": "s" * 40, "RELAY_SECRET": "r" * 40,
            "KITE_API": "http://127.0.0.1:8799", "KITE_LOGIN": "http://127.0.0.1:8799/connect/login"}
    for a in ("PARENT1", "CHILD1", "CHILD2"):
        data[f"KITE_{a}_API_KEY"] = f"key_{a}"
        data[f"KITE_{a}_API_SECRET"] = f"secret_{a}"
else:
    data = json.loads((root / "config/secrets.json").read_text())
(root / ".dev.vars").write_text("".join(f"{k}={json.dumps(v)}\n" for k, v in data.items()))
print("wrote .dev.vars" + (" (MOCK mode)" if mock else ""))
