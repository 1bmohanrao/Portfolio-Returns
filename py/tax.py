"""Tax summary of investment income for one financial year, split the way the income-tax return asks for it.

report() gives the figures; due() works out the tax payable from them and the income details entered on the Tax page.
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
import lots

# companies split off from one in the portfolio: they pay (and deduct tax on) their own dividends
SPLIT_OFF = {"VEDANTA ALUMINIUM": "Vedanta Aluminium"}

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
    deals = {h["id"] for h in engine.load_holdings()["holdings"] if h["category"] == "invoice"}
    bought = {h["id"]: h.get("purchase_date") or "" for h in engine.load_holdings()["holdings"]}
    for dt, hid, amt, pr, narr in out:
        if not hid or not (a.isoformat() <= dt <= b.isoformat()):
            continue
        k = (dt, f"{amt:.2f}")
        o = idx.get(k)
        if o and o["hid"] != hid and o["hid"] in deals and hid in deals and engine.norm(o["narration"] or "")[:60] != engine.norm(narr or "")[:60]:
            k += (hid,)                    # two deals repaid the same amount on the same day
        if k in idx:                       # same credit from two sources: keep the principal if either knows it
            c = idx[k]
            if hid in bought and bought.get(c["hid"], "") > dt:      # paid before that bond was bought: it is the issuer's earlier one
                c["hid"] = hid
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
    m = re.search(r"(?:ACH/|ACHCR\s+(?:SBIN\w*\s+)?)([A-Z][A-Z0-9 .&-]{2,40})", u) or re.search(r"\bCMS/\s*([A-Z][A-Z .&-]{2,40})/[^/]*DIVIDEND", u)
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
    ais_upto = S.get("tax_ais", {}).get(f"{fy}|{owner}", {}).get("upto") or ""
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
        for words, company in SPLIT_OFF.items():      # a separate company, so its own TDS limit
            if words in (c["narration"] or "").upper():
                c["hid"] = "div:" + company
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
            prin = float(h.get("invested") or 0) if c["amount"] >= 0.9 * float(h.get("invested") or 0) else min(c["principal"], c["amount"])   # small credit: unused money sent back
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
                                 "received": 0.0, "income": 0.0, "tds": 0.0, "n": 0, "late": 0.0})
        g["received"] += c["amount"]; g["income"] += inc; g["tds"] += tds; g["n"] += 1
        g["late"] += inc if c["date"] > ais_upto else 0.0      # received after the last day the AIS covers

    hist = engine.load_history()
    for (kind, hid), g in agg.items():
        h = byid.get(hid)
        g["late"] = g["late"] / g["income"] if g["income"] else 0.0
        if kind == "interest" and h and h["category"] in ("bond", "ptc"):
            g["check"] = _sanity(g, h, a, b, hist)
            if g["check"] and h.get("tds", True):
                g["tds"] = g["income"] / (1 - engine.TDS) * engine.TDS
            g["evidence"] = coupon_evidence(h, [c["amount"] for c in cr if c["hid"] == hid])
            if g["evidence"] == "gross":       # the full coupon reached the bank: nothing was deducted
                g["tds"] = 0.0
        if kind == "interest":
            g["income"] += g["tds"]            # taxable interest is the amount before TDS
            g["confirm"] = bool(g.get("check") and "mixed" in g["check"])   # left out of the totals until confirmed
        if kind == "dividend" and g["income"] > 0:
            # TDS is deducted only when one company pays more than ₹10,000 in the year; the credit is then 90% of it
            gross = g["income"] / 0.9
            if gross > 10000:
                g["tds"] = gross - g["income"]; g["income"] = gross
        if kind == "reit":
            sp = splits.get(f"{g['id']}|{fy}") or splits.get(g["id"])      # the mix changes from year to year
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
        known = lots.bond_gains(h, a.isoformat(), b.isoformat()) if h["category"] != "ptc" else None
        if known is not None:                       # purchase details on file, part repayments included
            lines["gains"] += known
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
    short = sum(g["gain"] for g in lines["gains"] if g.get("gain") and g["kind"] == "slab rate")
    long = sum(g["gain"] for g in lines["gains"] if g.get("gain") and g["kind"].startswith("LTCG"))
    if short < 0:                                   # a capital loss goes against gains, never against interest or pension
        short, long = 0.0, long + short
    slab = (sum(g["income"] for g in ok_int) + sum(g["income"] for g in lines["dividend"])
            + reit_parts["interest"] + reit_parts["rent"] + reit_parts["dividend_taxable"] + reit_parts["other"]
            + short)
    summary = {
        "slab_income": round(slab, 2),
        "interest": round(sum(g["income"] for g in ok_int), 2),
        "to_confirm": round(sum(g["received"] for g in lines["interest"] if g.get("confirm")), 2),
        "dividends": round(sum(g["income"] for g in lines["dividend"]), 2),
        "reit_taxable": round(reit_parts["interest"] + reit_parts["rent"] + reit_parts["dividend_taxable"] + reit_parts["other"], 2),
        "exempt": round(sum(g["income"] for g in lines["exempt"]) + reit_parts["dividend_exempt"], 2),
        "reit_repayment": reit_parts["repayment"],
        "ltcg": round(long, 2),
        "tds": round(sum(g["tds"] for k in ("interest", "dividend", "reit") for g in lines[k] if not g.get("confirm")), 2),
    }
    months_covered = sorted({c["date"][:7] for c in cr})
    owners = sorted({h.get("owner") or "You" for h in H})
    return {"fy": fy, "from": a.isoformat(), "to": min(b, date.today()).isoformat(), "owner": owner, "owners": owners,
            "law": "Income-tax Act, 1961 (FY 2025-26 = AY 2026-27)" if fy < "2026" else "Income-tax Act, 2025 (tax year " + fy + ")",
            "lines": lines, "reit_parts": reit_parts, "summary": summary, "months": months_covered,
            "fys": [current_fy(), f"{int(current_fy()[:4]) - 1}-{current_fy()[2:4]}"]}


def save_split(hid, split, fy=None):
    s = engine.settings()
    sp = s.get("reit_splits", {})
    if split:
        sp[f"{hid}|{fy}" if fy else hid] = {k: float(split.get(k) or 0) for k in REIT_SPLIT_KEYS}
    else:
        sp.pop(hid, None)
        sp.pop(f"{hid}|{fy}", None)
    s["reit_splits"] = sp
    engine.save_settings(s)
    return sp


# ---------------------------------------------------------------- tax due, tax already deducted, balance
"""Rules used for 2026-27 (Income-tax Act, 2025), checked in Dec 2026; the slabs are the same as for 2025-26:
  new regime s.202: nil to 4 lakh, then 5/10/15/20/25% per 4 lakh, 30% above 24 lakh. Old: nil to 2.5 lakh (3 lakh from
  age 60, 5 lakh from 80), 5% to 5 lakh, 20% to 10 lakh, 30% above.
  Rebate s.156 (residents): new up to 60,000 when total income is within 12 lakh, with marginal relief just above;
  old up to 12,500 within 5 lakh. Not against special-rate gains. Cess 4%.
  Gains: shares / equity funds 20% short term (s.196), 12.5% long term above 1.25 lakh a year (s.198), other long term 12.5% (s.197).
  Standard deduction on pension from an employer or EPFO: 75,000 new, 50,000 old. An annuity from NPS gets none.
  Advance tax ss.403-408: due when tax after TDS is 10,000 or more; 15/45/75/100% by 15 Jun / Sep / Dec / Mar. Not for
  residents aged 60+ without business income.
  Trading (ss.108-113): shares bought and sold with delivery are capital gains; same-day share trades are speculative business
  and futures / options are other business income, both at slab rates. Losses: see offset()."""
NEW_SLABS = [(400000, 0), (800000, .05), (1200000, .10), (1600000, .15), (2000000, .20), (2400000, .25), (None, .30)]
STD_DEDUCTION = {"new": 75000, "old": 50000}
SIGNED_KEYS = ["ltcg_other"]     # a loss is entered with a minus
INPUT_KEYS = ["pension_month", "nps_year", "nps_month", "other_income", "ltcg_other", "deductions", "tds_pension", "tds_other", "fd_interest"]
AGES = ["", "below60", "60to79", "80plus"]


def _old_slabs(age):
    free = {"60to79": 300000, "80plus": 500000}.get(age, 250000)
    return [(free, 0)] + ([(500000, .05)] if free < 500000 else []) + [(1000000, .20), (None, .30)]


def _slab_tax(x, slabs):
    tax, lo = 0.0, 0
    for hi, rate in slabs:
        if x > lo:
            tax += (min(x, hi) if hi else x) * rate - lo * rate
        if hi is None:
            break
        lo = hi
    return tax


def compute(slab, regime="new", age="", stcg=0.0, ltcg=0.0, ltcg_other=0.0, relief=True):
    """Tax on a year's income: slab = everything taxed at slab rates, after deductions."""
    slabs = NEW_SLABS if regime == "new" else _old_slabs(age)
    slab, stcg, lt = max(slab, 0.0), max(stcg, 0.0), max(ltcg, 0.0)
    lo_t = max(ltcg_other, 0.0)
    total = slab + stcg + lt + lo_t
    left = max(slabs[0][0] - slab, 0.0)             # unused nil band goes against the gains, dearest first
    st_t = max(stcg - left, 0.0); left = max(left - stcg, 0.0)
    lo_x = max(lo_t - left, 0.0); left = max(left - lo_t, 0.0)
    lt_x = max(max(lt - 125000, 0.0) - left, 0.0)
    on_slab = _slab_tax(slab, slabs)
    special = st_t * .20 + (lo_x + lt_x) * .125
    rebate = 0.0
    if regime == "new":
        if total <= 1200000:
            rebate = min(on_slab, 60000.0)
        elif on_slab > total - 1200000:
            rebate = on_slab - (total - 1200000)    # marginal relief
    elif total <= 500000:
        rebate = min(on_slab, 12500.0)
    base = on_slab - rebate + special

    def rate_of(t):
        for lim, r in ((50000000, .37 if regime == "old" else .25), (20000000, .25), (10000000, .15), (5000000, .10)):
            if t > lim:
                return lim, r
        return 0, 0.0
    lim, r = rate_of(total)
    sur = (on_slab - rebate) * r + special * min(r, .15)
    if r and relief:                                 # surcharge may not exceed the income above the limit
        cut = total - lim
        s2 = max(slab - cut, 0.0); rest = cut - (slab - s2)
        at = compute(s2, regime, age, max(stcg - rest, 0.0), ltcg, ltcg_other, relief=False)
        sur = max(0.0, min(sur, at["base"] + at["surcharge"] + cut - base))
    cess = (base + sur) * .04
    top = next(q for hi, q in slabs if hi is None or slab <= hi)
    return {"total_income": round(total, 2), "slab_income": round(slab, 2), "on_slab": round(on_slab, 2),
            "rebate": round(rebate, 2), "special": round(special, 2), "base": round(base, 2),
            "surcharge": round(sur, 2), "cess": round(cess, 2), "tax": round(base + sur + cess, 2), "top_rate": top}


def offset(pension, other, stcg=0.0, ltcg=0.0, ltcg_other=0.0, intraday=0.0, fno=0.0):
    """Set this year's losses against its income. pension = taxable salary / pension, other = the rest at slab rates.
      same-day trades: a loss counts only against same-day profits, so it is carried forward (4 years)
      futures / options: a loss counts against anything except pension; the rest is carried forward (8 years)
      short-term capital loss: against any gain; long-term capital loss: against long-term gains only (8 years)"""
    carry = {"intraday": max(-intraday, 0.0), "fno": 0.0, "short": 0.0, "long": 0.0}
    def eat(loss, x):
        used = min(loss, max(x, 0.0))
        return loss - used, x - used
    if ltcg < 0 or ltcg_other < 0:
        loss = max(-ltcg, 0.0) + max(-ltcg_other, 0.0)
        ltcg, ltcg_other = max(ltcg, 0.0), max(ltcg_other, 0.0)
        loss, ltcg_other = eat(loss, ltcg_other); loss, ltcg = eat(loss, ltcg)
        carry["long"] = loss
    if stcg < 0:
        loss, stcg = -stcg, 0.0
        loss, ltcg_other = eat(loss, ltcg_other); loss, ltcg = eat(loss, ltcg)
        carry["short"] = loss
    other += max(intraday, 0.0) + max(fno, 0.0)
    if fno < 0:
        loss, other = eat(-fno, other)
        loss, stcg = eat(loss, stcg); loss, ltcg_other = eat(loss, ltcg_other); loss, ltcg = eat(loss, ltcg)
        carry["fno"] = loss
    return pension + other, dict(stcg=stcg, ltcg=ltcg, ltcg_other=ltcg_other), {k: round(v, 2) for k, v in carry.items()}


def _deductor(g):
    """Who deducted the tax: one line per company, as Form 26AS does. altGraaf's deals are kept together."""
    if g["category"] == "invoice" or g["id"].startswith("altgraaf"):
        return "altgraaf", "altGraaf deals"
    name = re.sub(r"\s*\((?:dividend|bond interest)?,? ?not in portfolio list\)", "", g["name"])
    name = re.sub(r"\s*\((?:matured |[A-Z][a-z]{2}-\d\d).*?\)$", "", name)
    name = re.sub(r"\s+\d+(?:\.\d+)?%.*$", "", name)
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-"), name


def coupon_evidence(h, credits):
    """Compare a bond's credits with its coupon for whole days: 'net' when 10% is visibly missing, 'gross' when nothing is."""
    if not h or h["category"] != "bond" or h.get("amortising") or not h.get("coupon") or not h.get("face"):
        return None
    span = {"monthly": range(26, 36), "quarterly": range(85, 97)}.get((h.get("payout") or {}).get("freq"))
    if not span or not credits:
        return None
    day = float(h["face"]) * float(h["coupon"]) / 365
    def fits(a, f):
        return any(abs(day * n * f - a) <= 2.0 for n in span)
    if all(fits(a, .9) for a in credits):
        return "net"
    if all(fits(a, 1) for a in credits):
        return "gross"
    return None


def _statement_extras(a, b):
    """From the bank statements: savings interest, tax paid to the government, money from fund sales, and deposits still open."""
    seen, fds = set(), {}
    out = {"savings": [], "paid": [], "sales": []}
    for t in engine.statement_texts():
        bank = engine.bank_name(t)
        for x in engine.parse_statement(t)[0]:
            dt = x["date"]
            if not (a <= dt <= b):
                continue
            k = (bank, dt, x["amount"], x["balance"])
            if k in seen:
                continue
            seen.add(k)
            n = x["narration"].upper()
            row = {"date": dt.isoformat(), "amount": float(x["amount"]), "bank": bank}
            m = re.search(r"TRF TO FD NO\.?\s*(\d{6,})", n) if x["type"] == "DR" else re.search(r"(\d{6,}):?\s*REV SWEEP", n)
            if m:                          # money moved into a linked deposit, and swept back from it
                f = fds.setdefault((bank, m.group(1)), {"bank": bank, "account": m.group(1)[-4:], "opened": None, "left": 0.0})
                if x["type"] == "DR":
                    f["left"] += row["amount"]; f["opened"] = min(f["opened"] or row["date"], row["date"])
                else:
                    f["left"] -= row["amount"]
            if x["type"] == "CR":
                row["quarterly"] = "CLOSURE PROCEEDS" not in n      # interest on a linked (sweep) deposit comes as it is closed
                if n.strip().startswith("INTEREST CREDIT") or "INT.PD" in n or ("CLOSURE PROCEEDS" in n and row["bank"] == "ICICI"):
                    out["savings"].append(row)
                elif re.search(r"REDEMPT|MUTUAL FUND|MUTUALFUND|MF OPER", n):
                    out["sales"].append(row)
            elif re.search(r"CENTRAL BOARD OF DIRECT|CBDT|INCOME TAX|OLTAS|ITDTAX|/DTAX\b", n):
                row["key"] = f"{row['date']}|{row['amount']:.2f}"
                out["paid"].append(row)
    for v in out.values():
        v.sort(key=lambda r: r["date"])
    out["open_fds"] = [{**f, "left": round(f["left"], 2)} for f in fds.values() if f["opened"] and f["left"] >= 1000]
    return out


PROFIT_KEYS = ["short", "intraday", "fno", "long", "slab"]      # one row of these per broker, and one for mutual funds
FUNDS = "Mutual funds"
BROKERS = {"Zerodha": r"ZERODHA", "Definedge": r"DEFINEDGE", "Mirae Asset (mStock)": r"MIRAE ?ASSET|MSTOCK", "ICICI Direct": r"IDIRECT|ICICI SEC",
           "Upstox": r"UPSTOX|RKSV", "Groww": r"GROWW", "Angel One": r"ANGEL ?ONE|ANGEL BROK", "Dhan": r"\bDHAN\b", "Fyers": r"FYERS"}
PAPER_TYPES = {"pdf", "xls", "xlsx", "csv", "txt", "zip", "png", "jpg", "jpeg"}


def _period(text):
    """(last 4 digits of the account, first day, last day) as printed at the top of a bank statement."""
    head = text[:4000]
    m = re.search(r"account\s*(?:no\.?|number)\s*:?\s*[\dXx*]*?(\d{4})(?!\d)", head, re.I)
    d1 = r"(\d{1,2}[-/]\d{1,2}[-/]\d{4}|[A-Z][a-z]+ \d{1,2}, \d{4})"
    p = re.search(d1 + r"\s*(?:to|-|–)\s*" + d1, head)
    def day(s):
        from datetime import datetime
        for f in ("%d-%m-%Y", "%d/%m/%Y", "%B %d, %Y", "%b %d, %Y"):
            try:
                return datetime.strptime(s, f).date()
            except ValueError:
                pass
    lo, hi = (day(p.group(1)), day(p.group(2))) if p else (None, None)
    if not (lo and hi):
        tx = [x["date"] for x in engine.parse_statement(text)[0]]
        lo, hi = (min(tx), max(tx)) if tx else (None, None)
    return (m.group(1) if m else ""), lo, hi


def bank_gaps(a, b, today):
    """Days of the year not covered by the statements on file, for each account: [{bank, account, from, to}]."""
    from datetime import timedelta
    acc = {}
    for t in engine.statement_texts():
        no, lo, hi = _period(t)
        if lo:
            acc.setdefault((engine.bank_name(t) or "Bank", no), []).append((lo, hi))
    out, end = [], min(b, today)
    for (bank, no), spans in sorted(acc.items()):
        at = a
        for lo, hi in sorted(spans):
            if hi < at:
                continue
            if lo > end:
                break
            if lo > at:
                out.append({"bank": bank, "account": no, "from": at.isoformat(), "to": (lo - timedelta(days=1)).isoformat()})
            at = max(at, hi + timedelta(days=1))
        if (end - at).days >= 7:                      # a few days at the end are always missing
            out.append({"bank": bank, "account": no, "from": at.isoformat(), "to": end.isoformat()})
    return out


def _brokers_used(a, b):
    seen = set()
    for t in engine.statement_texts():
        for x in engine.parse_statement(t)[0]:
            if a <= x["date"] <= b:
                n = x["narration"].upper()
                seen |= {k for k, w in BROKERS.items() if re.search(w, n)}
    return [k for k in BROKERS if k in seen]


def _rest_of_year(rep, owner, after, b, only=None):
    """Interest still to come this year on what is held today, from each payout rule. Returns (income, tds). only: count just these ids."""
    H = [h for h in engine.load_holdings()["holdings"] if (h.get("owner") or "You") == owner and h.get("status") != "closed"
         and (only is None or h["id"] in only)]
    byid = {h["id"]: h for h in H}
    seen = {g["id"]: g for g in rep["lines"]["interest"]}
    inc = tds = 0.0
    from datetime import timedelta
    for e in engine.build_expected(H, after + timedelta(days=1), b):
        h = byid[e["hid"]]
        if h["category"] not in ("bond", "ptc", "invoice") or h.get("market_linked"):
            continue
        g = seen.get(h["id"])
        if h["category"] == "ptc" or h.get("amortising"):
            x = g["income"] / g["n"] if g and g["n"] else 0.0
        else:
            x = max(float(e["amount"] or 0) - float(e["principal"] or 0), 0.0) / (1 - (engine.TDS if h.get("tds", True) else 0))
        inc += x
        tds += x * engine.TDS if h.get("tds", True) else 0.0
    for h in H:
        if engine.fd_compounds(h):
            m = engine.d(h.get("maturity"))
            end = min(b, m) if m else b
            if end > after:
                x = {**h, "tds": False}
                inc += engine.fd_value(x, end) - engine.fd_value(x, max(after, engine.d(h["purchase_date"])))
    return inc, tds


def due(rep, today=None):
    """Tax payable for the year, what has been deducted or paid, and the balance."""
    today = today or date.today()
    fy, owner, L = rep["fy"], rep["owner"], rep["lines"]
    a, b = fy_bounds(fy)
    S = engine.settings()
    key = f"{fy}|{owner}"
    I = {**{"regime": "new", "age": ""}, **S.get("tax_inputs", {}).get(key, {})}
    n = lambda k: float(I.get(k) or 0)
    actual = S.get("tax_actual", {}).get(key, {})
    uses = S.get("tax_payments", {}).get(key, {})
    ais = S.get("tax_ais", {}).get(key, {})             # {"upto": last day with company TDS, "tds": {company key: amount}}
    receipts = S.get("tax_receipts", {}).get(key, [])   # money received that may be income: use = "" (not settled), "taxable" or "no"
    regime = I["regime"] if I["regime"] in ("new", "old") else "new"

    # ---- tax deducted, company by company
    D = {}
    for kind in ("interest", "reit", "dividend"):
        for g in L[kind]:
            if kind == "reit":
                gross = sum(g["parts"][k] for k in ("interest", "rent", "dividend_taxable", "other"))
            else:
                gross = g["income"]
            k, name = _deductor(g)
            r = D.setdefault(k, {"key": k, "name": name, "kinds": [], "income": 0.0, "tds": 0.0, "later": 0.0, "n": 0, "how": []})
            r["income"] += gross; r["tds"] += g["tds"]; r["n"] += 1
            r["later"] += g["tds"] * g.get("late", 0.0) if kind != "dividend" else 0.0
            r["dividend"] = r.get("dividend", 0.0) + (g["tds"] if kind == "dividend" else 0.0)
            if kind not in r["kinds"]:
                r["kinds"].append(kind)
            r["how"].append("seen" if g.get("evidence") == "net" else "none" if not g["tds"] else "rough" if kind == "reit" else "estimate")
    rows = []
    for r in D.values():
        r["how"] = next(h for h in ("rough", "estimate", "seen", "none") if h in r["how"])
        r["income"], r["tds"] = round(r["income"], 2), round(r["tds"], 2)
        act = actual.get(r["key"])
        r["actual"] = act
        r["diff"] = round(act - r["tds"], 2) if act is not None else None
        r["used"], r["ais"] = act if act is not None else r["tds"], None
        div = r.pop("dividend", 0.0)
        if ais.get("upto"):
            r["ais"] = float(ais["tds"].get(r["key"], 0))
            r["later"] = round(r["later"] + max(div - r["ais"], 0.0) if div else r["later"], 2)      # dividend TDS starts once the year's total passes the limit
            r["gap"] = round(r["tds"] - r["later"] - r["ais"], 2)       # cut before that day, going by the bank, but not in the AIS
            if act is None:
                r["used"] = round(r["ais"] + r["later"], 2)
        rows.append(r)
    rows.sort(key=lambda r: (-r["used"], -r["income"]))
    small = [r for r in rows if not r["tds"] and not r["ais"] and r["actual"] is None]
    rows = [r for r in rows if r not in small]
    tds_seen = sum(r["used"] for r in rows)

    # tax deducted outside the investments: kept in My income details, already part of the totals, listed here so it can be seen
    listed = ais.get("others", [])                      # [{"input": "tds_pension", "name", "note", "income", "tds", "date"}] as in the AIS
    others = []
    for k, label in (("tds_pension", "Pension"), ("tds_other", "Other tax deducted")):
        entries = [x for x in listed if x.get("input") == k]
        if not n(k) and not entries:
            continue
        found = round(sum(float(x.get("tds") or 0) for x in entries), 2) if entries else None
        others.append({"key": k, "name": ", ".join(x["name"] for x in entries) or label, "note": "; ".join(x["note"] for x in entries if x.get("note")),
                       "income": round(sum(float(x.get("income") or 0) for x in entries), 2), "tds": round(n(k), 2), "ais": found,
                       "diff": round(found - n(k), 2) if found is not None else None, "date": max((x.get("date") or "" for x in entries), default="")})

    # ---- income
    X = _statement_extras(a, b) if owner == "You" else {"savings": [], "paid": [], "sales": [], "open_fds": []}
    for p in X["paid"]:
        p["use"] = uses.get(p["key"], "")
    over = today > b
    months = 12 if over else max(0, (today.year - a.year) * 12 + today.month - a.month)     # full months gone
    unconf = sum(g["income"] for g in L["interest"] if g.get("confirm"))
    inv_now = rep["summary"]["slab_income"] + unconf
    sav_now = sum(r["amount"] for r in X["savings"])
    if over:
        inv_more = tds_more = sav_more = 0.0
        same = 0.0
    else:
        inv_more, tds_more = _rest_of_year(rep, owner, today, b)
        # dividends and REIT / InvIT payouts: what the same days brought last year
        pa, pb = date(today.year - 1, today.month, min(today.day, 28)), date(b.year - 1, 3, 31)
        byid = {h["id"]: h for h in engine.load_holdings()["holdings"]}
        same = same_div = 0.0
        for c in _credits(pa, pb):
            h = byid.get(c["hid"]) or {"category": "stock" if c["hid"].startswith("div:") else "", "owner": "You"}
            if (h.get("owner") or "You") != owner:
                continue
            if h["category"] in ("stock", "etf"):
                same += c["amount"]; same_div += c["amount"]
            elif h["category"] in ("reit", "invit"):
                same += c["amount"] / .9; tds_more += c["amount"] / .9 * .1
        inv_more += same
        q = {}
        for r in X["savings"]:
            if not r["quarterly"]:
                continue
            q.setdefault(r["date"][:7], 0.0); q[r["date"][:7]] += r["amount"]
        done = len({(int(m[:4]), (int(m[5:]) - 1) // 3) for m in q})
        sav_more = (q[max(q)] * max(4 - done, 0)) if q else 0.0
    std = STD_DEDUCTION[regime]
    extra = sum(float(x["amount"]) for x in receipts if x.get("use") == "taxable")
    open_rec = sum(float(x["amount"]) for x in receipts if not x.get("use"))

    # ---- profit on trades and fund sales, one row per broker
    saved = S.get("tax_profits", {}).get(key, {})
    names = (_brokers_used(a, b) + [FUNDS]) if owner == "You" else []
    profits = [{"name": k, "values": saved.get(k, {}), "entered": bool(saved.get(k)), "added": k not in names}
               for k in names + [k for k in saved if k not in names]]
    P = {k: sum(float(r["values"].get(k) or 0) for r in profits) for k in PROFIT_KEYS}
    div_year = rep["summary"]["dividends"] + (0.0 if over else same_div)
    div_tds = sum(g["tds"] for g in L["dividend"])
    ded = n("deductions") if regime == "old" else 0.0

    # an annuity paid once a year counts in full from the month it is paid; otherwise it builds up month by month
    pay_m = int(n("nps_month"))
    nps_share = months / 12 if not 1 <= pay_m <= 12 else 1.0 if over or (today.month - 4) % 12 >= (pay_m - 4) % 12 else 0.0

    def view(share, inv, sav, tds, more=0.0):
        pension, nps = n("pension_month") * 12 * share, n("nps_year") * (share if share == 1 else nps_share)
        sd = min(std, pension)
        def taxed(inv, profits=True):
            G = P if profits else {**P, "short": 0.0, "long": 0.0, "slab": 0.0}
            slab, gains, carry = offset(pension - sd, nps + sav + n("other_income") + extra + more + G["slab"] + inv, G["short"], G["long"],
                                        (n("ltcg_other") + rep["summary"]["ltcg"]) if profits else 0.0, P["intraday"], P["fno"])
            return compute(slab - ded, regime, I["age"], **gains), gains, carry
        t, gains, carry = taxed(inv)
        without = taxed(0.0)[0]
        cut = tds + n("tds_pension") + n("tds_other")
        paid = sum(p["amount"] for p in X["paid"] if p["use"] == "advance")
        return {"pension": round(pension, 2), "standard_deduction": round(sd, 2), "nps": round(nps, 2),
                "savings": round(sav, 2), "other": round(n("other_income") + extra + P["slab"], 2),
                "core": round(max(taxed(inv - (div_year if share == 1 else 0.0), False)[0]["tax"] - (cut - div_tds), 0.0), 2), "investments": round(inv, 2), "deductions": ded,
                "gains": round(sum(gains.values()), 2), "carry": carry,
                "business": round(max(P["intraday"], 0.0) + P["fno"], 2), "fno_left": carry["fno"], **t, "from_investments": round(t["tax"] - without["tax"], 2),
                "tds": round(cut, 2), "paid": round(paid, 2), "balance": round(t["tax"] - cut - paid, 2)}
    now = view(months / 12, inv_now, sav_now, tds_seen)
    year = view(1.0, inv_now + inv_more, sav_now + sav_more + n("fd_interest"), tds_seen + tds_more)
    if_open = view(1.0, inv_now + inv_more, sav_now + sav_more + n("fd_interest"), tds_seen + tds_more, open_rec)["tax"] - year["tax"]

    # ---- advance tax, on the full-year figure
    need = max(year["tax"] - year["tds"], 0.0)
    y = a.year
    steps = []
    for dt, pc in ((date(y, 6, 15), .15), (date(y, 9, 15), .45), (date(y, 12, 15), .75), (date(y + 1, 3, 15), 1.0)):
        paid = sum(p["amount"] for p in X["paid"] if p["use"] == "advance" and p["date"] <= dt.isoformat())
        # s.425: 1% a month for 3 months on the shortfall (1 month for March). None in June / September when 12% / 36% was paid.
        # Tax on share and fund profits and dividends carries no such interest if it is paid by 31 March, so it is left out here.
        core, ok = year["core"], {.15: .12, .45: .36}.get(pc, pc)
        short = max(core * pc - paid, 0.0) if paid < core * ok else 0.0
        steps.append({"date": dt.isoformat(), "share": pc, "due": round(need * pc, 2), "paid_by_then": round(paid, 2), "past": dt < today,
                      "interest": round(short * (.01 if pc == 1.0 else .03), 2)})
    business = I.get("trades") == "yes" or bool(P["intraday"] or P["fno"])
    applies = "no" if need < 10000 else "business" if business else "no60" if I["age"] in ("60to79", "80plus") else "yes" if I["age"] == "below60" else "ask"
    return {"key": key, "inputs": I, "has_income": bool(n("pension_month") or n("nps_year") or n("other_income")),
            "months": months, "over": over, "business": business,
            "profits": profits, "profits_entered": any(r["entered"] for r in profits),
            "needed": _needed(rep, I, X, profits, actual, S.get("tax_papers", {}).get(key, []), today) if owner == "You" else [], "now": now, "year": year, "companies": rows, "others": others,
            "small": {"n": len(small), "income": round(sum(r["income"] for r in small), 2)},
            "tds_estimated": round(sum(r["tds"] for r in rows), 2), "tds_used": round(tds_seen, 2),
            "tds_seen": round(sum(r["tds"] for r in rows if r["how"] == "seen"), 2),
            "unconfirmed": round(unconf, 2), "same_last_year": round(same, 2),
            "ais": {"upto": ais.get("upto"), "read": ais.get("read"), "gaps": [{"name": r["name"], "amount": r["gap"]} for r in rows if r.get("gap", 0) >= 25]},
            "receipts": receipts, "receipts_open": round(open_rec, 2), "receipts_tax": round(if_open, 2),
            "savings_rows": X["savings"], "payments": X["paid"],
            "sales": {"n": len(X["sales"]), "amount": round(sum(r["amount"] for r in X["sales"]), 2)},
            "advance": {"applies": applies, "need": round(need, 2), "steps": steps,
                        "interest": round(sum(s["interest"] for s in steps if s["past"]), 2) if applies in ("yes", "business", "ask") else 0.0,
                        "march": steps[-1]["interest"], "monthly": round(need * .01, 2)}}


def pool_tax(rep, pool, U, today=None):
    """This year's pool earnings beside what is taxable from them. The bridge is added up investment by investment, so it closes exactly."""
    today = today or date.today()
    a, b = fy_bounds(rep["fy"])
    if rep["owner"] != "You" or not (a.isoformat() <= pool["start"] <= b.isoformat()):
        return None
    H = {h["id"]: h for h in engine.load_holdings()["holdings"]}
    ids = pool["by_id"]
    inc = {g["id"]: g for g in rep["lines"]["interest"] if g["id"] in ids}
    names = {H[i]["name"]: i for i in ids}
    gains = {}
    for g in rep["lines"]["gains"]:
        if g.get("gain") is not None and g["name"] in names:
            i = names[g["name"]]; gains[i] = gains.get(i, 0.0) + g["gain"]
    interest, tds = sum(g["income"] for g in inc.values()), sum(g["tds"] for g in inc.values())
    later = {"funds": 0.0, "policies": 0.0, "running": 0.0, "repaid": 0.0}      # earned in the pool, but not taxed (yet)
    for i, x in ids.items():
        h, g = H[i], inc.get(i)
        k = "funds" if h["category"] in ("mf", "etf") else "policies" if h["category"] == "policy" else "repaid" if h.get("status") == "closed" else "running"
        later[k] += x - (g["income"] - g["tds"] if g else 0.0) - gains.get(i, 0.0)
    idle = pool["gain"] - sum(ids.values())
    gain = sum(gains.values())
    more = _rest_of_year(rep, "You", today, b, set(ids))[0] if today <= b else 0.0
    N = U["now"] if U["over"] else U["year"]
    return {"earned": pool["gain"], "tds": round(tds, 2), "idle": round(idle, 2), **{k: round(v, 2) for k, v in later.items()},
            "interest": round(interest, 2), "gain": round(gain, 2), "taxable": round(interest + gain, 2),
            "more": round(more, 2), "year": round(interest + gain + more, 2), "total_year": N["total_income"], "rows": {i: round(x, 2) for i, x in ids.items()}}


def ais_of(rep):
    return engine.settings().get("tax_ais", {}).get(f"{rep['fy']}|{rep['owner']}", {})


def _needed(rep, I, X, profits, actual, papers, today):
    """The papers and figures still missing for an exact answer. status: missing, file (added, not entered yet) or done."""
    a, b = fy_bounds(rep["fy"])
    out = []
    def add(id, title, why, done, how):
        files = [p["file"] for p in papers if p["item"] == id]
        out.append({"id": id, "title": title, "why": why, "how": how, "files": files,
                    "status": "done" if done else "file" if files else "missing"})
    pay_m = int(float(I.get("nps_month") or 0))
    pay = date(a.year if pay_m >= 4 else a.year + 1, pay_m, 15).isoformat() if 1 <= pay_m <= 12 else None
    for g in bank_gaps(a, b, today):
        nps = bool(pay and float(I.get("nps_year") or 0) and g["from"] <= pay <= g["to"])
        add(f"bank:{g['bank']}:{g['account']}:{g['from']}", f"{g['bank']} statement, account ending {g['account'] or '?'}",
            {"from": g["from"], "to": g["to"], "nps": nps}, False, "bank")
    sales = {"n": len(X["sales"]), "amount": round(sum(r["amount"] for r in X["sales"]), 2)}
    for r in profits:
        fund = r["name"] == FUNDS
        if fund and not sales["n"] and not r["entered"]:
            continue
        add("profit:" + r["name"], "Capital gains statement for mutual funds" if fund else f"{r['name']}: tax P&L report",
            {"sales": sales["amount"]} if fund else {}, r["entered"], "profit")
    for f in X["open_fds"]:
        add(f"fd:{f['bank']}:{f['account']}", f"Interest on your {f['bank']} deposit ending {f['account']}",
            {"left": f["left"], "opened": f["opened"]}, I.get("fd_interest") is not None, "fd")
    upto = ais_of(rep).get("upto")
    add("26as", "A newer AIS or Form 26AS" if upto else "Form 26AS and AIS", {"upto": upto}, bool(upto and upto >= min(b, today).isoformat()) or bool(actual), "26as")
    if float(I.get("pension_month") or 0):
        add("pension", "Tax deducted from your pension, if any", {}, I.get("tds_pension") is not None, "pension")
    return out


def papers_dir(fy, owner):
    return engine.DATA / "tax_papers" / f"{fy}_{re.sub(r'[^A-Za-z0-9]+', '-', owner)}"


def save_paper(b):
    """Keep a tax paper with the app's data (this computer only; not part of the iPhone copy), or remove one."""
    import base64
    fy, owner = str(b.get("fy") or ""), str(b.get("owner") or "You")
    if not re.fullmatch(r"\d{4}-\d\d", fy):
        raise ValueError("Choose a financial year first.")
    folder, key, s = papers_dir(fy, owner), f"{fy}|{owner}", engine.settings()
    L = s.setdefault("tax_papers", {}).setdefault(key, [])
    if b.get("remove"):
        hit = [p for p in L if p["file"] == b["remove"]]
        if not hit:
            raise ValueError("That file is not in the list.")
        (folder / hit[0]["file"]).unlink(missing_ok=True)
        s["tax_papers"][key] = [p for p in L if p is not hit[0]]
        engine.save_settings(s)
        return {"ok": True}
    name = re.sub(r"[^A-Za-z0-9._ ()&-]+", "_", str(b.get("name") or "").replace("\\", "/").split("/")[-1]).strip(" .")[-100:]
    if "." not in name or name.rsplit(".", 1)[1].lower() not in PAPER_TYPES:
        raise ValueError("Add a PDF, Excel, CSV, text, zip or picture file.")
    raw = base64.b64decode(b.get("data") or "", validate=True)
    if not raw:
        raise ValueError("That file is empty.")
    if len(raw) > 20_000_000:
        raise ValueError("That file is larger than 20 MB.")
    stem, ext = name.rsplit(".", 1)
    folder.mkdir(parents=True, exist_ok=True)
    k = 1
    while (folder / name).exists():
        k += 1; name = f"{stem} ({k}).{ext}"
    (folder / name).write_bytes(raw)
    L.append({"item": str(b.get("item") or ""), "file": name, "added": date.today().isoformat()})
    engine.save_settings(s)
    return {"ok": True, "file": name}


def save_due(b):
    """Store the income details, the Form 26AS / AIS figures, or what a payment was for, for one year and owner."""
    fy, owner = str(b.get("fy") or ""), str(b.get("owner") or "You")
    if not re.fullmatch(r"\d{4}-\d\d", fy):
        raise ValueError("Choose a financial year first.")
    def num(v, what, low=0.0):
        try:
            x = float(str(v).replace(",", ""))
        except ValueError:
            raise ValueError(f"{what}: enter a number.")
        if not low <= x < 1e10:
            raise ValueError(f"{what}: enter an amount of zero or more." if not low else f"{what}: that amount is too large.")
        return x
    s, key = engine.settings(), f"{fy}|{owner}"
    if b.get("inputs") is not None:
        i, cur = b["inputs"], dict(s.get("tax_inputs", {}).get(key, {}))
        if i.get("regime", "new") not in ("new", "old") or i.get("age", "") not in AGES:
            raise ValueError("Choose the regime and age from the lists.")
        cur.update(regime=i.get("regime", "new"), age=i.get("age", ""), trades="yes" if i.get("trades") == "yes" else "no" if i.get("trades") == "no" else "")
        for k in INPUT_KEYS:
            if k in i:
                if i[k] in ("", None):
                    cur.pop(k, None)
                else:
                    cur[k] = num(i[k], k, -1e10 if k in SIGNED_KEYS else 0.0)
        s.setdefault("tax_inputs", {})[key] = cur
    if b.get("actual") is not None:
        cur = dict(s.get("tax_actual", {}).get(key, {}))
        for k, v in b["actual"].items():
            if v in ("", None):
                cur.pop(k, None)
            else:
                cur[k] = num(v, "TDS")
        s.setdefault("tax_actual", {})[key] = cur
    if b.get("profit"):
        p, name = b["profit"], str(b["profit"].get("name") or "").strip()[:60]
        if not name:
            raise ValueError("Enter the broker's name.")
        vals = {k: num(v, name, -1e10) for k, v in (p.get("values") or {}).items() if k in PROFIT_KEYS and v not in ("", None)}
        cur = s.setdefault("tax_profits", {}).setdefault(key, {})
        if vals:
            cur[name] = vals
        else:
            cur.pop(name, None)
    if b.get("receipt"):
        use = b["receipt"].get("use", "")
        if use not in ("", "taxable", "no"):
            raise ValueError("Choose taxable, not taxable or not settled.")
        for x in s.get("tax_receipts", {}).get(key, []):
            if x["id"] == b["receipt"]["id"]:
                x["use"] = use
    if b.get("payment"):
        use = b["payment"].get("use", "")
        if use not in ("", "advance", "earlier", "house", "other"):
            raise ValueError("Choose what the payment was for.")
        s.setdefault("tax_payments", {}).setdefault(key, {})[b["payment"]["key"]] = use
    engine.save_settings(s)
    return {"ok": True}
