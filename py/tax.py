"""Tax summary of investment income for one financial year, split the way the income-tax return asks for it.

This gives the figures; it does not compute the tax payable (that depends on your other income and regime).
Rules used (check with your CA before filing):
  * Interest on bonds / NCDs / PTCs / SDIs and invoice-discounting returns: "income from other sources",
    taxed at your slab rate. Platforms deduct 10% TDS; the TDS is a credit against your tax (see Form 26AS / AIS).
  * Tax-free bonds (NHAI, PFC, IRFC, HUDCO, IIFCL ...): interest exempt; shown under exempt income.
  * Dividends on shares (every dividend credit in the bank, including companies not in the portfolio list): slab rate; 10% TDS only above ₹10,000 a year from one company.
  * REIT / InvIT distributions: each payout is a mix. Interest and rent: slab rate (10% TDS). Dividend: exempt
    (FY 2025-26: only where the SPV did not opt for the 22% regime; from 1 Apr 2026 exempt either way per the
    Taxation and Other Laws (Amendment) Act 2026). Repayment of SPV debt / capital: not taxed while the total such
    receipts stay below what you paid for the units; any excess is taxed as other income. The exact split of each
    payout is in the trust's notice and in the annual tax statement it sends you; enter it on the Tax page.
  * Bonds repaid / sold: gain = principal received minus cost. Listed bond held over 12 months: LTCG at 12.5%
    without indexation; otherwise (and always for unlisted debentures) at slab rate.
  * Mutual funds and shares sold: not tracked here; use the capital-gains statement from 360 ONE / Zerodha.
"""
from datetime import date

import engine

REIT_SPLIT_KEYS = ["interest", "dividend_exempt", "dividend_taxable", "rent", "repayment", "other"]


def fy_bounds(fy):
    y = int(fy[:4])
    return date(y, 4, 1), date(y + 1, 3, 31)


def current_fy(today=None):
    t = today or date.today()
    y = t.year if t.month >= 4 else t.year - 1
    return f"{y}-{str(y + 1)[2:]}"


def _credits(a, b):
    """Every investment credit in the period: from the statements kept in the app, plus history.csv."""
    seen, out = set(), []
    texts = engine.statement_texts()
    if texts:
        r = engine.reconcile(texts)
        if "error" not in r:
            for x in r["rows"]:
                if x.get("got"):
                    out.append((x["got_date"], x["hid"], float(x["got"]), float(x["principal"] or 0) if x["status"] == "received" else 0.0, x["narration"]))
            for x in r["extra"]:
                out.append((x["date"], x.get("hid"), float(x["amount"]), 0.0, x["narration"]))
            for d in r["distributions"]:
                for c in d["credits"]:
                    out.append((c["date"], d["hid"], float(c["amount"]), 0.0, c["narration"]))
            # dividends from companies not in the portfolio list (or held by the other owner / sold since)
            # (scanned after the matched credits, so a credit already placed is counted once)
            for t in texts:
                for x in engine.parse_statement(t)[0]:
                    if x["type"] != "CR":
                        continue
                    payer = dividend_payer(x["narration"])
                    if payer:
                        out.append((x["date"].isoformat(), "div:" + payer, float(x["amount"]), 0.0, x["narration"]))
                    elif "ACH" in x["narration"].upper() and any(w in x["narration"].upper() for w in BOND_ISSUERS):
                        nm = next(w for w in BOND_ISSUERS if w in x["narration"].upper())
                        out.append((x["date"].isoformat(), "int:" + nm.title(), float(x["amount"]), 0.0, x["narration"]))
    for r in engine.load_history():
        if r["source"].startswith("platform schedule"):
            continue
        out.append((r["date"], r["holding_id"], float(r["amount"] or 0), float(r["principal"] or 0), r["narration"]))
    res, idx = [], {}
    for dt, hid, amt, pr, narr in out:
        if not hid or not (a.isoformat() <= dt <= b.isoformat()):
            continue
        k = (dt, f"{amt:.2f}")
        if k in idx:                       # same credit from two sources: keep the principal if either knows it
            c = idx[k]
            c["principal"] = max(c["principal"], pr)
            if c["hid"].startswith(("div:", "int:")) and not hid.startswith(("div:", "int:")):
                c["hid"] = hid
            continue
        idx[k] = {"date": dt, "hid": hid, "amount": amt, "principal": pr, "narration": narr}
        res.append(idx[k])
    return res


def _fill_principal(cr, byid, hist):
    """Principal inside credits where the records don't say: a bond's maturity payment is principal + the usual
    coupon; a PTC instalment is split like that PTC's recorded instalments."""
    import statistics
    by = {}
    for c in cr:
        by.setdefault(c["hid"], []).append(c)
    for hid, cs in by.items():
        h = byid.get(hid)
        if not h:
            continue
        if h["category"] == "ptc" or h.get("amortising"):
            rec = [r for r in hist if r["holding_id"] == hid and float(r["principal"] or 0) > 0]
            ratio = (sum(float(r["principal"]) for r in rec) / sum(float(r["amount"]) for r in rec)) if rec else None
            for c in cs:
                if not c["principal"] and ratio:
                    c["principal"] = round(c["amount"] * ratio, 2)
        elif h["category"] in ("bond", "fd"):
            small = [c["amount"] for c in cs if not c["principal"]]
            if len(small) < 1:
                continue
            med = statistics.median(small)
            face = float(h.get("face") or h.get("invested") or 0)
            for c in cs:
                big = c["amount"] > 5 * med if len(small) > 1 else (face and c["amount"] > 0.5 * face)
                if not c["principal"] and big:
                    coupon = med if len(small) > 1 else (face * float(h.get("coupon") or 0) / 12)
                    c["principal"] = round(max(c["amount"] - coupon, 0), 2)


import re

# public-sector bond issuers that pay interest by ACH (these credits are interest, not dividends)
BOND_ISSUERS = ("BANK FOR AG", "NABARD", "RURAL ELECTRI", "INDIAN RAILWAY FIN", "NATIONAL HIGHWAYS", "HUDCO",
                "HOUSING AND URBAN", "POWER FINANCE", "INDIA INFRASTRUCTURE", "IREDA", "SIDBI", "EXIM")


def dividend_payer(narr):
    """Company name if a bank credit looks like a dividend (ACH/NACH credits, 'DIV' in the text), else None."""
    u = (narr or "").upper()
    if any(w in u for w in ("ESCROW", "TRUST", "NEFT", "IMPS", "RTGS", "UPI/", "SALARY", "REFUND")):
        return None
    m = re.search(r"(?:ACH/|ACHCR\s+(?:SBIN\w*\s+)?)([A-Z][A-Z0-9 .&-]{2,40})", u)
    if not m:
        return None
    if any(w in u for w in BOND_ISSUERS):
        return None
    name = re.split(r"/|\d{5,}", m.group(1))[0]
    name = re.split(r"LTD|LIMITED|INTDIV|-INT|INT DIV|IDV|DIVIDEND|DIV\b|FINAL|\s+INT\d|\d{2}-\d{2}", name)[0]
    return name.strip(" .-").title() or None


def _sanity(g, h, a, b, hist):
    """Make the interest figure believable where the bank records can't separate interest from principal.
    Returns a note for the row, or None when the figure comes straight from the records."""
    c = float(h.get("coupon") or 0)
    start = max(a, date.fromisoformat((h.get("buys") or [[h.get("purchase_date") or a.isoformat()]])[0][0]))
    end_s = h.get("closed_on") or (h.get("maturity") if h.get("status") == "closed" else None)
    end = min(b, date.today(), date.fromisoformat(end_s)) if end_s else min(b, date.today())
    t = max((end - start).days, 0) / 365
    net = 1 - engine.TDS if h.get("tds", True) else 1
    if c and (h.get("amortising") or h["category"] == "ptc"):
        # interest on a shrinking balance: I = c·t·(2·O_end + R) / (2 + c·t), O_end = owed at the end of the period
        later = sum(float(r["principal"] or 0) for r in hist if r["holding_id"] == h["id"] and r["date"] > end.isoformat())
        o_end = float(h.get("face") or 0) + later
        est = c * t * (2 * o_end + g["received"]) / (2 + c * t) * net
        if abs(g["income"] - est) > 0.25 * est:
            g["income"] = round(est, 2)
            return "estimated from the coupon and the amount still owed (records don't split interest and principal)"
        return None
    if c:
        base = float(h.get("face") or h.get("invested") or 0)
        cap = base * c * t * net * 1.15
        if base and g["income"] > cap:
            g["income"] = round(base * c * t * net, 2)
            return "estimated from the coupon (a principal repayment is mixed into the credits)"
        return None
    if h.get("status") == "closed" and g["received"] > 0:
        return "principal and interest are mixed in these credits: confirm the interest with AIS or the platform's tax statement"
    return None


def report(fy=None, owner="You"):
    fy = fy or current_fy()
    a, b = fy_bounds(fy)
    S = engine.settings()
    splits = S.get("reit_splits", {})
    H = engine.load_holdings()["holdings"]
    byid = {h["id"]: h for h in H}
    cr = _credits(a, b)
    lines = {"interest": [], "exempt": [], "dividend": [], "reit": [], "gains": []}

    # altGraaf credits recorded without a deal id: tie each to the deal it repays (amount = expected repayment)
    inv = [h for h in H if h["category"] == "invoice"]
    for c in cr:
        if c["hid"] == "altgraaf":
            m = next((h for h in inv if h.get("expected_net") and abs(float(h["expected_net"]) - c["amount"]) < 1.5), None)
            if m:
                c["hid"] = m["id"]

    _fill_principal(cr, byid, engine.load_history())
    agg = {}
    for c in cr:
        if c["hid"].startswith(("div:", "int:")):
            if owner != "You":          # credits in your bank account are yours
                continue
            isdiv = c["hid"].startswith("div:")
            h = {"id": c["hid"], "name": c["hid"][4:] + (" (dividend" if isdiv else " (bond interest") + ", not in portfolio list)",
                 "category": "stock" if isdiv else "bond", "platform": "", "owner": "You", "tds": False}
        else:
            h = byid.get(c["hid"])
        if not h or (h.get("owner") or "You") != owner or engine.fd_compounds(h):
            continue
        cat = h["category"]
        if cat in ("bond", "ptc", "fd"):
            inc = max(c["amount"] - c["principal"], 0.0)
            tds = inc / (1 - engine.TDS) * engine.TDS if h.get("tds", True) else 0.0
            key = ("interest", h["id"])
        elif cat == "invoice":
            prin = float(h.get("invested") or 0) if c["amount"] >= 0.9 * float(h.get("invested") or 0) else 0.0
            inc = max(c["amount"] - prin, 0.0)
            tds = inc / (1 - engine.TDS) * engine.TDS
            key = ("interest", h["id"])
        elif cat == "taxfree":
            inc, tds, key = c["amount"], 0.0, ("exempt", h["id"])
        elif cat in ("stock", "etf"):
            inc, tds, key = c["amount"], 0.0, ("dividend", h["id"])
        elif cat in ("reit", "invit"):
            inc, tds, key = c["amount"], 0.0, ("reit", h["id"])
        else:
            continue
        g = agg.setdefault(key, {"id": h["id"], "name": h["name"], "category": cat, "platform": h.get("platform"),
                                 "received": 0.0, "income": 0.0, "tds": 0.0, "n": 0})
        g["received"] += c["amount"]; g["income"] += inc; g["tds"] += tds; g["n"] += 1

    hist = engine.load_history()
    for (kind, hid), g in agg.items():
        h = byid.get(hid)
        if kind == "interest" and h and h["category"] in ("bond", "ptc"):
            g["check"] = _sanity(g, h, a, b, hist)
            if g["check"] and h.get("tds", True):
                g["tds"] = g["income"] / (1 - engine.TDS) * engine.TDS
        if kind == "interest":
            g["income"] += g["tds"]            # taxable interest is the amount before TDS
            g["confirm"] = bool(g.get("check") and "mixed" in g["check"])   # left out of the totals until confirmed
        if kind == "dividend" and g["income"] > 0:
            # TDS is deducted only when one company pays more than ₹10,000 in the year; the credit is then 90% of it
            gross = g["income"] / 0.9
            if gross > 10000:
                g["tds"] = gross - g["income"]; g["income"] = gross
        if kind == "reit":
            sp = splits.get(g["id"])
            g["split_known"] = bool(sp)
            sp = sp or {"interest": 100}
            tot = sum(float(sp.get(k) or 0) for k in REIT_SPLIT_KEYS) or 100
            parts = {k: g["received"] * float(sp.get(k) or 0) / tot for k in REIT_SPLIT_KEYS}
            taxable_part = parts["interest"] + parts["rent"]
            # TDS 10% on interest and rent: the bank credit is 90% of the gross for those parts
            g["tds"] = taxable_part / 0.9 * 0.1
            parts["interest"] /= 0.9; parts["rent"] /= 0.9
            g["parts"] = {k: round(v, 2) for k, v in parts.items()}
            g["split"] = sp
        for k in ("received", "income", "tds"):
            g[k] = round(g[k], 2)
        lines[kind].append(g)

    # deposits that add interest until maturity: the interest is income each year, though nothing reaches the bank yet
    for h in H:
        if not engine.fd_compounds(h) or (h.get("owner") or "You") != owner:
            continue
        end = min([b, date.today()] + [date.fromisoformat(x) for x in (h.get("closed_on"), h.get("maturity")) if x])
        begin = max(a, date.fromisoformat(h["purchase_date"]))
        if end <= begin:
            continue
        gross = {**h, "tds": False}
        inc = engine.fd_value(gross, end) - engine.fd_value(gross, begin)
        lines["interest"].append({"id": h["id"], "name": h["name"], "category": "fd", "platform": h.get("platform"),
                                  "received": 0.0, "income": round(inc, 2), "n": 0, "confirm": False,
                                  "tds": round(inc * engine.TDS, 2) if h.get("tds", True) else 0.0,
                                  "check": "interest added to the deposit so far this year, not paid out; compare with AIS"})

    # bonds and deals repaid / sold in the year: gain or loss against cost
    for h in H:
        if (h.get("owner") or "You") != owner or h["category"] not in ("bond", "ptc", "taxfree"):
            continue
        end = h.get("closed_on") or (h.get("maturity") if h.get("status") == "closed" else None)
        if not end or not (a.isoformat() <= end <= b.isoformat()):
            continue
        buys = h.get("buys") or ([[h["purchase_date"], h["invested"]]] if h.get("purchase_date") and h.get("invested") else [])
        if not buys:
            lines["gains"].append({"name": h["name"], "date": end, "cost": None, "proceeds": None, "gain": None,
                                   "kind": "cost not recorded", "note": "Add the purchase date and amount in ② My portfolio."})
            continue
        cost = sum(float(x[1]) for x in buys)
        prin = float(h.get("face_original") or h.get("face") or 0) if h["category"] != "ptc" else cost
        held = (date.fromisoformat(end) - date.fromisoformat(min(x[0] for x in buys))).days
        listed = (h.get("isin") or "").startswith("INE")
        kind = "LTCG 12.5%" if listed and held > 365 else "slab rate"
        lines["gains"].append({"name": h["name"], "date": end, "cost": round(cost, 2), "proceeds": round(prin, 2),
                               "gain": round(prin - cost, 2), "kind": kind, "days": held})

    for k in lines:
        lines[k].sort(key=lambda g: -(g.get("income") or g.get("received") or g.get("gain") or 0))
    reit_parts = {k: round(sum(g["parts"][k] for g in lines["reit"]), 2) for k in REIT_SPLIT_KEYS}
    ok_int = [g for g in lines["interest"] if not g.get("confirm")]
    slab = (sum(g["income"] for g in ok_int) + sum(g["income"] for g in lines["dividend"])
            + reit_parts["interest"] + reit_parts["rent"] + reit_parts["dividend_taxable"] + reit_parts["other"]
            + sum(g["gain"] for g in lines["gains"] if g.get("gain") and g["kind"] == "slab rate"))
    summary = {
        "slab_income": round(slab, 2),
        "interest": round(sum(g["income"] for g in ok_int), 2),
        "to_confirm": round(sum(g["received"] for g in lines["interest"] if g.get("confirm")), 2),
        "dividends": round(sum(g["income"] for g in lines["dividend"]), 2),
        "reit_taxable": round(reit_parts["interest"] + reit_parts["rent"] + reit_parts["dividend_taxable"] + reit_parts["other"], 2),
        "exempt": round(sum(g["income"] for g in lines["exempt"]) + reit_parts["dividend_exempt"], 2),
        "reit_repayment": reit_parts["repayment"],
        "ltcg": round(sum(g["gain"] for g in lines["gains"] if g.get("gain") and g["kind"].startswith("LTCG")), 2),
        "tds": round(sum(g["tds"] for k in ("interest", "dividend", "reit") for g in lines[k] if not g.get("confirm")), 2),
    }
    months_covered = sorted({c["date"][:7] for c in cr})
    owners = sorted({h.get("owner") or "You" for h in H})
    return {"fy": fy, "from": a.isoformat(), "to": min(b, date.today()).isoformat(), "owner": owner, "owners": owners,
            "law": "Income-tax Act, 1961 (FY 2025-26 = AY 2026-27)" if fy < "2026" else "Income-tax Act, 2025 (tax year " + fy + ")",
            "lines": lines, "reit_parts": reit_parts, "summary": summary, "months": months_covered,
            "fys": [current_fy(), f"{int(current_fy()[:4]) - 1}-{current_fy()[2:4]}"]}


def save_split(hid, split):
    s = engine.settings()
    sp = s.get("reit_splits", {})
    if split:
        sp[hid] = {k: float(split.get(k) or 0) for k in REIT_SPLIT_KEYS}
    else:
        sp.pop(hid, None)
    s["reit_splits"] = sp
    engine.save_settings(s)
    return sp
