"""Pure order validation and sizing (no Workers imports, so it is unit-testable)."""
import re
from decimal import Decimal, InvalidOperation

from accounts_config import ACCOUNTS, AUTOSLICE_MIN_QTY, MAX_LOTS

ORDER_TYPES = ("MARKET", "LIMIT", "SL", "SL-M")
MAX_BASKET = 8
TAG_PREFIX = "MT"  # every order this app sends carries a tag starting with this
OPEN_STATUSES = ("OPEN", "TRIGGER PENDING", "AMO REQ RECEIVED", "VALIDATION PENDING", "PUT ORDER REQ RECEIVED",
                 "OPEN PENDING", "MODIFY VALIDATION PENDING", "MODIFY PENDING")


class BadRequest(Exception):
    pass


def account(account_id, role=None):
    for a in ACCOUNTS:
        if a["id"] == account_id and (role is None or a["role"] == role):
            return a
    raise BadRequest(f"Unknown {role or ''} account: {account_id}")


def _lots(value, label):
    if type(value) is not int or not 1 <= value <= MAX_LOTS:
        raise BadRequest(f"{label} lots must be a whole number from 1 to {MAX_LOTS}")
    return value


def _price(value, tick, label):
    try:
        price = Decimal(str(value))
        step = Decimal(str(tick or "0.05"))
        if not price.is_finite() or price <= 0 or (step > 0 and price % step != 0):
            raise BadRequest(f"{label} must be above 0 and a multiple of tick size {step}")
    except InvalidOperation:
        raise BadRequest(f"{label} is not a valid number")
    return format(price, "f")


def parse(body):
    """Validate everything that does not need the instrument list."""
    if not isinstance(body, dict):
        raise BadRequest("Invalid request")
    request_id = str(body.get("request_id", ""))
    if not re.fullmatch(r"[A-Za-z0-9-]{16,64}", request_id):
        raise BadRequest("Invalid request id")
    symbol = str(body.get("tradingsymbol", "")).strip().upper()
    if not re.fullmatch(r"[A-Z0-9&-]{3,40}", symbol):
        raise BadRequest("Pick a contract")
    for field, allowed in (("exchange", ("NFO", "BFO", "MCX")), ("side", ("BUY", "SELL")),
                           ("order_type", ORDER_TYPES), ("product", ("NRML", "MIS")),
                           ("validity", ("DAY", "IOC"))):
        if body.get(field) not in allowed:
            raise BadRequest(f"Invalid {field}")

    if body.get("autoslice", False) not in (True, False):
        raise BadRequest("Invalid autoslice")
    children = body.get("child_ids")
    if not isinstance(children, list) or len(set(map(str, children))) != len(children):
        raise BadRequest("Invalid child account list")
    account(body.get("parent_id"), "parent")
    legs = [(body["parent_id"], _lots(body.get("parent_lots"), "Parent"))]
    if children:
        child_lots = _lots(body.get("child_lots"), "Child")
        for cid in children:
            account(cid, "child")
            legs.append((cid, child_lots))
    return {**body, "request_id": request_id, "tradingsymbol": symbol, "legs": legs}


def build_form(order, instrument, lots, tag):
    """Kite quantity = lots x lot_size. (MCX lot_size is 1 in Kite, so quantity is the lot count.)"""
    lot_size = int(instrument["lot_size"])
    if lot_size <= 0:
        raise BadRequest("Bad lot size in instrument list")
    kind, tick = order["order_type"], instrument.get("tick_size")
    form = {
        "exchange": order["exchange"], "tradingsymbol": order["tradingsymbol"],
        "transaction_type": order["side"], "order_type": kind, "product": order["product"],
        "validity": order["validity"], "quantity": lots * lot_size, "tag": tag,
    }
    if order.get("autoslice") is True and form["quantity"] >= AUTOSLICE_MIN_QTY:  # opt-in, big orders only
        form["autoslice"] = "true"
    if kind in ("LIMIT", "SL"):
        form["price"] = _price(order.get("price"), tick, "Price")
    if kind in ("SL", "SL-M"):
        form["trigger_price"] = _price(order.get("trigger_price"), tick, "Trigger price")
    if kind in ("MARKET", "SL-M"):
        form["market_protection"] = -1  # unprotected market orders are rejected
    return form


def read_result(data):
    """With autoslice, data may be a list mixing order ids and errors."""
    rows = data if isinstance(data, list) else [data]
    ids = [r["order_id"] for r in rows if r.get("order_id")]
    errors = [str((r.get("error") or {}).get("message", "slice failed")) for r in rows if not r.get("order_id")]
    state = "placed" if not errors else ("partial" if ids else "failed")
    return state, ids, "; ".join(errors)


# ---------- basket, order book, positions ----------
def ledger_key(exchange, symbol, product):
    return f"{exchange}:{symbol}:{product}"


def is_ours(order):
    tag = order.get("tag") or next(iter(order.get("tags") or []), "") or ""
    return str(tag).startswith(TAG_PREFIX)


def parse_basket(body):
    """One order (old format) or {"items": [...]} sharing request_id, parent_id and child_ids."""
    if not isinstance(body, dict):
        raise BadRequest("Invalid request")
    items = body.get("items")
    if items is None:
        return [parse(body)]
    if not isinstance(items, list) or not 1 <= len(items) <= MAX_BASKET or not all(isinstance(i, dict) for i in items):
        raise BadRequest(f"A basket holds 1 to {MAX_BASKET} orders")
    shared = {k: body.get(k) for k in ("request_id", "parent_id", "child_ids")}
    return [parse({**item, **shared}) for item in items]


def _items(body, limit=60):
    items = body.get("items") if isinstance(body, dict) else None
    if not isinstance(items, list) or not 1 <= len(items) <= limit or not all(isinstance(i, dict) for i in items):
        raise BadRequest("Select at least one row")
    return items


def _request_id(body):
    request_id = str(body.get("request_id", ""))
    if not re.fullmatch(r"[A-Za-z0-9-]{16,64}", request_id):
        raise BadRequest("Invalid request id")
    return request_id


def _order_id(value):
    value = str(value)
    if not re.fullmatch(r"[0-9]{1,25}", value):
        raise BadRequest("Invalid order id")
    return value


def parse_targets(body):
    seen, out = set(), []
    for item in _items(body):
        pair = (account(item.get("account"))["id"], _order_id(item.get("order_id")))
        if pair not in seen:
            seen.add(pair)
            out.append(pair)
    return out


def parse_modify(body):
    targets = parse_targets(body)

    def text(name):
        value = body.get(name)
        return None if value in (None, "") else str(value)

    lots = body.get("lots")
    if lots not in (None, ""):
        lots = _lots(lots, "New")
    return targets, {"price": text("price"), "trigger_price": text("trigger_price"), "lots": lots or None}


def modify_form(order, changes, instrument):
    kind, tick = order["order_type"], (instrument or {}).get("tick_size")
    label = f"{order['tradingsymbol']} ({order['order_id']})"
    form = {}
    if changes["price"] is not None:
        if kind not in ("LIMIT", "SL"):
            raise BadRequest(f"{label} is a {kind} order, it has no price to change")
        form["price"] = _price(changes["price"], tick, "Price")
    if changes["trigger_price"] is not None:
        if kind not in ("SL", "SL-M"):
            raise BadRequest(f"{label} is a {kind} order, it has no trigger price")
        form["trigger_price"] = _price(changes["trigger_price"], tick, "Trigger price")
    if changes["lots"] is not None:
        if int(order.get("filled_quantity") or 0) > 0:
            raise BadRequest(f"{label} is partly filled. Change its price instead, or cancel it")
        form["quantity"] = changes["lots"] * int(instrument["lot_size"])
    if not form:
        raise BadRequest("Nothing to change: fill in at least one box")
    return {"order_type": kind, **form}


def _position_ref(item):
    exchange, symbol, product = item.get("exchange"), str(item.get("tradingsymbol", "")), item.get("product")
    if exchange not in ("NFO", "BFO", "MCX") or product not in ("NRML", "MIS") or not re.fullmatch(r"[A-Z0-9&-]{3,40}", symbol):
        raise BadRequest("Invalid position")
    return {"account": account(item.get("account"))["id"], "exchange": exchange, "tradingsymbol": symbol, "product": product}


def parse_exits(body):
    items = []
    for item in _items(body):
        lots = item.get("lots")
        if lots is not None and (type(lots) is not int or lots < 1):
            raise BadRequest("Exit lots must be a whole number, 1 or more")
        items.append({**_position_ref(item), "lots": lots})
    return {"request_id": _request_id(body), "items": items}


def parse_converts(body):
    items = []
    for item in _items(body):
        ref = _position_ref(item)
        if item.get("new_product") not in ("NRML", "MIS") or item["new_product"] == ref["product"]:
            raise BadRequest(f"{ref['tradingsymbol']} is already {ref['product']}")
        items.append({**ref, "new_product": item["new_product"]})
    return items


def exit_form(position, quantity, tag):
    """Close (part of) a website position with a protected market order on the opposite side."""
    return {"exchange": position["exchange"], "tradingsymbol": position["tradingsymbol"],
            "transaction_type": "SELL" if position["quantity"] > 0 else "BUY", "order_type": "MARKET",
            "product": position["product"], "validity": "DAY", "quantity": quantity, "tag": tag,
            "market_protection": -1}


def read_done(data):
    """Modify and cancel replies: {"order_id": ...}; a convert reply is just true."""
    ids = [str(data["order_id"])] if isinstance(data, dict) and data.get("order_id") else []
    return "done", ids, ""
