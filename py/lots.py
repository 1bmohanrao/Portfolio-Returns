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


# ---------------------------------------------------------------- bonds: data/bond_lots.json
def load_bonds():
    return (engine.load_json(engine.DATA / "bond_lots.json", {}) or {}).get("bonds", {})


def _repaid(h, b, hist, today):
    """The principal repayments that have really come: all up to the closing day, or for a running bond those with a credit near the date."""
    if h.get("status") == "closed":
        return list(b["principal"])
    got = [date.fromisoformat(r["date"]) for r in hist if r["holding_id"] == h["id"] and float(r["principal"] or 0)]
    return [x for x in b["principal"] if x[0] <= today and any(abs((g - date.fromisoformat(x[0])).days) <= 15 for g in got)]


def bond_gains(h, a, b, today=None):
    """Gain on the principal repaid from a to b (ISO dates), one line for long term and one for short term. None when the purchase is not on file.
    Cost is the price without the accrued interest. A part repayment carries the same part of every purchase."""
    rec = load_bonds().get(h["id"])
    if not rec:
        return None
    face = sum(x[1] for x in rec["principal"])
    listed = rec.get("listed") or (h.get("isin") or rec.get("isin") or "").startswith("INE")
    out = {}
    for when, amt in _repaid(h, rec, engine.load_history(), today or date.today().isoformat()):
        if not a <= when <= b:
            continue
        whole = sum(l["price_paid"] for l in rec["lots"])
        units = sum(l.get("units") or 0 for l in rec["lots"])
        for l in rec["lots"]:
            part = l["units"] / units if units else l["price_paid"] / whole
            long = not l["date"] or (listed and _long(l["date"], when))
            g = out.setdefault("LTCG 12.5%" if long else "slab rate", {"date": when, "cost": 0.0, "proceeds": 0.0, "n": set()})
            g["cost"] += l["price_paid"] * amt / face
            g["proceeds"] += amt * part
            g["date"] = max(g["date"], when); g["n"].add(when)
    res = []
    for kind, g in out.items():
        note = [f"{len(g['n'])} part repayments in the year"] if len(g["n"]) > 1 else []
        if rec.get("cost_from"):
            note.append("cost taken as face value")
        elif rec.get("accrued_estimated"):
            note.append("accrued interest in the price is worked out, not shown by the site")
        res.append({"name": h["name"], "date": g["date"], "cost": round(g["cost"], 2), "proceeds": round(g["proceeds"], 2),
                    "gain": round(g["proceeds"] - g["cost"], 2), "kind": kind, **({"note": "; ".join(note).capitalize() + "."} if note else {})})
    return res


def bond_report(today=None):
    """Every bond and SDI with its purchases and repayment dates, running ones first by the next repayment."""
    today = today or date.today().isoformat()
    B, hist, rows, lacking = load_bonds(), engine.load_history(), [], []
    for h in engine.load_holdings()["holdings"]:
        if h["category"] not in ("bond", "ptc", "taxfree"):
            continue
        b = B.get(h["id"])
        if not b:
            lacking.append({"name": h["name"], "platform": h.get("platform") or "", "invested": h.get("invested")})
            continue
        done = [x[0] for x in _repaid(h, b, hist, today)]
        nxt = None if h.get("status") == "closed" else next((x[0] for x in b["principal"] if x[0] not in done and x[0] > today), None)
        cost, face = sum(l["price_paid"] for l in b["lots"]), sum(x[1] for x in b["principal"])
        rows.append({"id": h["id"], "name": h["name"], "category": h["category"], "platform": b["platform"], "isin": b.get("isin") or h.get("isin"),
                     "closed": h.get("closed_on") if h.get("status") == "closed" else None, "lots": b["lots"],
                     "cost": round(cost, 2), "accrued": round(sum(l["accrued"] for l in b["lots"]), 2), "face": round(face, 2),
                     "gain": round(face - cost, 2), "next": nxt, "note": b.get("note"), "cost_from": b.get("cost_from"),
                     "estimated": bool(b.get("accrued_estimated")), "principal": [[x[0], x[1], x[0] in done] for x in b["principal"]]})
    rows.sort(key=lambda r: (bool(r["closed"]), r["next"] or "9999", r["name"]))
    return {"rows": rows, "lacking": lacking}
