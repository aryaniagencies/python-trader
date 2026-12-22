import asyncio
import hashlib
import hmac
import json
import secrets
import time
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs, quote, urlparse

from workers import DurableObject, Response, WorkerEntrypoint

import kite
import orders
from accounts_config import ACCOUNTS, MAX_LOTS

IST = timezone(timedelta(hours=5, minutes=30))
SESSION_SECONDS = 10 * 3600
NO_STORE = {"Cache-Control": "no-store"}


def trading_day():
    # Kite access tokens die at 6 AM IST.
    return (datetime.now(IST) - timedelta(hours=6)).date().isoformat()


class Store(DurableObject):
    """One strongly consistent store: daily tokens, double-click guard, login throttle."""

    async def set_token(self, account_id, day, token):
        await self.ctx.storage.put(f"token:{account_id}", f"{day}|{token}")

    async def get_token(self, account_id, day):
        saved = await self.ctx.storage.get(f"token:{account_id}")
        if not saved:
            return ""
        saved_day, token = str(saved).split("|", 1)
        return token if saved_day == day else ""

    async def claim(self, request_id):
        if await self.ctx.storage.get(f"req:{request_id}"):
            return False
        await self.ctx.storage.put(f"req:{request_id}", "1")
        return True

    async def login_allowed(self, ip, now):
        raw = await self.ctx.storage.get(f"login:{ip}")
        start, count = map(int, str(raw).split("|")) if raw else (now, 0)
        if now - start > 900:
            start, count = now, 0
        await self.ctx.storage.put(f"login:{ip}", f"{start}|{count + 1}")
        return count < 10


def reply(data, status=200, headers=None):
    return Response(json.dumps(data), status=status,
                    headers={"Content-Type": "application/json", **NO_STORE, **(headers or {})})


def redirect(location):
    return Response("", status=302, headers={"Location": location, **NO_STORE})


class Default(WorkerEntrypoint):
    # ---------- helpers ----------
    def store(self):
        return self.env.STORE.get(self.env.STORE.idFromName("main"))

    def sign(self, expiry):
        return hmac.new(self.env.SESSION_SECRET.encode(), str(expiry).encode(), hashlib.sha256).hexdigest()

    def signed_in(self, request):
        for part in (request.headers.get("Cookie") or "").split(";"):
            name, _, value = part.strip().partition("=")
            if name == "session":
                expiry, _, sig = value.partition(".")
                return (expiry.isdigit() and int(expiry) > time.time()
                        and hmac.compare_digest(sig.encode(), self.sign(expiry).encode()))
        return False

    def keys(self, account_id):
        key = getattr(self.env, f"KITE_{account_id}_API_KEY", None)
        secret = getattr(self.env, f"KITE_{account_id}_API_SECRET", None)
        if not key or not secret:
            raise orders.BadRequest(f"API key/secret missing for {account_id}")
        return str(key), str(secret)

    async def token(self, account_id):
        return str(await self.store().get_token(account_id, trading_day()) or "")

    # ---------- router ----------
    async def fetch(self, request):
        url = urlparse(request.url)
        path, query = url.path, parse_qs(url.query)
        origin = f"{url.scheme}://{url.netloc}"
        try:
            for name, minimum in (("APP_PASSWORD", 16), ("SESSION_SECRET", 32)):
                if len(str(getattr(self.env, name, "") or "")) < minimum:
                    return reply({"error": f"Server not configured: {name} needs {minimum}+ characters"}, 500)
            if request.method == "POST":
                if request.headers.get("Origin") != origin:
                    return reply({"error": "Cross-site request blocked"}, 403)
                if path == "/api/login":
                    return await self.login(request, url.scheme == "https")
            if not self.signed_in(request):
                return reply({"error": "Please sign in"}, 401)

            if request.method == "GET":
                if path == "/api/accounts":
                    return await self.accounts()
                if path == "/api/instruments":
                    return await self.instruments(query.get("exchange", [""])[0])
                if path == "/api/status":
                    return await self.status(query.get("tag", [""])[0], query.get("ids", [""])[0])
                if path == "/auth/start":
                    return self.auth_start(query.get("account", [""])[0])
                if path == "/auth/callback":
                    return await self.auth_callback(query)
            elif request.method == "POST":
                if path == "/api/execute":
                    return await self.execute(json.loads(await request.text()))
                if path == "/api/logout":
                    return reply({"ok": True}, headers={"Set-Cookie": "session=; Max-Age=0; Path=/"})
            return reply({"error": "Not found"}, 404)
        except orders.BadRequest as e:
            return reply({"error": str(e)}, 400)
        except ValueError:
            return reply({"error": "Invalid request"}, 400)
        except kite.KiteError as e:
            return reply({"error": str(e)}, 502)
        except Exception as e:  # never leak internals to the browser
            print("unhandled", type(e).__name__, e)
            return reply({"error": "Server error. Check Zerodha order book before retrying any order."}, 500)

    # ---------- routes ----------
    async def login(self, request, secure):
        ip = request.headers.get("CF-Connecting-IP") or "local"
        if not await self.store().login_allowed(ip, int(time.time())):
            return reply({"error": "Too many attempts. Wait 15 minutes."}, 429)
        password = str(json.loads(await request.text()).get("password", ""))
        if not hmac.compare_digest(password.encode(), self.env.APP_PASSWORD.encode()):
            return reply({"error": "Wrong password"}, 401)
        expiry = int(time.time()) + SESSION_SECONDS
        cookie = (f"session={expiry}.{self.sign(expiry)}; Max-Age={SESSION_SECONDS}; Path=/; HttpOnly; SameSite=Lax"
                  + ("; Secure" if secure else ""))
        return reply({"ok": True}, headers={"Set-Cookie": cookie})

    async def accounts(self):
        out = [{**a, "connected": bool(await self.token(a["id"]))} for a in ACCOUNTS]
        return reply({"accounts": out, "max_lots": MAX_LOTS})

    def auth_start(self, account_id):
        orders.account(account_id)
        key, _ = self.keys(account_id)
        params = quote(f"account={account_id}", safe="")
        return redirect(f"{self.env.KITE_LOGIN}?v=3&api_key={quote(key)}&redirect_params={params}")

    async def auth_callback(self, query):
        acc = orders.account(query.get("account", [""])[0])
        key, secret = self.keys(acc["id"])
        data = await kite.create_session(self.env.KITE_API, key, secret, query.get("request_token", [""])[0])
        if data.get("user_id") != acc["user_id"]:
            raise orders.BadRequest(f"Signed in as {data.get('user_id')}, but {acc['id']} expects {acc['user_id']}")
        await self.store().set_token(acc["id"], trading_day(), data["access_token"])
        return redirect("/")

    async def _instrument_file(self, exchange):
        if exchange not in kite.EXCHANGES:
            raise orders.BadRequest("Unknown exchange")
        for a in ACCOUNTS:
            token = await self.token(a["id"])
            if token:
                return await kite.instruments_csv(self.env.KITE_API, exchange, self.keys(a["id"])[0],
                                                  token, trading_day())
        raise orders.BadRequest("Connect at least one account first")

    async def instruments(self, exchange):
        return Response(await self._instrument_file(exchange), headers={"Content-Type": "text/csv", **NO_STORE})

    async def execute(self, body):
        order = orders.parse(body)
        instrument = kite.find_instrument(await self._instrument_file(order["exchange"]), order["tradingsymbol"])
        if not instrument:
            raise orders.BadRequest("Contract not found on this exchange")

        # Pre-flight: prepare EVERY leg before sending ANY order.
        tag = "MT" + secrets.token_hex(6)
        legs, offline = [], []
        for account_id, lots in order["legs"]:
            token = await self.token(account_id)
            if not token:
                offline.append(account_id)
                continue
            legs.append((account_id, self.keys(account_id)[0], token, orders.build_form(order, instrument, lots, tag)))
        if offline:
            raise orders.BadRequest("Nothing was sent. Not connected: " + ", ".join(offline))
        if not await self.store().claim(order["request_id"]):
            return reply({"error": "This batch was already submitted. Check the order book."}, 409)

        async def fire(account_id, key, token, form):
            row = {"account": account_id, "quantity": form["quantity"], "order_ids": [], "message": ""}
            try:
                row["state"], row["order_ids"], row["message"] = orders.read_result(
                    await kite.place_order(self.env, key, token, form))
            except kite.KiteError as e:
                row["state"] = "unknown" if e.kind in ("Unknown", "BadReply") else "failed"
                row["message"] = str(e)
            except Exception as e:  # network drop: the order may or may not exist. Never auto-retry.
                row["state"], row["message"] = "unknown", f"{type(e).__name__}: check order book"
            return row

        results = await asyncio.gather(*(fire(*leg) for leg in legs))
        print("batch", tag, order["side"], order["tradingsymbol"],
              [(r["account"], r["quantity"], r["state"]) for r in results])
        return reply({"tag": tag, "results": results})

    async def status(self, tag, ids):
        """'Placed' only means accepted. This reports COMPLETE / REJECTED / OPEN per order."""
        found = []
        for account_id in [i for i in ids.split(",") if i]:
            orders.account(account_id)
            token = await self.token(account_id)
            if not token:
                continue
            try:
                book = await kite.orders(self.env.KITE_API, self.keys(account_id)[0], token)
            except kite.KiteError as e:
                found.append({"account": account_id, "status": "CHECK FAILED", "message": str(e)})
                continue
            found += [{"account": account_id, "status": o.get("status"), "filled": o.get("filled_quantity"),
                       "quantity": o.get("quantity"), "message": o.get("status_message") or ""}
                      for o in book if o.get("tag") == tag]
        return reply({"orders": found})
