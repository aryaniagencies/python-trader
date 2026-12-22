#!/usr/bin/env python3
"""Order relay. Run on the server whose static IP is registered at developers.kite.trade.

It forwards ONLY new regular orders to Zerodha, and only with the shared secret.
    RELAY_SECRET=... python3 relay.py        (listens on 127.0.0.1:8787; put HTTPS in front)
Standard library only.
"""
import hmac
import os
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

SECRET = os.environ.get("RELAY_SECRET", "")
UPSTREAM = os.environ.get("KITE_API", "https://api.kite.trade")


class Relay(BaseHTTPRequestHandler):
    def do_POST(self):
        given = self.headers.get("X-Relay-Secret", "")
        if not hmac.compare_digest(given.encode(), SECRET.encode()):
            return self.answer(403, b'{"status":"error","message":"Relay: bad secret"}')
        length = int(self.headers.get("Content-Length", "0"))
        if self.path != "/orders/regular" or not 0 < length <= 4096:
            return self.answer(404, b'{"status":"error","message":"Relay: not allowed"}')
        headers = {h: self.headers[h] for h in ("Authorization", "X-Kite-Version", "Content-Type") if self.headers[h]}
        request = urllib.request.Request(UPSTREAM + self.path, self.rfile.read(length), headers, method="POST")
        try:
            with urllib.request.urlopen(request, timeout=15) as res:
                self.answer(res.status, res.read())
        except urllib.error.HTTPError as e:  # Zerodha's own rejection: pass it through
            self.answer(e.code, e.read())
        except Exception:  # outcome unknown, never retry
            self.answer(504, b'{"status":"error","message":"Relay: no reply from Zerodha"}')

    def answer(self, status, body):
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


if __name__ == "__main__":
    if len(SECRET) < 32:
        raise SystemExit("Set RELAY_SECRET to 32+ random characters")
    ThreadingHTTPServer(("127.0.0.1", int(os.environ.get("PORT", "8787"))), Relay).serve_forever()
