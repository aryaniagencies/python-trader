#!/usr/bin/env python3
"""Fake Zerodha for demos and tests. No real money anywhere.  Listens on 127.0.0.1:8799."""
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlparse

USERS = {"key_PARENT1": "AB1234", "key_CHILD1": "CD5678", "key_CHILD2": "EF9012"}
HEAD = "instrument_token,exchange_token,tradingsymbol,name,last_price,expiry,strike,tick_size,lot_size,instrument_type,segment,exchange\n"
ROWS = {
    "NFO": [("NIFTY26DEC25000CE", "NIFTY", "2026-12-29", 25000, 65, "CE"),
            ("NIFTY26DEC25000PE", "NIFTY", "2026-12-29", 25000, 65, "PE"),
            ("BANKNIFTY26DECFUT", "BANKNIFTY", "2026-12-29", 0, 30, "FUT")],
    "BFO": [("SENSEX26DEC82000CE", "SENSEX", "2026-12-31", 82000, 20, "CE")],
    "MCX": [("CRUDEOIL27JANFUT", "CRUDEOIL", "2027-01-19", 0, 1, "FUT")],
}
BOOK = {}


class Mock(BaseHTTPRequestHandler):
    def send(self, status, body, kind="application/json", extra=None):
        data = body.encode() if isinstance(body, str) else json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(data)))
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(data)

    def key(self):
        return self.headers.get("Authorization", " :").split(" ", 1)[1].split(":")[0]

    def do_GET(self):
        url = urlparse(self.path)
        q = parse_qs(url.query)
        if url.path == "/connect/login":
            account = unquote(q["redirect_params"][0]).split("=")[1]
            back = f"http://127.0.0.1:8788/auth/callback?request_token={q['api_key'][0]}&account={account}"
            return self.send(302, "", extra={"Location": back})
        if url.path.startswith("/instruments/"):
            ex = url.path.rsplit("/", 1)[1]
            rows = "".join(f'{i},{i},{s},"{n}",0,{e},{k},{1 if ex == "MCX" else 0.05},{l},{t},{ex},{ex}\n'
                           for i, (s, n, e, k, l, t) in enumerate(ROWS.get(ex, []), 1))
            return self.send(200, HEAD + rows, "text/csv")
        if url.path == "/orders":
            return self.send(200, {"status": "success", "data": BOOK.get(self.key(), [])})
        self.send(404, {"status": "error", "message": "not found"})

    def do_POST(self):
        form = {k: v[0] for k, v in parse_qs(self.rfile.read(int(self.headers["Content-Length"])).decode()).items()}
        if self.path == "/session/token":
            key = form["request_token"]
            return self.send(200, {"status": "success", "data": {"user_id": USERS[key], "access_token": "tok_" + key}})
        book = BOOK.setdefault(self.key(), [])
        order_id = f"{abs(hash(self.key())) % 10**6}{len(book):04d}"
        book.append({"order_id": order_id, "tag": form["tag"], "status": "COMPLETE",
                     "quantity": int(form["quantity"]), "filled_quantity": int(form["quantity"])})
        self.send(200, {"status": "success", "data": {"order_id": order_id}})


if __name__ == "__main__":
    print("Mock Zerodha on http://127.0.0.1:8799")
    ThreadingHTTPServer(("127.0.0.1", 8799), Mock).serve_forever()
