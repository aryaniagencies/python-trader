"use strict";
const $ = id => document.getElementById(id);
const el = (tag, text, cls) => { const n = document.createElement(tag); if (text !== undefined) n.textContent = text; if (cls) n.className = cls; return n; };
const fmt = (n, d = 2) => Number(n).toLocaleString("en-IN", {maximumFractionDigits: d});
const MAX_BASKET = 8;
let accounts = [], maxLots = 1, instruments = [], side = "BUY", busy = false, soundOn = false;
let basket = [], ordersData = [], positionsData = [];
const selOrders = new Set(), selPos = new Set(), exitLots = new Map();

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
  $("login").hidden = signedIn; $("app").hidden = !signedIn; $("logout").hidden = !signedIn; $("tabs").hidden = !signedIn;
}

// ---------- pages (tabs) ----------
const VIEWS = ["trade", "orders", "positions"];
const currentView = () => VIEWS.includes(location.hash.slice(1)) ? location.hash.slice(1) : "trade";
function route() {
  const v = currentView();
  $("app").dataset.view = v;
  document.querySelectorAll("#tabs a").forEach(a => a.classList.toggle("on", a.dataset.view === v));
  if (v === "orders") loadOrders();
  if (v === "positions") loadPositions();
}

// ---------- accounts and contracts ----------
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
  route();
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
  const ready = !!item && lotsOk && offline.length === 0 && list.length > 0;
  $("fire").disabled = busy || !ready;
  $("addBasket").disabled = busy || !ready || basket.length >= MAX_BASKET;
  $("fireBasket").disabled = busy || basket.length === 0 || offline.length > 0 || !list.length;
}

// ---------- what is being sent ----------
const strip = ({_lot, ...rest}) => rest;
const target = () => ({parent_id: $("parent").value, child_ids: legs().filter(l => l.role === "child").map(l => l.id)});

function snapshot() {
  const item = selected();
  return {
    exchange: $("exchange").value, tradingsymbol: item.tradingsymbol, side, order_type: $("orderType").value,
    product: $("product").value, validity: $("validity").value, price: $("price").value,
    trigger_price: $("trigger").value, autoslice: $("autoslice").checked,
    parent_lots: Number($("parentLots").value), child_lots: Number($("childLots").value), _lot: Number(item.lot_size)
  };
}

const priceText = s => [["LIMIT", "SL"].includes(s.order_type) && "price " + s.price, ["SL", "SL-M"].includes(s.order_type) && "trigger " + s.trigger_price].filter(Boolean).join(", ");
const headline = s => `${s.side} ${s.tradingsymbol} · ${s.order_type} ${priceText(s)} · ${s.product} ${s.validity}${s.autoslice ? " · auto-slice" : ""}`;

// A dialog that resolves true (confirmed) or false (aborted, Escape, or closed).
function ask(title, nodes, okText = "CONFIRM") {
  $("confirmTitle").textContent = title;
  $("confirmBody").replaceChildren(...nodes);
  $("go").textContent = okText;
  const d = $("confirm");
  d.returnValue = "";
  return new Promise(resolve => {
    d.addEventListener("close", () => resolve(d.returnValue === "ok"), {once: true});
    d.showModal();
  });
}
$("go").onclick = () => $("confirm").close("ok");
$("cancel").onclick = () => $("confirm").close("no");

function review(items, title) {
  const parent = accounts.find(a => a.id === $("parent").value);
  const pick = $("child").value;
  const kids = accounts.filter(a => a.role === "child" && (pick === "*" || a.id === pick));
  const nodes = [];
  items.forEach(s => {
    nodes.push(el("p", headline(s), "summary"));
    const table = el("table");
    [[parent, s.parent_lots], ...kids.map(k => [k, s.child_lots])].forEach(([a, lots]) => {
      const tr = el("tr");
      tr.append(el("td", `${a.name} (${a.user_id})`), el("td", `${lots} lot(s)`), el("td", `qty ${lots * s._lot}`));
      table.append(tr);
    });
    nodes.push(table);
  });
  return ask(title, nodes);
}

async function send(body, title) {
  busy = true; update(); $("error").textContent = "";
  try {
    const out = await api("/api/execute", body);
    if (out.results.every(r => r.state === "placed")) celebrate();
    logBatch(title, out);
    if (body.items) { basket = []; renderBasket(); }
  } catch (e) {
    $("error").textContent = e.message + " If unsure whether orders went out, check the Zerodha order book before retrying.";
  }
  busy = false; update();
}

$("fire").onclick = async () => {
  const snap = snapshot();
  if (!(await review([snap], "⚠️ Confirm Launch"))) return;
  await send({request_id: crypto.randomUUID(), ...target(), ...strip(snap)}, `${snap.side} ${snap.tradingsymbol}`);
};

// ---------- basket ----------
function renderBasket() {
  $("basketPanel").hidden = basket.length === 0;
  $("basketList").replaceChildren(...basket.map((s, i) => {
    const row = el("div", undefined, "basket-item");
    const txt = el("span", `${headline(s)} · parent ${s.parent_lots} lot(s) / child ${s.child_lots} lot(s)`);
    const rm = el("button", "✕ Remove", "ghost");
    rm.type = "button";
    rm.onclick = () => { basket.splice(i, 1); renderBasket(); };
    row.append(txt, rm);
    return row;
  }));
  $("fireBasket").textContent = `🚀 EXECUTE BASKET (${basket.length})`;
  update();
}
$("addBasket").onclick = () => {
  if (basket.length >= MAX_BASKET) return;
  basket.push(snapshot()); renderBasket();
};
$("fireBasket").onclick = async () => {
  if (!(await review(basket, `⚠️ Confirm basket of ${basket.length}`))) return;
  await send({request_id: crypto.randomUUID(), ...target(), items: basket.map(strip)}, `Basket of ${basket.length}`);
};

// ---------- results tables ----------
function resultTable(rows, withQty = true) {
  const table = el("table");
  rows.forEach(r => {
    const tr = el("tr");
    tr.append(el("td", r.account), el("td", `${r.side} ${r.tradingsymbol}`), el("td", withQty ? "qty " + r.quantity : ""),
      el("td", String(r.state).toUpperCase(), r.state), el("td", r.message || (r.order_ids || []).join(", ")));
    table.append(tr);
  });
  return table;
}
const stamp = () => new Date().toLocaleTimeString("en-IN", {timeZone: "Asia/Kolkata"});

function logBatch(title, out) {
  if ($("log").querySelector("p.hint")) $("log").replaceChildren();
  const box = el("div");
  box.append(el("h2", `${stamp()} · ${title}`), resultTable(out.results));
  const check = el("button", "🔄 Check fill status", "ghost"), fills = el("table");
  check.type = "button";
  check.onclick = async () => {
    try {
      const ids = [...new Set(out.results.map(r => r.account))].join(",");
      const data = await api(`/api/status?tag=${out.tag}&ids=${ids}`);
      fills.replaceChildren(...(data.orders.length ? data.orders : [{account: "-", status: "NOT FOUND"}]).map(o => {
        const tr = el("tr");
        tr.append(el("td", o.account), el("td", o.tradingsymbol ? `${o.side} ${o.tradingsymbol}` : ""), el("td", o.status, o.status),
          el("td", o.quantity ? `filled ${o.filled}/${o.quantity}` : ""), el("td", o.message || ""));
        return tr;
      }));
    } catch (e) { $("error").textContent = e.message; }
  };
  box.append(check, fills);
  $("log").prepend(box);
}

function showResult(id, title, rows) {
  const box = $(id);
  box.replaceChildren(el("h3", `${stamp()} · ${title}`), resultTable(rows, false));
}

// ---------- shared table pieces ----------
function checkCell(set, key, onChange) {
  const td = el("td"), box = el("input");
  box.type = "checkbox"; box.checked = set.has(key);
  box.onchange = () => { box.checked ? set.add(key) : set.delete(key); onChange(); };
  td.append(box);
  return td;
}
function headerRow(set, keys, labels, onChange, rerender) {
  const tr = el("tr"), th = el("th"), box = el("input");
  box.type = "checkbox"; box.title = "Select all";
  box.checked = keys.length > 0 && keys.every(k => set.has(k));
  box.onchange = () => { keys.forEach(k => box.checked ? set.add(k) : set.delete(k)); rerender(); onChange(); };
  th.append(box); tr.append(th);
  labels.forEach(l => tr.append(el("th", l.replace(/^>/, ""), l.startsWith(">") ? "num" : "")));
  return tr;
}
const dialogOpen = () => $("confirm").open;

// ---------- ORDERS page ----------
const orderKey = o => `${o.account}|${o.order_id}`;
const pickedOrders = () => ordersData.filter(o => selOrders.has(orderKey(o)));

function syncOrderButtons() {
  const n = pickedOrders().length;
  $("ordersModify").disabled = $("ordersCancel").disabled = n === 0;
  $("ordersModify").textContent = n ? `✏️ Modify selected (${n})` : "✏️ Modify selected";
  $("ordersCancel").textContent = n ? `🛑 Cancel selected (${n})` : "🛑 Cancel selected";
}

function renderOrders() {
  const keep = new Set(ordersData.map(orderKey));
  [...selOrders].forEach(k => keep.has(k) || selOrders.delete(k));
  const table = $("ordersTable");
  if (!ordersData.length) { table.replaceChildren(el("caption", "No open orders from this website.", "empty")); syncOrderButtons(); return; }
  table.replaceChildren(headerRow(selOrders, ordersData.map(orderKey),
    ["Account", "Contract", "Side", "Type", "Product", ">Filled / Qty", ">Price", ">Trigger", "Status", "Time"], syncOrderButtons, renderOrders));
  ordersData.forEach(o => {
    const tr = el("tr");
    tr.append(checkCell(selOrders, orderKey(o), syncOrderButtons), el("td", o.account), el("td", o.tradingsymbol),
      el("td", o.side, o.side), el("td", o.order_type), el("td", o.product),
      el("td", `${o.filled} / ${o.quantity}`, "num"), el("td", o.price ? fmt(o.price) : "-", "num"),
      el("td", o.trigger_price ? fmt(o.trigger_price) : "-", "num"), el("td", o.status), el("td", String(o.time || "").slice(11)));
    table.append(tr);
  });
  syncOrderButtons();
}

async function loadOrders() {
  try {
    const d = await api("/api/orders");
    ordersData = d.orders;
    $("ordersInfo").textContent = d.problems.length ? "⚠️ " + d.problems.join(" · ") : `${d.orders.length} open · updated ${stamp()}`;
    const b = $("ordersBadge"); b.hidden = !d.orders.length; b.textContent = d.orders.length;
    renderOrders();
  } catch (e) { $("ordersInfo").textContent = e.message; }
}

const field = (label, input) => { const l = el("label", label); l.append(input); return l; };
const numberInput = placeholder => { const i = el("input"); i.type = "number"; i.min = "0"; i.step = "any"; i.placeholder = placeholder; return i; };
const refs = picked => picked.map(o => ({account: o.account, order_id: o.order_id}));

$("ordersModify").onclick = async () => {
  const picked = pickedOrders();
  const price = numberInput("unchanged"), trig = numberInput("unchanged"), lots = numberInput("unchanged");
  lots.step = "1";
  const list = el("p", picked.map(o => `${o.account} ${o.side} ${o.tradingsymbol} (${o.order_type})`).join("\n"), "hint");
  list.classList.add("pre");
  const ok = await ask(`✏️ Modify ${picked.length} order(s)`, [list,
    el("p", "Leave a box empty to keep that value. Price and trigger apply to every selected order, so pick orders of the same kind. New lots only works on orders with no fills yet.", "hint"),
    field("New price", price), field("New trigger price", trig), field("New lots (each order)", lots)], "MODIFY");
  if (!ok) return;
  try {
    const out = await api("/api/orders/modify", {items: refs(picked), price: price.value, trigger_price: trig.value, lots: lots.value ? Number(lots.value) : null});
    showResult("ordersResult", "Modify", out.results);
  } catch (e) { $("ordersResult").replaceChildren(el("p", e.message, "error")); }
  selOrders.clear(); loadOrders();
};

$("ordersCancel").onclick = async () => {
  const picked = pickedOrders();
  const ok = await ask(`🛑 Cancel ${picked.length} order(s)?`, [el("p", picked.map(o => `${o.account} · ${o.side} ${o.tradingsymbol} · ${o.order_type} ${o.quantity - o.filled} pending`).join("\n"), "summary pre")], "CANCEL ORDERS");
  if (!ok) return;
  try {
    const out = await api("/api/orders/cancel", {items: refs(picked)});
    showResult("ordersResult", "Cancel", out.results);
  } catch (e) { $("ordersResult").replaceChildren(el("p", e.message, "error")); }
  selOrders.clear(); loadOrders();
};
$("ordersRefresh").onclick = loadOrders;

// ---------- POSITIONS page ----------
const posKey = p => `${p.account}|${p.exchange}|${p.tradingsymbol}|${p.product}`;
const pickedPositions = () => positionsData.filter(p => selPos.has(posKey(p)));

function syncPositionButtons() {
  const n = pickedPositions().length;
  $("positionsExit").disabled = $("positionsConvert").disabled = n === 0;
  $("positionsExit").textContent = n ? `🚪 Exit selected (${n})` : "🚪 Exit selected";
}

// Lots to exit for a row: the box value, or null (= everything) when empty, full, or lot size unknown.
function exitLotsFor(p) {
  const raw = exitLots.get(posKey(p));
  if (!p.lots || raw === undefined || raw === "" || Number(raw) >= p.lots) return null;
  return Number(raw);
}

function renderPositions() {
  const keep = new Set(positionsData.map(posKey));
  [...selPos].forEach(k => keep.has(k) || selPos.delete(k));
  const table = $("positionsTable");
  if (!positionsData.length) { table.replaceChildren(el("caption", "No open positions from this website.", "empty")); syncPositionButtons(); return; }
  table.replaceChildren(headerRow(selPos, positionsData.map(posKey),
    ["Account", "Contract", "Product", "Side", ">Lots", ">Qty", ">Avg", ">LTP", ">P&L", ">Exit lots"], syncPositionButtons, renderPositions));
  positionsData.forEach(p => {
    const tr = el("tr"), long = p.quantity > 0;
    const exit = el("td", undefined, "num");
    if (p.lots) {
      const box = el("input"); box.type = "number"; box.min = "1"; box.max = String(p.lots); box.step = "1";
      box.placeholder = "all"; box.value = exitLots.get(posKey(p)) ?? "";
      box.oninput = () => exitLots.set(posKey(p), box.value);
      exit.append(box);
    } else exit.textContent = "all";
    tr.append(checkCell(selPos, posKey(p), syncPositionButtons), el("td", p.account), el("td", p.tradingsymbol), el("td", p.product),
      el("td", long ? "LONG" : "SHORT", long ? "long" : "short"), el("td", p.lots ?? "?", "num"), el("td", fmt(Math.abs(p.quantity), 0), "num"),
      el("td", fmt(p.average_price), "num"), el("td", fmt(p.last_price), "num"), el("td", fmt(p.pnl), "num " + (p.pnl >= 0 ? "up" : "down")), exit);
    table.append(tr);
  });
  syncPositionButtons();
}

async function loadPositions() {
  try {
    const d = await api("/api/positions");
    positionsData = d.positions;
    const total = d.positions.reduce((s, p) => s + p.pnl, 0);
    $("positionsInfo").textContent = (d.problems.length ? "⚠️ " + d.problems.join(" · ") + " · " : "") + `${d.positions.length} open · open P&L ${fmt(total)} · updated ${stamp()}`;
    const b = $("positionsBadge"); b.hidden = !d.positions.length; b.textContent = d.positions.length;
    renderPositions();
  } catch (e) { $("positionsInfo").textContent = e.message; }
}

$("positionsExit").onclick = async () => {
  const picked = pickedPositions();
  const lines = picked.map(p => {
    const n = exitLotsFor(p);
    return `${p.account} · ${p.quantity > 0 ? "SELL" : "BUY"} ${n === null ? "ALL " + fmt(Math.abs(p.quantity), 0) + " qty" : n + " of " + p.lots + " lot(s)"} · ${p.tradingsymbol} ${p.product}`;
  });
  const ok = await ask(`🚪 Exit ${picked.length} position(s)?`, [el("p", lines.join("\n"), "summary pre"), el("p", "Sent as protected MARKET orders.", "hint")], "EXIT NOW");
  if (!ok) return;
  try {
    const out = await api("/api/positions/exit", {request_id: crypto.randomUUID(),
      items: picked.map(p => ({account: p.account, exchange: p.exchange, tradingsymbol: p.tradingsymbol, product: p.product, lots: exitLotsFor(p)}))});
    if (out.results.every(r => r.state === "placed")) celebrate();
    showResult("positionsResult", "Exit", out.results);
  } catch (e) { $("positionsResult").replaceChildren(el("p", e.message, "error")); }
  selPos.clear(); exitLots.clear(); loadPositions();
};

$("positionsConvert").onclick = async () => {
  const picked = pickedPositions();
  const select = el("select");
  select.append(new Option("NRML (carry forward)", "NRML"), new Option("MIS (intraday)", "MIS"));
  const note = el("p", "", "hint");
  const refresh = () => { const n = picked.filter(p => p.product !== select.value).length; note.textContent = `${n} of ${picked.length} selected position(s) will change. The whole open quantity is converted. Zerodha decides which conversions are allowed and its message is shown if it refuses.`; };
  select.onchange = refresh; refresh();
  const ok = await ask("🔁 Change product", [field("Convert to", select), note], "CONVERT");
  if (!ok) return;
  const items = picked.filter(p => p.product !== select.value).map(p => ({account: p.account, exchange: p.exchange, tradingsymbol: p.tradingsymbol, product: p.product, new_product: select.value}));
  if (!items.length) { $("positionsResult").replaceChildren(el("p", "Nothing to convert: all selected are already " + select.value, "hint")); return; }
  try {
    const out = await api("/api/positions/convert", {items});
    showResult("positionsResult", "Change product", out.results);
  } catch (e) { $("positionsResult").replaceChildren(el("p", e.message, "error")); }
  selPos.clear(); loadPositions();
};
$("positionsRefresh").onclick = loadPositions;

setInterval(() => {
  if (document.hidden || dialogOpen() || $("app").hidden) return;
  const v = currentView();
  if (v === "orders") loadOrders(); else if (v === "positions") loadPositions();
}, 15000);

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
addEventListener("hashchange", route);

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

loadAccounts().catch(() => show(false));
