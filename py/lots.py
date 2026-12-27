"""What the shares and ETFs really cost: every purchase kept as its own lot in data/share_lots.json.

A broker that receives shares by transfer shows the price of the transfer day as their cost. Tax goes by the original
purchase, first in first out. Brokerage, exchange charges and stamp duty are part of the cost; securities transaction tax is not.
Shares and equity ETFs bought up to 31 Jan 2018 may use that day's highest price as cost, but not more than the sale value."""
from datetime import date

import engine

FILE = "share_lots.json"
GRANDFATHER = "2018-01-31"


def load():
    return engine.load_json(engine.DATA / FILE, {}) or {}


def _long(bought, sold):
    """Held for more than 12 months."""
    y, m, d = map(int, bought.split("-"))
    try:
        year_on = date(y + 1, m, d)
    except ValueError:                                # 29 February
        year_on = date(y + 1, 3, 1)
    return date.fromisoformat(sold) > year_on


def _cost(lot, qty):
    return lot["price"] * qty + lot["charges"] * qty / lot["qty0"]


def sell(share, lots, qty, price, when):
    """Take qty out of lots (changed in place), oldest first. Units whose purchase is not known are counted apart."""
    out = {"date": when, "qty": qty, "price": price, "value": round(qty * price, 2), "long": 0.0, "short": 0.0, "cost": 0.0,
           "unknown": 0.0, "uplift": 0.0, "used": []}
    left = qty
    while left > 1e-6 and lots:
        l = lots[0]
        u = min(left, l["qty"])
        cost = _cost(l, u)
        tax_cost = cost
        if share.get("price_2018") and l["date"] <= GRANDFATHER:
            tax_cost = max(cost, min(share["price_2018"] * u, price * u))
        kind = "long" if _long(l["date"], when) else "short"
        out[kind] += price * u - tax_cost
        out["cost"] += cost
        out["uplift"] += tax_cost - cost
        out["used"].append({"date": l["date"], "qty": round(u, 4), "price": l["price"], "gain": round(price * u - tax_cost, 2), "kind": kind})
        l["qty"] -= u
        left -= u
        if l["qty"] < 1e-6:
            lots.pop(0)
    out["unknown"] = round(max(left, 0.0), 4)
    return {**out, **{k: round(out[k], 2) for k in ("long", "short", "cost", "uplift")}}


def _open(hid, share):
    """Lots still held after the recorded sales, and the result of each of those sales. First in first out goes by the day
    the shares came into the demat account ("in"), then by purchase."""
    lots = [{**l, "qty0": l["qty"]} for l in sorted(share["lots"], key=lambda l: (l.get("in", ""), l["date"]))]
    done = [sell(share, lots, s["qty"], s["price"], s["date"]) for s in sorted(share.get("sales", []), key=lambda s: s["date"])]
    return lots, done


def report(today=None):
    D = load()
    if not D.get("shares"):
        return {"rows": [], "sales": []}
    now = (today or date.today()).isoformat()
    byid = {h["id"]: h for h in engine.load_holdings()["holdings"]}
    rows, sales = [], []
    for hid, sh in D["shares"].items():
        lots, done = _open(hid, sh)
        sales += [{"id": hid, "name": sh["name"], **s} for s in done]
        qty = sum(l["qty"] for l in lots)
        more = sum(m["qty"] for m in sh.get("unknown", []))
        h = byid.get(hid) or {}
        price = float(h["value"]) / (qty + more) if h.get("value") and h.get("status") != "closed" and qty + more else None
        cost = sum(_cost(l, l["qty"]) for l in lots)
        rows.append({"id": hid, "name": sh["name"], "qty": round(qty, 4), "unknown": more, "unknown_rows": sh.get("unknown", []),
                     "cost": round(cost, 2), "average": round(cost / qty, 2) if qty else None, "price": round(price, 2) if price else None,
                     "as_of": h.get("value_date"), "value": round(price * qty, 2) if price else None,
                     "gain": round(price * qty - cost, 2) if price and qty else None, "note": sh.get("note", ""),
                     "short_qty": round(sum(l["qty"] for l in lots if not _long(l["date"], now)), 4),
                     "price_2018": sh.get("price_2018"),
                     "lots": [{"date": l["date"], "qty": round(l["qty"], 4), "price": l["price"], "charges": round(l["charges"] * l["qty"] / l["qty0"], 2),
                               "kind": l.get("kind", ""), "account": l.get("account", "")} for l in lots]})
    for sh in D.get("sold_elsewhere", []):            # bought and sold in another account
        sales += [{"id": "", "name": sh["name"], "account": sh["account"], **s} for s in _open("", sh)[1]]
    rows.sort(key=lambda r: -(r["value"] or 0))
    held = [r for r in rows if r["gain"] is not None]
    return {"rows": [r for r in rows if r["qty"] or r["unknown"]], "sales": sorted(sales, key=lambda s: s["date"]), "pending": D.get("pending_sales", []),
            "read": D.get("read"), "source": D.get("source", ""),
            "cost": round(sum(r["cost"] for r in held), 2), "value": round(sum(r["value"] for r in held), 2),
            "gain": round(sum(r["gain"] for r in held), 2)}


def what_if(hid, qty, price, when=None):
    """The gain if qty were sold at price on a day. Nothing is saved."""
    sh = load().get("shares", {}).get(hid)
    if not sh:
        raise ValueError("That share is not in the list.")
    try:
        qty, price = float(str(qty).replace(",", "")), float(str(price).replace(",", ""))
        when = date.fromisoformat(when).isoformat() if when else date.today().isoformat()
    except ValueError:
        raise ValueError("Enter the number of shares, the price and the date.")
    if not (0 < qty < 1e9 and 0 < price < 1e9):
        raise ValueError("Enter a number of shares and a price above zero.")
    lots, _ = _open(hid, sh)
    have = sum(l["qty"] for l in lots) + sum(m["qty"] for m in sh.get("unknown", []))
    if qty > have + 1e-6:
        raise ValueError(f"You hold {have:g}.")
    return sell(sh, lots, qty, price, when)
