# Host on a Linux server (no Cloudflare, no relay)

Needs: Python 3.11+, a static public IP, a domain name pointing to it, ports 80 and 443 open, and Caddy.

1. Zerodha (developers.kite.trade): register the server's IP (IPv4, and IPv6 if it has one).
   Redirect URL of every app: `https://trade.example.com/auth/callback`
2. Copy the project and create the service user:

       sudo cp -r zerodha-multi-trader /opt/
       sudo useradd --system --no-create-home hypertrade
       cd /opt/zerodha-multi-trader
       sudo cp config/secrets.example.json config/secrets.json
       sudo nano config/secrets.json        # keys, passwords, and add "PUBLIC_URL": "https://trade.example.com",
       sudo nano src/accounts_config.py     # your accounts
       sudo mkdir -p data
       sudo chown -R hypertrade: data config/secrets.json
       sudo chmod 700 data && sudo chmod 600 config/secrets.json

3. Start it:

       sudo cp deploy/hypertrade.service /etc/systemd/system/
       sudo systemctl daemon-reload && sudo systemctl enable --now hypertrade
       journalctl -u hypertrade -f

4. HTTPS: put your domain in `deploy/Caddyfile`, then

       sudo cp deploy/Caddyfile /etc/caddy/Caddyfile && sudo systemctl reload caddy

Restart after any config change: `sudo systemctl restart hypertrade`. Do not open port 8788 to the internet.
