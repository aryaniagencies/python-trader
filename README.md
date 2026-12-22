# HyperTrade: multi-account Zerodha F&O / MCX trader on Cloudflare Workers

```
Browser -> Cloudflare Worker (Python) --reads--> api.kite.trade
                    |
                    +--orders--> relay.py on your static-IP server --> api.kite.trade
```

**Why the relay:** Zerodha accepts API orders only from a registered static IP, and a normal Worker does not have one.
The same IP may be shared only by immediate family (spouse, dependent children, dependent parents).
Do not use this to trade for anyone else: Zerodha may suspend the account and API keys.

**Own Linux server instead of Cloudflare:** see `deploy/LINUX.md`.

## 0. Try it first (no keys, fake broker)
    python3 tools/demo.py        # http://127.0.0.1:8788  password: demo-password-12345

## 1. Zerodha, once per account (developers.kite.trade)
1. Create a Kite Connect app for each account.
2. Redirect URL: `https://zerodha-multi-trader.<your-subdomain>.workers.dev/auth/callback`
3. In your developer profile, register the relay server's public IP. If the server has IPv6 too, register both.

## 2. Config files
* `src/accounts_config.py`: names, parent/child role, client IDs, MAX_LOTS.
* `cp config/secrets.example.json config/secrets.json`, then fill in keys and passwords. It is git-ignored. Never commit it.

Adding an account = one line in the first file and two keys in the second.

## 3. Relay (on the static-IP server)
    RELAY_SECRET='same value as in secrets.json' python3 relay/relay.py
It listens on localhost only. Give it HTTPS, for example with a Cloudflare Tunnel to http://127.0.0.1:8787,
and keep it running with systemd or similar. Put that HTTPS address in `RELAY_URL` in `wrangler.jsonc`.

## 4. Deploy (needs uv and Node.js)
    uv run pywrangler deploy
    uv run pywrangler secret bulk config/secrets.json

Python instrument files are large; plan on the Workers Paid plan, as the free CPU limit is very tight.

## Daily use
Open the site, enter the password, click each red account and log in to Zerodha (tokens expire every morning),
pick the contract, set parent and child lots, EXECUTE ALL, confirm. Then press **Check fill status**:
PLACED only means Zerodha accepted the order, not that it filled.

## Safety behaviour
* If any selected account is offline, nothing is sent.
* A double submit of the same batch is refused.
* Orders are never retried automatically. On UNKNOWN, check the Zerodha order book first.
* Accounts are independent: one can fail (margin, etc.) while others fill. There is no auto-rollback.
* Orders above the freeze quantity are auto-sliced. Market and SL-M orders carry automatic market protection.
* Lots x lot size = quantity. For MCX, Kite's lot size is 1, so quantity is the number of lots.

## Recommended
Put Cloudflare Access (email one-time code) in front of the site. A password is the only lock otherwise.

## Not included
Square-off / cancel / modify buttons, live prices (needs the paid Kite Connect plan and more code), GTT.

## Tests
    python3 -m unittest discover -s tests
To run on the real Workers runtime locally: `python3 tools/make_dev_vars.py --mock`,
`python3 tools/mock_kite.py`, and `uv run pywrangler dev --port 8788`.
