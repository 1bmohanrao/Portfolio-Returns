"""Risk of the pool and a plan for the next investment.

How risk is measured
  * Every investment gets a rating notch (AAA ... D). Unrated ones get an assumed notch (see ASSUMED), which you
    can change per holding ("Risk rating to use" in ② My portfolio).
  * Each notch has a chance of default in a year (PD). Defaults: Crisil Ratings' long-run average one-year default
    rates, fiscals 1989-2026 (AAA 0.00%, AA 0.02%, A 0.24%, BBB 0.63%, BB 3.29%, B 8.32%, C 21.93%), with the
    +/- notches in between. Small lenders sold on retail platforms may be riskier than the average rated company,
    so a safety margin multiplies the PDs (default ×2, editable).
  * Expected loss a year = PD × loss if it defaults (default 50%: some money is usually recovered).
  * Pool risk = the value-weighted average PD, shown as the rating with that PD ("the pool behaves like an A").
  * Return after tax = yield × (1 − your tax rate) − expected loss.
"""
import math
import re
from datetime import date

import engine
import irr

NOTCHES = ["AAA", "AA+", "AA", "AA-", "A+", "A", "A-", "BBB+", "BBB", "BBB-", "BB+", "BB", "BB-", "B+", "B", "B-", "C", "D"]
BASE_PD = {"AAA": 0.0001, "AA": 0.0002, "A": 0.0024, "BBB": 0.0063, "BB": 0.0329, "B": 0.0832, "C": 0.2193, "D": 1.0}
ASSUMED = {  # for investments without a credit rating
    "altArmour": "A",       # invoice deals backed by trade credit insurance (claims can be capped or slow)
    "altSmart": "A+",       # invoice deals backed by a bank guarantee, escrow control, secured (own choice, 10 Dec 2026)
    "invoice": "BBB",
    "ptc": "BBB",           # unrated PTC / SDI pools
    "unrated": "BBB-",
    "policy": "A",          # life insurance policies: the insurer pays, but the fund value can move with the market
    "fd": "AAA",            # bank deposits: insured by DICGC up to ₹5 lakh per bank, principal and interest together
}
RISK_DEFAULT = {"tax_rate": 0.208, "pd_margin": 2.0, "lgd": 0.5, "target_rating": "A", "target_post_tax": 0.09,
                "issuer_cap": 250000, "altgraaf_sleeve": 1500000, "baseline_post_tax": 0.056}


def _pd_table():
    """PD for every notch: category average at the middle notch, geometric steps for + and −."""
    pd = {}
    cats = ["AAA", "AA", "A", "BBB", "BB", "B", "C"]
    for i, c in enumerate(cats):
        mid = BASE_PD[c]
        up = BASE_PD[cats[i - 1]] if i else mid
        dn = BASE_PD[cats[i + 1]] if i + 1 < len(cats) else 1.0
        pd[c] = mid
        pd[c + "+"] = math.sqrt(mid * max(up, 1e-6)) if i else mid
        pd[c + "-"] = math.sqrt(mid * dn) if c != "C" else mid
    pd["D"] = 1.0
    return pd


PD = _pd_table()


def clean_rating(r):
    r = (r or "").upper().replace("(CE)", "").replace("(SO)", "").replace("PROVISIONAL", "").replace("PP-MLD", "")
    r = re.sub(r"^(IND|CRISIL|ICRA|CARE|ACUITE|BWR|INFOMERICS|IVR|CRISIL RATINGS)\s*", "", r.strip())
    r = r.split()[0] if r else ""
    for n in sorted(NOTCHES, key=len, reverse=True):
        if r.startswith(n):
            return n
    return None


def risk_rating(h):
    """(notch, how it was decided)."""
    if h.get("risk_rating"):
        return clean_rating(h["risk_rating"]) or "BBB-", "your setting"
    r = clean_rating(h.get("rating"))
    if r:
        return r, "credit rating"
    if h["category"] == "invoice":
        prod = (h.get("product") or h.get("name") or "")
        for k in ("altArmour", "altSmart"):
            if k.lower() in prod.lower():
                return ASSUMED[k], f"assumed for {k}"
        return ASSUMED["invoice"], "assumed for invoice deals"
    if h["category"] == "ptc":
        return ASSUMED["ptc"], "assumed for unrated PTC / SDI"
    if h["category"] == "fd":
        return ASSUMED["fd"], "assumed: bank deposit insured up to ₹5 lakh per bank"
    if h["category"] == "policy":
        return ASSUMED["policy"], "assumed for policies from a life insurer"
    return ASSUMED["unrated"], "assumed: no rating recorded"


def equiv_rating(pd):
    """The notch whose PD is closest (on a log scale) to this PD."""
    return min(NOTCHES[:-1], key=lambda n: abs(math.log(max(PD[n], 1e-6)) - math.log(max(pd, 1e-6))))


def settings():
    s = engine.settings()
    return {k: s.get(k, v) for k, v in RISK_DEFAULT.items()}


def buckets(R, opps):
    """Places the next rupee can go, with a typical yield: from the opportunities read from your platforms
    (median of the offers in that rating band), plus fixed reference points."""
    bands = [("AAA / AA", ["AAA", "AA+", "AA", "AA-"]), ("A+ / A", ["A+", "A"]), ("A-", ["A-"]),
             ("BBB+", ["BBB+"]), ("BBB", ["BBB"]), ("BBB-", ["BBB-"])]
    out = [{"name": "Govt bonds / RBI bonds / corporate bond fund", "rating": "AAA", "yield": 0.07, "kind": "safe",
            "source": "reference (G-sec ~7%)", "offers": []}]
    for label, ns in bands:
        offers = [o for o in opps if clean_rating(o.get("rating")) in ns and o.get("yield") and (o.get("platform") or "").lower() != "altgraaf"]
        if not offers:
            continue
        ys = sorted(o["yield"] for o in offers)
        med = ys[len(ys) // 2] / 100
        rep = ns[len(ns) // 2] if len(ns) > 1 else ns[0]
        best = sorted(offers, key=lambda o: -o["yield"])[:4]
        out.append({"name": f"Bonds / SDIs rated {label}", "rating": rep, "yield": med, "kind": "bond",
                    "source": f"median of {len(offers)} offers on your platforms", "offers": [
                        {"name": o["name"], "platform": o["platform"], "yield": o["yield"], "rating": o.get("rating"),
                         "tenure_months": o.get("tenure_months"), "min_invest": o.get("min_invest")} for o in best]})
    out.append({"name": "altGraaf altArmour (invoice, credit-insured)", "rating": ASSUMED["altArmour"],
                "yield": 0.1125, "kind": "invoice", "source": "your recent altArmour deals (11–12%)", "offers": []})
    out.append({"name": "altGraaf altSmart (invoice, bank guarantee)", "rating": ASSUMED["altSmart"], "yield": 0.1025, "kind": "invoice",
                "source": "your recent altSmart deals (10–10.35%)", "offers": []})
    for b in out:
        b["pd"] = PD[b["rating"]] * R["pd_margin"]
        b["post_tax"] = b["yield"] * (1 - R["tax_rate"]) - b["pd"] * R["lgd"]
    return out


def _best_mix(bk, amount, pd_budget, must=None):
    """Split `amount` across buckets for the highest return after tax and expected loss, keeping
    Σ amount×PD ≤ pd_budget. With one risk limit the best mix uses at most two buckets, so try every pair."""
    best = None
    for i, a in enumerate(bk):
        for j, b in enumerate(bk):
            if j < i:
                continue
            # x in a, amount-x in b ; pd: x*pa + (amount-x)*pb <= budget
            pa, pb = a["pd"], b["pd"]
            for x in ([amount] if i == j else [amount, 0.0] + ([(pd_budget - amount * pb) / (pa - pb)] if pa != pb else [])):
                if x < -1e-6 or x > amount + 1e-6:
                    continue
                x = min(max(x, 0.0), amount)
                if x * pa + (amount - x) * pb > pd_budget + 1e-6:
                    continue
                ret = x * a["post_tax"] + (amount - x) * b["post_tax"]
                if best is None or ret > best[0] + 1e-9:
                    best = (ret, {a["name"]: x} if i == j else {a["name"]: x, b["name"]: amount - x})
    return best


def report(today=None):
    today = today or date.today()
    R = settings()
    S = {**irr.POOL_DEFAULT, **engine.settings()}
    H = engine.load_holdings()["holdings"]
    byid = {h["id"]: h for h in H}
    p = irr.pool_fund(today, H, engine.load_history(), S)
    opps = (engine.load_json(engine.DATA / "opportunities.json", {}) or {}).get("items", [])

    rows, tot, pd_sum, el_sum, y_sum = [], 0.0, 0.0, 0.0, 0.0
    issuers = {}
    for x in p["held"]:
        h = byid[x["id"]]
        n, why = risk_rating(h)
        pd = PD[n] * R["pd_margin"]
        y = h.get("expected_irr") or h.get("coupon") or 0
        v = float(x["value"])
        tot += v; pd_sum += v * pd; el_sum += v * pd * R["lgd"]; y_sum += v * y
        iss = (h.get("issuer") or h["name"].split(" (")[0].split(" ")[0] if h["category"] != "invoice" else "altGraaf deals")
        issuers[iss] = issuers.get(iss, 0.0) + v
        rows.append({"id": h["id"], "name": h["name"], "category": h["category"], "platform": h.get("platform"),
                     "value": round(v), "rating": n, "why": why, "pd": round(100 * pd, 3), "yield": round(100 * y, 2) if y else None,
                     "post_tax": round(100 * (y * (1 - R["tax_rate"]) - pd * R["lgd"]), 2) if y else None,
                     "sweep_tip": (h.get("platform") == "Grip" and NOTCHES.index(n) >= NOTCHES.index("BBB+"))})
    cash = p["idle_now"] + p["in_funds"]
    whole = tot + cash
    pool_pd = pd_sum / whole if whole else 0
    no_funds = whole - p["in_funds"]          # the pool without the funds, which carry market risk instead of default risk
    inv_pd = pd_sum / tot if tot else 0
    rows.sort(key=lambda r: (NOTCHES.index(r["rating"]), -r["value"]))

    bk = buckets(R, opps)
    target_pd = PD[clean_rating(R["target_rating"]) or "A"] * R["pd_margin"]

    # trade-off: best return after tax for the whole invested pool at each risk level
    frontier = []
    for lvl in ["AAA", "AA", "A+", "A", "A-", "BBB+", "BBB", "BBB-"]:
        b = _best_mix(bk, 1.0, PD[lvl] * R["pd_margin"])
        if b:
            frontier.append({"level": lvl, "post_tax": round(100 * b[0], 2),
                             "mix": {k: round(100 * v) for k, v in b[1].items() if v > 0.005}})

    # plan for the money available now (idle cash + what comes back in 30 days)
    coming = irr.reinvest(today)["coming_total"]
    avail = max(p["idle_now"] + coming, 0)
    ag_now = sum(r["value"] for r in rows if r["category"] == "invoice")
    plan = []
    left = avail
    budget = target_pd * (whole + 0) - pd_sum - 0.0     # risk room left so the whole pool stays at the target
    ag_gap = max(R["altgraaf_sleeve"] - ag_now, 0)
    if ag_gap and left:
        ag_bk = [b for b in bk if b["kind"] == "invoice"]
        amt = min(ag_gap, left)
        m = _best_mix(ag_bk, amt, max(budget, 0) + amt * min(b["pd"] for b in ag_bk)) or (0, {ag_bk[-1]["name"]: amt})
        for k, v in m[1].items():
            if v > 1:
                b = next(x for x in bk if x["name"] == k)
                plan.append({"bucket": k, "amount": round(v, -3), "yield": b["yield"], "rating": b["rating"], "why": "fill the short-term altGraaf sleeve"})
                budget -= v * b["pd"]
        left -= amt
    if left > 1000:
        rest = [b for b in bk if b["kind"] != "invoice"] or bk     # altGraaf stays within your sleeve
        m = _best_mix(rest, left, max(budget, left * min(b["pd"] for b in rest)))
        if m:
            for k, v in m[1].items():
                if v > 1000:
                    b = next(x for x in bk if x["name"] == k)
                    plan.append({"bucket": k, "amount": round(v, -3), "yield": b["yield"], "rating": b["rating"], "offers": b["offers"],
                                 "why": "best return after tax that keeps the pool at your risk level"})
    planned_pd = (pd_sum + sum(x["amount"] * PD[x["rating"]] * R["pd_margin"] for x in plan)) / whole if whole else 0

    pool_y = y_sum / whole if whole else 0
    idle_y = (cash / whole) * S.get("idle_rate", 0.02) if whole else 0
    return {
        "settings": R, "pd_table": {n: round(100 * PD[n] * R["pd_margin"], 3) for n in NOTCHES[:-1]},
        "pool": {"value": round(whole), "invested": round(tot), "cash": round(cash),
                 "rating": equiv_rating(pool_pd / R["pd_margin"]) if whole else None,
                 "in_funds": p["in_funds"],
                 "rating_no_funds": equiv_rating(pd_sum / no_funds / R["pd_margin"]) if no_funds > 0 else None,
                 "pd_no_funds": round(100 * pd_sum / no_funds, 3) if no_funds > 0 else 0,
                 "invested_rating": equiv_rating(inv_pd / R["pd_margin"]) if tot else None,
                 "pd": round(100 * pool_pd, 3), "expected_loss": round(el_sum), "expected_loss_pct": round(100 * el_sum / whole, 2) if whole else 0,
                 "yield": round(100 * (pool_y + idle_y), 2),
                 "post_tax": round(100 * ((pool_y + idle_y) * (1 - R["tax_rate"]) - el_sum / whole), 2) if whole else None},
        "target": {"rating": R["target_rating"], "post_tax": round(100 * R["target_post_tax"], 2),
                   "pre_tax_needed": round(100 * R["target_post_tax"] / (1 - R["tax_rate"]), 2)},
        "rows": rows,
        "issuers": sorted([{"name": k, "value": round(v), "pct": round(100 * v / whole, 1), "over": v > R["issuer_cap"] and k != "altGraaf deals"}
                           for k, v in issuers.items()], key=lambda x: -x["value"]),
        "buckets": [{**b, "yield": round(100 * b["yield"], 2), "pd": round(100 * b["pd"], 3), "post_tax": round(100 * b["post_tax"], 2)} for b in bk],
        "frontier": frontier,
        "plan": {"available": round(avail), "idle": p["idle_now"], "coming": coming, "items": plan,
                 "rating_after": equiv_rating(planned_pd / R["pd_margin"]) if whole else None,
                 "altgraaf_now": round(ag_now), "altgraaf_target": R["altgraaf_sleeve"]},
        "sweep": [r for r in rows if r["sweep_tip"]],
    }
