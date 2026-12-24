"""Pure order validation and sizing (no Workers imports, so it is unit-testable)."""
import re
from decimal import Decimal, InvalidOperation

from accounts_config import ACCOUNTS, MAX_LOTS

ORDER_TYPES = ("MARKET", "LIMIT", "SL", "SL-M")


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
    if order.get("autoslice") is True:  # opt-in only: Zerodha rejects it on small quantities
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
