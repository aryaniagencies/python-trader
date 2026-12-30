"""Broadcast API requests to the sub servers and stitch the answers into the reply.

Edit SERVERS below. Leave it empty and nothing is broadcast.
Every signed-in GET/POST under /api/ or /auth/ is forwarded (method, path, query string and body),
except the paths in SKIP. Static files are never forwarded. Cookies and headers are never forwarded.
"""
import asyncio
import json

from workers import fetch

SERVERS = [
    "http://139.84.148.3",
    # "https://child2.itbeesglobal.com",
]
# Web-page login and Zerodha authorization stay on this server. Empty this set to forward them too.
SKIP = {"/api/login", "/api/logout", "/auth/start", "/auth/callback"}
TIMEOUT = 15  # seconds a sub server gets before it counts as failed


def wants(method, path):
    return method in ("GET", "POST") and path.startswith(("/api/", "/auth/")) and path not in SKIP


def _url(server):
    server = server.strip().rstrip("/")
    return server if "://" in server else "http://" + server


async def _one(server, method, target, raw):
    url = _url(server)
    options = {"method": method}
    if method == "POST":
        options.update(headers={"Content-Type": "application/json"}, body=raw)
    try:
        res = await asyncio.wait_for(fetch(url + target, **options), TIMEOUT)
        status, text = res.status, await res.text()
    except asyncio.TimeoutError:
        return {"url": url, "server": None, "ok": False, "error": "timeout", "status": None,
                "message": f"No answer in {TIMEOUT}s. Check its order book before retrying."}
    except Exception as e:
        return {"url": url, "server": None, "ok": False, "error": "unreachable", "status": None, "message": str(e)}
    try:
        body = json.loads(text)
    except ValueError:
        body = None
    info = body if isinstance(body, dict) else {}
    ok = 200 <= status < 300 and info.get("ok") is not False
    return {"url": url, "server": info.get("server"), "ok": ok, "status": status,
            "error": None if ok else info.get("error", "http_error"),
            "message": info.get("message", ""), "body": body if body is not None else text[:300]}


async def send_all(method, target, raw):
    """Call every sub server at once. Never raises."""
    return list(await asyncio.gather(*(_one(s, method, target, raw) for s in SERVERS)))


def summary(servers):
    return {"total": len(servers), "ok": sum(1 for s in servers if s["ok"]),
            "no_access_token": [s["server"] or s["url"] for s in servers if s["error"] == "no_access_token"],
            "failed": [s["server"] or s["url"] for s in servers if not s["ok"]]}


def stitch(data, servers):
    """Lists in this server's reply (orders, positions, results ...) also get the sub servers' rows."""
    merged = {}
    for key, rows in data.items():
        if isinstance(rows, list):
            merged[key] = rows + [row for s in servers if s["ok"] and isinstance(s["body"], dict)
                                  for row in (s["body"].get(key) or []) if isinstance(s["body"].get(key), list)]
    return {**data, **merged}


async def run(method, path, query, raw, handler, failure, reply):
    """Start the broadcast, run this server's own handler at the same time, return both in one reply.
    A failing sub server never affects the local result, and a failing local result never stops the broadcast."""
    target = path + ("?" + query if query else "")
    subs = asyncio.ensure_future(send_all(method, target, raw))
    try:
        local = await handler()
    except Exception as e:
        local = failure(e)
    servers = await subs
    try:
        data = json.loads(await local.text())
    except ValueError:  # a redirect or other non-JSON reply cannot be stitched: send it as it is
        return local
    if isinstance(data, dict):
        if local.status < 300:
            data = stitch(data, servers)
        data = {**data, "servers": servers, "servers_summary": summary(servers)}
    return reply(data, local.status)
