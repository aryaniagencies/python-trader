#!/usr/bin/env python3
"""Run the app on your own Linux server, without Cloudflare. Python 3.11+, standard library only.

The server's public IP must be the static IP registered with Zerodha. Orders go out directly (no relay).
Needs config/secrets.json with PUBLIC_URL added, and an HTTPS proxy (e.g. Caddy) in front.
For testing on your own machine:  python3 tools/server.py --local   (REAL orders, no domain needed)
"""
import asyncio, json, os, pathlib, sys, threading, time, types, urllib.error, urllib.request
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "src")]


class Response:
    def __init__(self, body="", status=200, headers=None):
        self.body, self.status, self.headers = body, status, headers or {}

    async def text(self):  # the real Workers Response has this too
        return self.body


class _Fetched:
    def __init__(self, status, body):
        self.status, self._body = status, body

    async def text(self):
        return self._body


async def fetch(url, method="GET", headers=None, body=None):
    def go():
        request = urllib.request.Request(url, body.encode() if body else None, headers or {}, method=method)
        try:
            with urllib.request.urlopen(request, timeout=30) as res:
                return _Fetched(res.status, res.read().decode())
        except urllib.error.HTTPError as e:
            return _Fetched(e.code, e.read().decode())
    return await asyncio.to_thread(go)


class Base:
    def __init__(self, ctx=None, env=None):
        self.ctx, self.env = ctx, env


# Stand-ins for the few Cloudflare objects the app uses.
sys.modules["workers"] = types.SimpleNamespace(
    Response=Response, fetch=fetch, WorkerEntrypoint=Base, DurableObject=Base)

import entry  # noqa: E402


class Storage(dict):
    """Key/value store, saved to disk so tokens and the double-submit guard survive restarts."""

    def __init__(self, path=None, log_path=None):
        self.path, self.log_path = path, log_path
        super().__init__(json.loads(path.read_text()) if path and path.exists() else {})

    async def get(self, key):
        return dict.get(self, key)

    async def put(self, key, value):
        if key.startswith("log:"):  # the trade log is a plain file: one JSON line per event
            if self.log_path:
                fd = os.open(self.log_path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
                with os.fdopen(fd, "a") as f:
                    f.write(value + "\n")
            return
        self[key] = value
        if self.path:
            temp = self.path.with_suffix(".tmp")
            with open(os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as f:
                json.dump(self, f)
            os.replace(temp, self.path)


def serve(settings, public_url, port, store_path=None, log_path=None):
    store = entry.Store(types.SimpleNamespace(storage=Storage(store_path, log_path)))
    env = types.SimpleNamespace(**settings)
    env.STORE = types.SimpleNamespace(idFromName=lambda name: name, get=lambda _id: store)
    loop = asyncio.new_event_loop()
    threading.Thread(target=loop.run_forever, daemon=True).start()

    def watch_fills():  # notices fills (and records them in the log) even when nobody has the page open
        ist = timezone(timedelta(hours=5, minutes=30))
        while True:
            time.sleep(45)
            now = datetime.now(ist)
            if now.weekday() < 5 and 8 <= now.hour <= 23:
                try:
                    asyncio.run_coroutine_threadsafe(entry.Default(env=env).sync_all(), loop).result(timeout=90)
                except Exception as e:
                    print("background sync failed:", type(e).__name__, e)

    threading.Thread(target=watch_fills, daemon=True).start()
    static = {"/": ("index.html", "text/html"), "/app.js": ("app.js", "text/javascript"),
              "/style.css": ("style.css", "text/css")}
    security = {"Content-Security-Policy": "default-src 'self'; frame-ancestors 'none'; base-uri 'none'",
                "X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer"}

    class App(BaseHTTPRequestHandler):
        timeout = 30

        def log_message(self, fmt, *args):  # keep request tokens out of the logs
            print(self.command, self.path.split("?")[0], args[1] if len(args) > 1 else "")

        def handle_any(self):
            path = self.path.split("?")[0]
            if path.startswith(("/api/", "/auth/")):
                length = int(self.headers.get("Content-Length") or 0)
                if not 0 <= length <= 65536:
                    return self.send_error(413)
                body = self.rfile.read(length).decode()
                # Client IP as seen by our own proxy (it is the last entry), never a client-sent value.
                ip = (self.headers.get("X-Forwarded-For") or self.client_address[0]).split(",")[-1].strip()
                del self.headers["CF-Connecting-IP"]
                self.headers["CF-Connecting-IP"] = ip

                class Request:
                    url = public_url + self.path
                    method, headers = self.command, self.headers

                    async def text(_):
                        return body

                res = asyncio.run_coroutine_threadsafe(entry.Default(env=env).fetch(Request()), loop).result()
                status, headers, data = res.status, res.headers, res.body.encode()
            elif path in static:
                name, kind = static[path]
                status, headers = 200, {"Content-Type": kind + "; charset=utf-8", **security}
                data = (ROOT / "public" / name).read_bytes()
            else:
                return self.send_error(404)
            self.send_response(status)
            for key, value in headers.items():
                self.send_header(key, value)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        do_GET = do_POST = handle_any

    ThreadingHTTPServer(("127.0.0.1", port), App).serve_forever()


if __name__ == "__main__":
    config = json.loads((ROOT / "config/secrets.json").read_text())
    local = "--local" in sys.argv  # real Zerodha, opened only from this machine over plain http
    public = "http://127.0.0.1:8788" if local else str(config.get("PUBLIC_URL", "")).rstrip("/")
    if not local and not public.startswith("https://"):
        raise SystemExit('Add "PUBLIC_URL": "https://your.domain" to config/secrets.json')
    if any(str(v).startswith("change-me") for v in config.values()):
        raise SystemExit("Replace the change-me values in config/secrets.json")
    settings = {"KITE_API": "https://api.kite.trade", "KITE_LOGIN": "https://kite.zerodha.com/connect/login",
                **config, "RELAY_URL": "", "DIRECT_ORDERS": "yes"}
    (ROOT / "data").mkdir(mode=0o700, exist_ok=True)
    print(f"LIVE: {public}  (listening on 127.0.0.1:8788)  trade log: {ROOT / 'data/trades.jsonl'}")
    serve(settings, public, 8788, ROOT / "data/store.json", ROOT / "data/trades.jsonl")
