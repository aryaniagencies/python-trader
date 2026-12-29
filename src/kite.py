"""Minimal Kite Connect v3 REST client. The official SDK needs sockets/threads, which Workers lack."""
import csv
import hashlib
import json
import re
from urllib.parse import urlencode

from workers import fetch

REAL_API = "https://api.kite.trade"
EXCHANGES = ("NFO", "BFO", "MCX")


class KiteError(Exception):
    def __init__(self, message, kind="KiteError", status=502):
        super().__init__(message)
        self.kind, self.status = kind, status


async def _send(url, method="GET", headers=None, form=None):
    headers = {"X-Kite-Version": "3", **(headers or {})}
    options = {"method": method, "headers": headers}
    if form is not None:
        headers["Content-Type"] = "application/x-www-form-urlencoded"
        options["body"] = urlencode(form)
    res = await fetch(url, **options)
    return res.status, await res.text()


def _unwrap(status, text):
    try:
        payload = json.loads(text)
    except ValueError:
        raise KiteError(f"Unreadable reply (HTTP {status})", "BadReply", status)
    if not isinstance(payload, dict) or status >= 400 or payload.get("status") != "success":
        payload = payload if isinstance(payload, dict) else {}
        raise KiteError(payload.get("message", f"HTTP {status}"), payload.get("error_type", "KiteError"), status)
    return payload["data"]


def auth(api_key, token):
    return {"Authorization": f"token {api_key}:{token}"}


async def create_session(base, api_key, api_secret, request_token):
    checksum = hashlib.sha256((api_key + request_token + api_secret).encode()).hexdigest()
    return _unwrap(*await _send(f"{base}/session/token", "POST",
                                form={"api_key": api_key, "request_token": request_token, "checksum": checksum}))


async def orders(base, api_key, token):
    return _unwrap(*await _send(f"{base}/orders", headers=auth(api_key, token)))


async def positions(base, api_key, token):
    return _unwrap(*await _send(f"{base}/portfolio/positions", headers=auth(api_key, token)))


async def _order_call(env, api_key, token, method, path, form=None):
    """Everything that places, changes or cancels orders must leave from the registered static IP."""
    base, headers = env.KITE_API, auth(api_key, token)
    relay = (getattr(env, "RELAY_URL", "") or "").rstrip("/")
    if relay:
        base, headers = relay, {**headers, "X-Relay-Secret": env.RELAY_SECRET}
    elif base == REAL_API and getattr(env, "DIRECT_ORDERS", "") != "yes":  # "yes": host has the static IP
        raise KiteError("RELAY_URL is not set, so Zerodha would reject this (static IP rule)", "Config")
    status, text = await _send(base + path, method, headers, form)
    # A gateway failure means we cannot know whether the exchange got it.
    if status >= 500:
        raise KiteError(f"HTTP {status} from order path", "Unknown", status)
    return _unwrap(status, text)


def _order_path(variety, order_id):
    if variety not in ("regular", "amo") or not re.fullmatch(r"[0-9]{1,25}", str(order_id)):
        raise KiteError("Bad order reference", "Config")
    return f"/orders/{variety}/{order_id}"


async def place_order(env, api_key, token, form):
    return await _order_call(env, api_key, token, "POST", "/orders/regular", form)


async def modify_order(env, api_key, token, variety, order_id, form):
    return await _order_call(env, api_key, token, "PUT", _order_path(variety, order_id), form)


async def cancel_order(env, api_key, token, variety, order_id):
    return await _order_call(env, api_key, token, "DELETE", _order_path(variety, order_id))


async def convert_position(env, api_key, token, form):
    return await _order_call(env, api_key, token, "PUT", "/portfolio/positions", form)


_cache = {}  # (exchange, day) -> CSV text, reused while this isolate is warm


async def instruments_csv(base, exchange, api_key, token, day):
    key = (exchange, day)
    if key not in _cache:
        status, text = await _send(f"{base}/instruments/{exchange}", headers=auth(api_key, token))
        if status >= 400:
            _unwrap(status, text)
        for old in [k for k in _cache if k[1] != day]:
            del _cache[old]
        _cache[key] = text
    return _cache[key]


def find_instrument(text, symbol):
    """Read one row without parsing the whole (large) file, to stay inside CPU limits."""
    header_end = text.find("\n")
    hit = text.find(f",{symbol},", header_end)
    if hit < 0:
        return None
    start = text.rfind("\n", 0, hit) + 1
    end = text.find("\n", hit)
    header = next(csv.reader([text[:header_end].strip()]))
    row = next(csv.reader([text[start:end if end > 0 else len(text)].strip()]))
    item = dict(zip(header, row))
    return item if item.get("tradingsymbol") == symbol else None
