"use strict";
const $ = id => document.getElementById(id);
const el = (tag, text, cls) => { const n = document.createElement(tag); if (text !== undefined) n.textContent = text; if (cls) n.className = cls; return n; };
let accounts = [], maxLots = 1, instruments = [], side = "BUY", busy = false, pending = null, soundOn = false;

async function api(path, body) {
  const res = await fetch(path, body ? {method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(body)} : undefined);
  const text = await res.text();
  let data = text;
  try { data = JSON.parse(text); } catch (_) {}
  if (!res.ok) {
    if (res.status === 401 && path !== "/api/login") show(false);
    throw new Error(data.error || "HTTP " + res.status);
  }
  return data;
}

function show(signedIn) {
  $("login").hidden = signedIn; $("app").hidden = !signedIn; $("logout").hidden = !signedIn;
}

async function loadAccounts() {
  const data = await api("/api/accounts");
  accounts = data.accounts; maxLots = data.max_lots; show(true);
  $("parentLots").max = $("childLots").max = maxLots;
  $("chips").replaceChildren(...accounts.map(a => {
    const c = el("a", `${a.connected ? "🟢" : "🔴"} ${a.name} · ${a.user_id} (${a.role})`, "chip" + (a.connected ? " on" : ""));
    c.href = "/auth/start?account=" + encodeURIComponent(a.id);
    return c;
  }));
  const option = a => new Option(`${a.name} (${a.user_id})${a.connected ? "" : " · OFFLINE"}`, a.id);
  const kids = accounts.filter(a => a.role === "child");
  $("parent").replaceChildren(...accounts.filter(a => a.role === "parent").map(option));
  $("child").replaceChildren(new Option(`ALL child accounts (${kids.length})`, "*"), ...kids.map(option), new Option("None (parent only)", ""));
  if (accounts.some(a => a.connected)) await loadInstruments(); else update();
}

// Kite's CSV only quotes the name column, but handle quotes properly anyway.
const splitCsv = line => (line.match(/("([^"]|"")*"|[^,]*)(,|$)/g) || []).map(c => c.replace(/,$/, "").replace(/^"|"$/g, ""));

async function loadInstruments() {
  const exchange = $("exchange").value;
  instruments = []; filter();
  $("contractInfo").textContent = "Loading contracts…";
  try {
    const lines = (await api("/api/instruments?exchange=" + exchange)).trim().split("\n");
    if (exchange !== $("exchange").value) return;
    const head = splitCsv(lines.shift().trim());
    instruments = lines.map(l => Object.fromEntries(splitCsv(l.trim()).map((v, i) => [head[i], v])))
      .filter(r => ["FUT", "CE", "PE"].includes(r.instrument_type))
      .sort((a, b) => a.expiry.localeCompare(b.expiry) || Number(a.strike) - Number(b.strike));
    $("contractInfo").textContent = `${instruments.length} contracts loaded. Type to search.`;
  } catch (e) { $("contractInfo").textContent = e.message; }
  filter();
}

function filter() {
  const words = $("search").value.toUpperCase().split(/\s+/).filter(Boolean);
  const hits = instruments.filter(r => words.every(w => `${r.tradingsymbol} ${r.name} ${r.expiry}`.includes(w))).slice(0, 100);
  $("contract").replaceChildren(...hits.map(r => new Option(`${r.tradingsymbol}  |  exp ${r.expiry}  |  lot ${r.lot_size}`, r.tradingsymbol)));
  update();
}

const selected = () => instruments.find(r => r.tradingsymbol === $("contract").value);

function legs() {
  const parent = accounts.find(a => a.id === $("parent").value);
  const pick = $("child").value;
  const kids = accounts.filter(a => a.role === "child" && (pick === "*" || a.id === pick));
  return [parent && {...parent, lots: Number($("parentLots").value)}, ...kids.map(a => ({...a, lots: Number($("childLots").value)}))].filter(Boolean);
}

function update() {
  const type = $("orderType").value, item = selected(), list = legs();
  $("price").disabled = !["LIMIT", "SL"].includes(type);
  $("trigger").disabled = !["SL", "SL-M"].includes(type);
  const lotsOk = list.every(l => Number.isInteger(l.lots) && l.lots >= 1 && l.lots <= maxLots);
  const offline = list.filter(l => !l.connected).map(l => l.name);
  let text = "Select a contract";
  if (!lotsOk) text = `Lots must be a whole number from 1 to ${maxLots}`;
  else if (offline.length) text = "Offline: " + offline.join(", ");
  else if (item) text = `${side} ${item.tradingsymbol} · ${list.length} account(s) · total ${list.reduce((s, l) => s + l.lots, 0)} lot(s)`;
  $("summary").textContent = text;
  $("fire").disabled = busy || !item || !lotsOk || offline.length > 0 || !list.length;
}

// Snapshot the order when the dialog opens: what you confirm is exactly what is sent.
function review() {
  const item = selected(), list = legs(), pick = $("child").value;
  pending = {
    request_id: crypto.randomUUID(), exchange: $("exchange").value, tradingsymbol: item.tradingsymbol, side,
    order_type: $("orderType").value, product: $("product").value, validity: $("validity").value,
    price: $("price").value, trigger_price: $("trigger").value, autoslice: $("autoslice").checked,
    parent_id: $("parent").value, parent_lots: Number($("parentLots").value), child_lots: Number($("childLots").value),
    child_ids: list.filter(l => l.role === "child").map(l => l.id)
  };
  const price = [!$("price").disabled && "price " + pending.price, !$("trigger").disabled && "trigger " + pending.trigger_price].filter(Boolean).join(", ");
  const table = el("table");
  list.forEach(l => {
    const tr = el("tr");
    tr.append(el("td", `${l.name} (${l.user_id})`), el("td", `${l.lots} lot(s)`), el("td", `qty ${l.lots * Number(item.lot_size)}`));
    table.append(tr);
  });
  $("confirmBody").replaceChildren(el("p", `${side} ${item.tradingsymbol} · ${pending.order_type} ${price} · ${pending.product} ${pending.validity}`, "summary"), table);
  $("confirm").showModal();
}

async function launch() {
  const order = pending; pending = null;
  $("confirm").close();
  if (!order) return;
  busy = true; update(); $("error").textContent = "";
  try {
    const out = await api("/api/execute", order);
    const ok = out.results.every(r => r.state === "placed");
    if (ok) celebrate();
    logBatch(order, out);
  } catch (e) {
    $("error").textContent = e.message + " If unsure whether orders went out, check the Zerodha order book before retrying.";
  }
  busy = false; update();
}

function logBatch(order, out) {
  if ($("log").querySelector("p.hint")) $("log").replaceChildren();
  const box = el("div");
  box.append(el("h2", `${new Date().toLocaleTimeString("en-IN", {timeZone: "Asia/Kolkata"})} · ${order.side} ${order.tradingsymbol}`));
  const table = el("table");
  out.results.forEach(r => {
    const tr = el("tr");
    tr.append(el("td", r.account), el("td", "qty " + r.quantity), el("td", r.state.toUpperCase(), r.state), el("td", r.message || r.order_ids.join(", ")));
    table.append(tr);
  });
  const check = el("button", "🔄 Check fill status", "ghost"), fills = el("table");
  check.type = "button";
  check.onclick = async () => {
    try {
      const data = await api(`/api/status?tag=${out.tag}&ids=${out.results.map(r => r.account).join(",")}`);
      fills.replaceChildren(...(data.orders.length ? data.orders : [{account: "-", status: "NOT FOUND"}]).map(o => {
        const tr = el("tr");
        tr.append(el("td", o.account), el("td", o.status, o.status), el("td", o.quantity ? `filled ${o.filled}/${o.quantity}` : ""), el("td", o.message || ""));
        return tr;
      }));
    } catch (e) { $("error").textContent = e.message; }
  };
  box.append(table, check, fills);
  $("log").prepend(box);
}

// ---------- the boss-pleasing department ----------
const canvas = $("stars"), ctx = canvas.getContext("2d");
const calm = matchMedia("(prefers-reduced-motion: reduce)").matches;
let stars = [], bits = [];
function resize() {
  canvas.width = innerWidth; canvas.height = innerHeight;
  stars = Array.from({length: 120}, () => ({x: Math.random() * innerWidth, y: Math.random() * innerHeight, v: Math.random() * .6 + .1}));
}
function frame() {
  ctx.clearRect(0, 0, canvas.width, canvas.height);
  ctx.fillStyle = "#9fd8ff";
  stars.forEach(s => { s.y = (s.y + s.v) % canvas.height; ctx.fillRect(s.x, s.y, s.v * 3, s.v * 3); });
  bits = bits.filter(b => b.y < canvas.height);
  bits.forEach(b => { b.x += b.vx; b.y += b.vy; b.vy += .18; ctx.fillStyle = b.c; ctx.fillRect(b.x, b.y, 7, 10); });
  if (!calm) requestAnimationFrame(frame);
}
function beep() {
  if (!soundOn) return;
  const ac = new AudioContext();
  [440, 660, 880, 1320].forEach((f, i) => {
    const o = ac.createOscillator(), g = ac.createGain();
    o.type = "square"; o.frequency.value = f; g.gain.value = .05;
    o.connect(g).connect(ac.destination); o.start(ac.currentTime + i * .09); o.stop(ac.currentTime + i * .09 + .08);
  });
  setTimeout(() => ac.close(), 700);
}
function celebrate() {
  beep();
  if (calm) return;
  $("flash").classList.remove("boom"); void $("flash").offsetWidth; $("flash").classList.add("boom");
  const colors = ["#00ffa3", "#00e5ff", "#ff2bd6", "#ffd23f"];
  bits.push(...Array.from({length: 250}, (_, i) => ({x: innerWidth / 2, y: innerHeight / 2, vx: Math.random() * 16 - 8, vy: Math.random() * -13, c: colors[i % 4]})));
}

$("tickerText").textContent = "⚡ MULTI-ACCOUNT EXECUTION ENGINE ◆ NSE F&O ◆ BSE F&O ◆ MCX COMMODITIES ◆ ONE CLICK, ALL ACCOUNTS ◆ CHECK YOUR LOTS BEFORE YOU LAUNCH ⚡";
const tick = () => $("clock").textContent = new Date().toLocaleTimeString("en-GB", {timeZone: "Asia/Kolkata"});
tick(); setInterval(tick, 500);
addEventListener("resize", resize); resize(); frame();

$("login").onsubmit = async e => {
  e.preventDefault();
  try { await api("/api/login", {password: $("password").value}); $("password").value = ""; $("loginError").textContent = ""; await loadAccounts(); }
  catch (err) { $("loginError").textContent = err.message; }
};
$("logout").onclick = async () => { await api("/api/logout", {}); show(false); };
$("sound").onclick = () => { soundOn = !soundOn; $("sound").textContent = soundOn ? "🔊 Sound on" : "🔇 Sound off"; beep(); };
document.querySelectorAll(".side").forEach(b => b.onclick = () => {
  side = document.body.dataset.side = b.dataset.side;
  document.querySelectorAll(".side").forEach(x => x.classList.toggle("on", x === b));
  update();
});
$("exchange").onchange = () => { $("search").value = ""; loadInstruments(); };
$("search").oninput = filter;
["parent", "child", "parentLots", "childLots", "contract", "orderType"].forEach(id => $(id).addEventListener("input", update));
$("fire").onclick = review;
$("cancel").onclick = () => { pending = null; $("confirm").close(); };
$("go").onclick = launch;

loadAccounts().catch(() => show(false));
