import asyncio
import functools
import hashlib
import hmac
import json
import secrets
import time
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs, quote, urlparse

from workers import DurableObject, Response, WorkerEntrypoint

import broadcast
import kite
import orders
from accounts_config import ACCOUNTS, MAX_LOTS

IST = timezone(timedelta(hours=5, minutes=30))
SESSION_SECONDS = 10 * 3600
NO_STORE = {"Cache-Control": "no-store"}
GAP = 0.12  # seconds between orders of ONE account: Kite allows 10 orders/second per account


def trading_day():
    # Kite access tokens die at 6 AM IST.
    return (datetime.now(IST) - timedelta(hours=6)).date().isoformat()


class Store(DurableObject):
    """One strongly consistent store: daily tokens, double-click guard, login throttle,
    the trade log, and the ledger of what THIS website opened (so it never touches other positions)."""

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

    async def log(self, line):
        await self.ctx.storage.put(f"log:{time.time_ns()}-{secrets.token_hex(2)}", line)

    async def _ledger(self, account_id):
        raw = await self.ctx.storage.get(f"ledger:{account_id}")
        return json.loads(str(raw)) if raw else {}

    async def _save_ledger(self, account_id, ledger):
        await self.ctx.storage.put(f"ledger:{account_id}", json.dumps(ledger))

    async def _tags(self, account_id):
        raw = await self.ctx.storage.get(f"tags:{account_id}")
        return json.loads(str(raw)) if raw else {}

    async def _save_tags(self, account_id, tags):
        await self.ctx.storage.put(f"tags:{account_id}", json.dumps(tags))

    async def get_tags(self, account_id):
        """Which batches (one click of EXECUTE each) opened every open position: {ledger key: [tags]}."""
        return json.dumps(await self._tags(account_id))

    async def apply_fills(self, account_id, fills_json):
        """Count each fill exactly once. Returns the NEW fills, so the caller can log them."""
        ledger, events, tags = await self._ledger(account_id), [], None
        for f in json.loads(fills_json):
            key = f"fill:{account_id}:{f['order_id']}"
            delta = int(f["filled"]) - int(str(await self.ctx.storage.get(key) or 0))
            if delta <= 0:
                continue
            k = orders.ledger_key(f["exchange"], f["tradingsymbol"], f["product"])
            ledger[k] = ledger.get(k, 0) + (delta if f["side"] == "BUY" else -delta)
            tag = str(f.get("tag") or "")
            if tag and not tag.startswith("MTX"):  # MTX = exit orders: they close a position, not open it
                tags = tags if tags is not None else await self._tags(account_id)
                if tag not in tags.setdefault(k, []):
                    tags[k].append(tag)
            await self.ctx.storage.put(key, str(int(f["filled"])))
            events.append({**f, "new_quantity": delta})
        if events:
            await self._save_ledger(account_id, ledger)
        if tags is not None:
            await self._save_tags(account_id, tags)
        return json.dumps(events)

    async def reconcile(self, account_id, live_json):
        """Never claim more than the broker really holds: closed or shrunk elsewhere, we follow."""
        live, ledger, kept = json.loads(live_json), await self._ledger(account_id), {}
        for k, q in ledger.items():
            now = live.get(k, 0)
            if q and now and (q > 0) == (now > 0):
                kept[k] = q if abs(q) <= abs(now) else now
        if kept != ledger:
            await self._save_ledger(account_id, kept)
        tags = await self._tags(account_id)
        pruned = {k: v for k, v in tags.items() if k in kept}
        if pruned != tags:
            await self._save_tags(account_id, pruned)
        return json.dumps(kept)

    async def move_ledger(self, account_id, old_key, new_key, quantity):
        ledger = await self._ledger(account_id)
        ledger[old_key] = ledger.get(old_key, 0) - quantity
        ledger[new_key] = ledger.get(new_key, 0) + quantity
        await self._save_ledger(account_id, {k: v for k, v in ledger.items() if v})
        tags = await self._tags(account_id)
        moved = tags.pop(old_key, None)
        if moved:
            tags[new_key] = sorted(set(tags.get(new_key, []) + moved))
            await self._save_tags(account_id, tags)
        return True

    async def record_batch(self, tag, info_json):
        """Remember WHICH accounts each batch went to, so later changes can be aimed at exactly them."""
        raw = await self.ctx.storage.get("batches")
        data = json.loads(str(raw)) if raw else {}
        data.pop(tag, None)
        data[tag] = json.loads(info_json)
        for old in list(data)[:-200]:  # keep the newest 200 only
            del data[old]
        await self.ctx.storage.put("batches", json.dumps(data))
        return True

    async def get_batches(self, tags_json):
        raw = await self.ctx.storage.get("batches")
        data = json.loads(str(raw)) if raw else {}
        return json.dumps({t: data[t] for t in json.loads(tags_json) if t in data})


def reply(data, status=200, headers=None):
    return Response(json.dumps(data), status=status,
                    headers={"Content-Type": "application/json", **NO_STORE, **(headers or {})})


def _failure(e):
    """Turn an exception into the JSON error reply."""
    if isinstance(e, orders.BadRequest):
        return reply({"error": str(e)}, 400)
    if isinstance(e, ValueError):
        return reply({"error": "Invalid request"}, 400)
    if isinstance(e, kite.KiteError):
        return reply({"error": str(e)}, 502)
    print("unhandled", type(e).__name__, e)  # never leak internals to the browser
    return reply({"error": "Server error. Check Zerodha order book before retrying any order."}, 500)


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

    async def log(self, event, **fields):
        """Trade log: one JSON line per event. Printed too, so it also lands in journalctl / Workers logs."""
        line = json.dumps({"time": datetime.now(IST).isoformat(timespec="seconds"), "event": event, **fields},
                          separators=(",", ":"), default=str)
        print("TRADELOG", line)
        try:
            await self.store().log(line)
        except Exception as e:  # a logging problem must never stop trading
            print("trade log write failed:", type(e).__name__, e)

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

            raw = await request.text() if request.method == "POST" else ""  # a body can only be read once
            call = lambda: self._route(request.method, path, query, raw)
            if broadcast.SERVERS and broadcast.wants(request.method, path):
                return await broadcast.run(request.method, path, url.query, raw, call, _failure, reply)
            return await call()
        except Exception as e:
            return _failure(e)

    async def _route(self, method, path, query, raw):
        if method == "GET":
            if path == "/api/accounts":
                return await self.accounts()
            if path == "/api/instruments":
                return await self.instruments(query.get("exchange", [""])[0])
            if path == "/api/status":
                return await self.status(query.get("tag", [""])[0], query.get("ids", [""])[0])
            if path == "/api/orders":
                return await self.open_orders()
            if path == "/api/positions":
                return await self.open_positions()
            if path == "/auth/start":
                return self.auth_start(query.get("account", [""])[0])
            if path == "/auth/callback":
                return await self.auth_callback(query)
        elif method == "POST":
            routes = {"/api/execute": self.execute, "/api/orders/modify": self.modify_orders,
                      "/api/orders/cancel": self.cancel_orders, "/api/positions/exit": self.exit_positions,
                      "/api/positions/convert": self.convert_positions}
            if path in routes:
                return await routes[path](json.loads(raw))
            if path == "/api/logout":
                return reply({"ok": True}, headers={"Set-Cookie": "session=; Max-Age=0; Path=/"})
        return reply({"error": "Not found"}, 404)

    # ---------- login / accounts ----------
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

    # ---------- instruments ----------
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

    async def _instrument(self, exchange, symbol):
        row = kite.find_instrument(await self._instrument_file(exchange), symbol)
        if not row:
            raise orders.BadRequest(f"Contract not found: {symbol}")
        return row

    async def _lot_size(self, exchange, symbol):
        try:
            return int((await self._instrument(exchange, symbol))["lot_size"])
        except (orders.BadRequest, kite.KiteError, ValueError, KeyError):
            return None

    # ---------- order book + ledger ----------
    async def book(self, account_id):
        """Fetch the order book, record new fills of OUR orders (ledger + log), return our orders.
        Returns None when the account is not connected."""
        token = await self.token(account_id)
        if not token:
            return None
        rows = await kite.orders(self.env.KITE_API, self.keys(account_id)[0], token)
        mine = [o for o in rows if orders.is_ours(o)]
        fills = [{"order_id": str(o["order_id"]), "filled": int(o.get("filled_quantity") or 0),
                  "average_price": o.get("average_price"), "exchange": o["exchange"],
                  "tradingsymbol": o["tradingsymbol"], "product": o["product"], "side": o["transaction_type"],
                  "status": o.get("status"), "tag": o.get("tag")}
                 for o in mine if int(o.get("filled_quantity") or 0) > 0]
        if fills:
            for event in json.loads(await self.store().apply_fills(account_id, json.dumps(fills))):
                await self.log("FILL", account=account_id, **event)
        return mine

    async def _safe_book(self, account_id):
        try:
            return account_id, await self.book(account_id), None
        except kite.KiteError as e:
            return account_id, None, str(e)

    async def sync_all(self):
        """Used by the background timer on a Linux server so fills are noticed without anyone watching."""
        for a in ACCOUNTS:
            try:
                await self.book(a["id"])
            except Exception as e:
                print("sync failed", a["id"], type(e).__name__, e)

    async def status(self, tag, ids):
        """'Placed' only means accepted. This reports COMPLETE / REJECTED / OPEN per order."""
        wanted = [i for i in ids.split(",") if i]
        for i in wanted:
            orders.account(i)
        found = []
        for account_id, mine, err in await asyncio.gather(*(self._safe_book(i) for i in wanted)):
            if err:
                found.append({"account": account_id, "status": "CHECK FAILED", "message": err})
            for o in mine or []:
                if o.get("tag") == tag:
                    found.append({"account": account_id, "status": o.get("status"), "filled": o.get("filled_quantity"),
                                  "quantity": o.get("quantity"), "message": o.get("status_message") or "",
                                  "tradingsymbol": o.get("tradingsymbol"), "side": o.get("transaction_type")})
        return reply({"orders": found})

    # ---------- running a batch of calls ----------
    async def _batch(self, event, jobs):
        """Run jobs together. Jobs for the same account start GAP seconds apart (broker rate limit).
        A job: account, info (shown to the user), extra (log only), call, read, after (optional)."""
        counts, tasks = {}, []

        async def run(job, delay):
            if delay:
                await asyncio.sleep(delay)
            row = {"account": job["account"], **job["info"], "order_ids": [], "message": ""}
            try:
                row["state"], row["order_ids"], row["message"] = job["read"](await job["call"]())
                if job.get("after"):
                    await job["after"]()
            except kite.KiteError as e:
                row["state"] = "unknown" if e.kind in ("Unknown", "BadReply") else "failed"
                row["message"] = str(e)
            except Exception as e:  # network drop: it may or may not have happened. Never auto-retry.
                row["state"], row["message"] = "unknown", f"{type(e).__name__}: check order book"
            await self.log(event, **row, **job.get("extra", {}))
            return row

        for job in jobs:
            n = counts.get(job["account"], 0)
            counts[job["account"]] = n + 1
            tasks.append(run(job, GAP * n))
        return list(await asyncio.gather(*tasks))

    def _order_job(self, account_id, key, token, form, **extra):
        return {"account": account_id, "info": {"tradingsymbol": form["tradingsymbol"],
                                                "side": form["transaction_type"], "quantity": form["quantity"]},
                "extra": {"tag": form["tag"], "order_type": form["order_type"], "product": form["product"],
                          "price": form.get("price"), "trigger_price": form.get("trigger_price"), **extra},
                "call": functools.partial(kite.place_order, self.env, key, token, form), "read": orders.read_result}

    async def _remember(self, tag, stamp, rows):
        keep = ("account", "tradingsymbol", "side", "quantity", "state")
        try:
            await self.store().record_batch(tag, json.dumps({"time": stamp, "legs": [{k: r.get(k) for k in keep} for r in rows]}))
        except Exception as e:  # remembering must never stop trading
            print("batch record failed:", type(e).__name__, e)

    async def _batches(self, tags):
        wanted = sorted({t for t in tags if t})
        return json.loads(await self.store().get_batches(json.dumps(wanted))) if wanted else {}

    # ---------- place orders (one order or a basket) ----------
    async def execute(self, body):
        items = orders.parse_basket(body)
        tag = "MT" + secrets.token_hex(6)
        legs, offline = [], set()
        for it in items:  # Pre-flight: prepare EVERY leg of EVERY order before sending ANY.
            instrument = await self._instrument(it["exchange"], it["tradingsymbol"])
            for account_id, lots in it["legs"]:
                token = await self.token(account_id)
                if not token:
                    offline.add(account_id)
                    continue
                form = orders.build_form(it, instrument, lots, tag)
                legs.append((it["side"], self._order_job(account_id, self.keys(account_id)[0], token, form,
                                                         lots=lots)))
        if offline:
            raise orders.BadRequest("Nothing was sent. Not connected: " + ", ".join(sorted(offline)))
        if not await self.store().claim(items[0]["request_id"]):
            return reply({"error": "This batch was already submitted. Check the order book."}, 409)
        stamp = datetime.now(IST).isoformat(timespec="seconds")
        await self._remember(tag, stamp, [{"account": j["account"], **{k: j["info"][k] for k in ("tradingsymbol", "side", "quantity")},
                                           "state": "planned"} for _s, j in legs])

        # BUY legs first (hedges lower the margin needed), then SELL legs. If any BUY leg did not go
        # through, the SELL legs are NOT sent, so you are never left with an unhedged short.
        results = []
        for side in ("BUY", "SELL"):
            wave = [job for s, job in legs if s == side]
            if not wave:
                continue
            if results and any(r["state"] != "placed" for r in results):
                for job in wave:
                    row = {"account": job["account"], **job["info"], "order_ids": [], "state": "skipped",
                           "message": "Not sent: a BUY leg did not go through"}
                    await self.log("ORDER", **row, **job["extra"])
                    results.append(row)
                continue
            results += await self._batch("ORDER", wave)
        await self._remember(tag, stamp, results)
        return reply({"tag": tag, "results": results})

    # ---------- open orders: list, modify, cancel ----------
    async def open_orders(self):
        rows, problems = [], []
        for account_id, mine, err in await asyncio.gather(*(self._safe_book(a["id"]) for a in ACCOUNTS)):
            if err:
                problems.append(f"{account_id}: {err}")
            for o in mine or []:
                if o.get("status") in orders.OPEN_STATUSES:
                    rows.append({"account": account_id, "order_id": str(o["order_id"]), "exchange": o["exchange"],
                                 "tradingsymbol": o["tradingsymbol"], "side": o["transaction_type"],
                                 "product": o["product"], "order_type": o["order_type"],
                                 "quantity": o["quantity"], "filled": o.get("filled_quantity") or 0,
                                 "price": o.get("price"), "trigger_price": o.get("trigger_price"),
                                 "status": o["status"], "time": o.get("order_timestamp"),
                                 "tag": o.get("tag") or next(iter(o.get("tags") or []), "")})
        rows.sort(key=lambda r: str(r["time"]), reverse=True)
        return reply({"orders": rows, "problems": problems, "batches": await self._batches(r["tag"] for r in rows)})

    async def _find_open(self, targets):
        """Every selected order must still be open and ours, or NOTHING is changed."""
        wanted = {}
        for account_id, order_id in targets:
            wanted.setdefault(account_id, []).append(order_id)
        found, problems = {}, []
        for account_id, mine, err in await asyncio.gather(*(self._safe_book(a) for a in wanted)):
            if err or mine is None:
                problems.append(f"{account_id}: {err or 'not connected'}")
                continue
            index = {str(o["order_id"]): o for o in mine}
            for order_id in wanted[account_id]:
                o = index.get(order_id)
                if o and o.get("status") in orders.OPEN_STATUSES:
                    found[(account_id, order_id)] = o
                else:
                    problems.append(f"{account_id} order {order_id} is not an open order from this website")
        if problems:
            raise orders.BadRequest("Nothing was changed. " + "; ".join(problems))
        return found

    def _change_job(self, account_id, o, call, **extra):
        return {"account": account_id,
                "info": {"order_id": str(o["order_id"]), "tradingsymbol": o["tradingsymbol"],
                         "side": o["transaction_type"], "quantity": o["quantity"]},
                "extra": {"old_price": o.get("price"), "old_trigger_price": o.get("trigger_price"),
                          "old_quantity": o["quantity"], **extra},
                "call": call, "read": orders.read_done}

    async def modify_orders(self, body):
        targets, changes = orders.parse_modify(body)
        found = await self._find_open(targets)
        jobs = []
        for account_id, order_id in targets:
            o = found[(account_id, order_id)]
            instrument = (await self._instrument(o["exchange"], o["tradingsymbol"])
                          if changes["price"] or changes["trigger_price"] or changes["lots"] else None)
            form = orders.modify_form(o, changes, instrument)
            call = functools.partial(kite.modify_order, self.env, self.keys(account_id)[0],
                                     await self.token(account_id), o.get("variety") or "regular", order_id, form)
            jobs.append(self._change_job(account_id, o, call, change=form))
        return reply({"results": await self._batch("MODIFY", jobs)})

    async def cancel_orders(self, body):
        targets = orders.parse_targets(body)
        found = await self._find_open(targets)
        jobs = []
        for account_id, order_id in targets:
            o = found[(account_id, order_id)]
            call = functools.partial(kite.cancel_order, self.env, self.keys(account_id)[0],
                                     await self.token(account_id), o.get("variety") or "regular", order_id)
            jobs.append(self._change_job(account_id, o, call))
        return reply({"results": await self._batch("CANCEL", jobs)})

    # ---------- positions opened by this website ----------
    async def _effective(self, account_ids):
        """What this website may touch: its own ledger, capped by what the broker really shows."""
        out, problems = {}, []

        async def one(account_id):
            try:
                if await self.book(account_id) is None:  # also records any new fills first
                    return
                data = await kite.positions(self.env.KITE_API, self.keys(account_id)[0], await self.token(account_id))
            except kite.KiteError as e:
                problems.append(f"{account_id}: {e}")
                return
            live, rows = {}, {}
            for r in data.get("net", []):
                if int(r.get("quantity") or 0):
                    k = orders.ledger_key(r["exchange"], r["tradingsymbol"], r["product"])
                    live[k], rows[k] = int(r["quantity"]), r
            kept = json.loads(await self.store().reconcile(account_id, json.dumps(live)))
            tags = json.loads(await self.store().get_tags(account_id))
            for k, q in kept.items():
                r = rows[k]
                out[(account_id, k)] = {
                    "account": account_id, "exchange": r["exchange"], "tradingsymbol": r["tradingsymbol"],
                    "product": r["product"], "quantity": q, "average_price": r.get("average_price"),
                    "last_price": r.get("last_price"), "batches": tags.get(k, []),
                    "position_type": "overnight" if int(r.get("overnight_quantity") or 0) else "day"}

        await asyncio.gather(*(one(a) for a in account_ids))
        return out, problems

    async def open_positions(self):
        eff, problems = await self._effective([a["id"] for a in ACCOUNTS])
        rows = []
        for row in eff.values():
            lot = await self._lot_size(row["exchange"], row["tradingsymbol"])
            qty = row["quantity"]
            avg, ltp = float(row["average_price"] or 0), float(row["last_price"] or 0)
            rows.append({**row, "lot_size": lot,
                         "lots": abs(qty) // lot if lot and abs(qty) % lot == 0 else None,
                         "pnl": round((ltp - avg) * qty, 2)})
        rows.sort(key=lambda r: (r["tradingsymbol"], r["account"]))
        return reply({"positions": rows, "problems": problems,
                      "batches": await self._batches(t for r in rows for t in r["batches"])})

    async def exit_positions(self, body):
        request = orders.parse_exits(body)
        eff, problems = await self._effective(sorted({i["account"] for i in request["items"]}))
        if problems:
            raise orders.BadRequest("Nothing was sent. " + "; ".join(problems))
        tag, jobs = "MTX" + secrets.token_hex(5), []  # MTX = an exit batch
        for it in request["items"]:
            row = eff.get((it["account"], orders.ledger_key(it["exchange"], it["tradingsymbol"], it["product"])))
            if not row:
                raise orders.BadRequest(f"Nothing was sent. {it['tradingsymbol']} is not an open website position "
                                        f"on {it['account']} any more")
            have = abs(row["quantity"])
            quantity = have
            if it["lots"] is not None:
                lot = await self._lot_size(it["exchange"], it["tradingsymbol"])
                if not lot:
                    raise orders.BadRequest("Lot size unavailable. Exit the whole position instead")
                quantity = it["lots"] * lot
                if quantity > have:
                    raise orders.BadRequest(f"Nothing was sent. {it['tradingsymbol']} on {it['account']} has only "
                                            f"{have // lot} lot(s) open")
            form = orders.exit_form(row, quantity, tag)
            jobs.append(self._order_job(it["account"], self.keys(it["account"])[0], await self.token(it["account"]),
                                        form, reason="exit"))
        if not await self.store().claim(request["request_id"]):
            return reply({"error": "This exit was already submitted. Check the order book."}, 409)
        return reply({"tag": tag, "results": await self._batch("EXIT", jobs)})

    async def convert_positions(self, body):
        items = orders.parse_converts(body)
        eff, problems = await self._effective(sorted({i["account"] for i in items}))
        if problems:
            raise orders.BadRequest("Nothing was changed. " + "; ".join(problems))
        jobs = []
        for it in items:
            old_key = orders.ledger_key(it["exchange"], it["tradingsymbol"], it["product"])
            row = eff.get((it["account"], old_key))
            if not row:
                raise orders.BadRequest(f"Nothing was changed. {it['tradingsymbol']} is not an open website "
                                        f"position on {it['account']} any more")
            form = {"exchange": it["exchange"], "tradingsymbol": it["tradingsymbol"],
                    "transaction_type": "BUY" if row["quantity"] > 0 else "SELL",
                    "position_type": row["position_type"], "quantity": abs(row["quantity"]),
                    "old_product": it["product"], "new_product": it["new_product"]}
            new_key = orders.ledger_key(it["exchange"], it["tradingsymbol"], it["new_product"])
            jobs.append({
                "account": it["account"],
                "info": {"tradingsymbol": it["tradingsymbol"], "side": form["transaction_type"],
                         "quantity": form["quantity"]},
                "extra": {"from_product": it["product"], "to_product": it["new_product"]},
                "call": functools.partial(kite.convert_position, self.env, self.keys(it["account"])[0],
                                          await self.token(it["account"]), form),
                "read": orders.read_done,
                "after": functools.partial(self.store().move_ledger, it["account"], old_key, new_key,
                                           row["quantity"])})
        return reply({"results": await self._batch("CONVERT", jobs)})
