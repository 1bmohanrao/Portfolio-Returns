"""IRR (XIRR) of each bond, PTC and altGraaf deal from its actual cash flows, by type, overall,
and the return on a fixed pool of money set aside for bonds + invoice discounting."""
from datetime import date, timedelta

import engine

POOL_DEFAULT = {"pool_amount": 5500000, "pool_start": "2026-04-01", "pool_categories": ["bond", "ptc", "invoice", "fd", "policy"],
                "idle_rate": 0.02, "pool_exclude_before": "2021-01-01"}
HISTORY_FROM = "2026-04-01"      # bank credits are complete from this date (SBI statement); earlier only for some


def xirr(flows):
    """flows: [(date, amount)]; returns annual rate or None."""
    flows = sorted((f for f in flows if f[1]), key=lambda f: f[0])
    if len(flows) < 2 or not (any(a < 0 for _, a in flows) and any(a > 0 for _, a in flows)):
        return None
    t0 = flows[0][0]
    ts = [((dt - t0).days / 365.0, a) for dt, a in flows]
    f = lambda r: sum(a / (1 + r) ** t for t, a in ts)
    lo, hi = -0.99, 10.0
    if f(lo) * f(hi) > 0:
        return None
    for _ in range(200):                       # bisection: slow but never diverges
        mid = (lo + hi) / 2
        if f(lo) * f(mid) <= 0:
            hi = mid
        else:
            lo = mid
        if hi - lo < 1e-7:
            break
    return (lo + hi) / 2


def holding_flows(h, hist, today):
    """Cash flows of one holding: purchases (−), credits received (+), and what is still outstanding today (+).
    Returns (flows, basis)."""
    buys = [(date.fromisoformat(dt), -float(a)) for dt, a in (h.get("buys") or [])]
    if not buys and h.get("purchase_date") and h.get("invested"):
        buys = [(date.fromisoformat(h["purchase_date"]), -float(h["invested"]))]
    if not buys:
        return [], "no purchase date / amount"
    mine = [(date.fromisoformat(r["date"]), float(r["amount"])) for r in hist if r["holding_id"] == h["id"] and r["amount"]]
    for dt, a in h.get("sells") or []:          # sale proceeds noted from a trade, unless the bank credit is already matched
        sd, sa = date.fromisoformat(dt), float(a)
        if not any(abs((x - sd).days) <= 10 and abs(y - sa) <= 0.01 * sa for x, y in mine):
            mine.append((sd, sa))
    first_buy = min(b[0] for b in buys)
    basis = "actual cash flows"
    has_pre = any(r["holding_id"] == h["id"] and r["source"].startswith("platform schedule") for r in hist)
    if h["category"] == "invoice" and h.get("status") == "closed" and not mine and h.get("expected_net") and h.get("maturity"):
        mine = [(date.fromisoformat(h["maturity"]), float(h["expected_net"]))]
        basis = "altGraaf repayment"
    flows = buys + mine
    if first_buy < date.fromisoformat(HISTORY_FROM) and not has_pre and h["category"] != "invoice" and not engine.grows_inside(h):
        # bank history starts 1 Apr 2026: value the holding at cost on that date instead
        start = date.fromisoformat(HISTORY_FROM)
        cost = sum(-a for _, a in buys)
        flows = [(start, -cost)] + [f for f in mine if f[0] >= start]
        basis = "since 1 Apr 2026 (earlier payments not in the records)"
    if h.get("status") != "closed":
        tv = terminal_value(h, buys, mine, today)
        if tv:
            flows.append((today, tv))
            basis += " + today's value of what is still invested"
    return flows, basis


def terminal_value(h, buys, credits, today):
    """What the part still invested is worth today: cost moving toward face value by maturity
    (discount/premium spread over the life), plus interest earned since the last payment (after TDS)."""
    if engine.grows_inside(h):
        return engine.worth_on(h, today)
    cpn = h.get("coupon") or 0
    tds = (1 - engine.TDS) if h.get("tds", True) else 1
    if h["category"] == "invoice":
        inv, start = float(h.get("invested") or 0), min(b[0] for b in buys)
        return inv * (1 + cpn * max((today - start).days, 0) / 365 * tds)
    face = float(h.get("face") or 0)
    if not face:
        return 0.0
    cost = sum(-a for _, a in buys)
    if h["category"] == "ptc" or not h.get("maturity"):
        val = face
    else:
        start, mat = min(b[0] for b in buys), date.fromisoformat(h["maturity"])
        frac = min(1, max(0, (today - start).days / max((mat - start).days, 1)))
        val = face if abs(cost - face) > 0.15 * face else cost + (face - cost) * frac   # amortise discount/premium
    last = max([c[0] for c in credits] + [b[0] for b in buys])
    return val + face * cpn * max((today - last).days, 0) / 365 * tds


def report(today=None):
    today = today or date.today()
    S = {**POOL_DEFAULT, **engine.settings()}
    H = engine.load_holdings()["holdings"]
    hist = engine.load_history()
    rows, by_cat, all_flows = [], {}, []
    for h in H:
        if h["category"] not in engine.FIXED or not (h.get("buys") or h.get("invested")):
            continue
        flows, basis = holding_flows(h, hist, today)
        r = xirr(flows)
        received = sum(float(x["amount"]) for x in hist if x["holding_id"] == h["id"] and not x["source"].startswith("platform schedule"))
        if h["category"] == "invoice" and h.get("status") == "closed" and not received:
            received = float(h.get("expected_net") or 0)
        held = (today - min(f[0] for f in flows)).days if flows else 0
        if flows and held < 60 and h.get("status") != "closed":
            r = None
            basis = ("running: repaid on the due date" if h["category"] == "invoice"
                     else "held under 2 months: too early for a meaningful IRR")
        rows.append({"id": h["id"], "name": h["name"], "category": h["category"], "platform": h.get("platform"),
                     "status": h.get("status", "active"), "invested": round(sum(-a for _, a in flows if a < 0), 2),
                     "received": round(received, 2), "outstanding": h.get("face") if h.get("status") != "closed" else 0,
                     "irr": None if r is None else round(100 * r, 2),
                     "expected_irr": None if h.get("expected_irr") is None else round(100 * h["expected_irr"], 2),
                     "days": held, "basis": basis})
        if flows and (r is not None or held < 60):
            by_cat.setdefault(h["category"], []).extend(flows)
            all_flows.extend(flows)
    cats = {k: (None if (v := xirr(f)) is None else round(100 * v, 2)) for k, f in by_cat.items()}
    pool_flows = [f for k, fl in by_cat.items() if k in S["pool_categories"] for f in fl]
    combined = xirr(pool_flows)

    return {"today": today.isoformat(), "rows": rows, "by_category": cats,
            "combined": None if combined is None else round(100 * combined, 2),
            "overall": None if (o := xirr(all_flows)) is None else round(100 * o, 2),
            "pool": pool_fund(today, H, hist, S)}


# ---------------------------------------------------------------------------------------------
# The pool: one fixed sum (₹55 L) treated like your own fund. Each day it is split into money in
# investments, money in funds (Grip sweep / Infinite, liquid funds) and idle cash earning idle_rate.

def _first_buy(h):
    b = [x[0] for x in (h.get("buys") or [])] or ([h["purchase_date"]] if h.get("purchase_date") else [])
    return min(b) if b else None


def pool_members(H, S):
    cats, out = set(S["pool_categories"]), []
    for h in H:
        if h.get("pool") is False:
            continue
        if h.get("pool") or h.get("sweep"):
            out.append(h); continue
        if h["category"] not in cats:
            continue
        fb = _first_buy(h)
        if fb and fb < S["pool_exclude_before"]:
            continue
        out.append(h)
    return out


def fund_value(h):
    """(value, as-of date) of a fund holding: units × the published NAV when the unit count is recorded, otherwise
    the value last read from the platform plus the buys and part sells since."""
    import prices
    w = prices.fund_worth(h)
    if w:
        return w
    later = h.get("trades") or []
    if h.get("units"):                       # buys after the confirmed units are in `buys`, with or without a trade
        later = [b[:2] for b in h.get("buys") or [] if b[0] > (h.get("units_date") or "")] + \
                [[d, -float(a)] for d, a in h.get("sells") or [] if d > (h.get("units_date") or "")]
    return float(h.get("value") or 0) + sum(float(a) for _, a in later), h.get("value_date")


def fund_result(h, paid, value):
    """Gain or loss of a fund and its ratings. No dated purchases recorded = the gain is unknown, not zero."""
    known = bool(h.get("buys")) and paid > 0
    gain = value + sum(float(a) for _, a in (h.get("sells") or [])) - paid
    return {"gain": round(gain) if known else None, "gain_pct": round(100 * gain / paid, 2) if known else None,
            "since": min(b[0] for b in h["buys"]) if known else None,
            "riskometer": h.get("riskometer"), "stars": h.get("stars"), "stars_by": h.get("stars_by"),
            "rating_as_of": h.get("rating_as_of")}


def funds_total(funds):
    """All funds together; the gain covers only the funds whose purchases are recorded."""
    k = [f for f in funds if f["gain"] is not None]
    cost, gain = sum(f["cost"] for f in k), sum(f["gain"] for f in k)
    return {"value": sum(f["value"] for f in funds), "cost": cost, "gain": gain if k else None,
            "gain_pct": round(100 * gain / cost, 2) if cost else None}


def pool_fund(today, H, hist, S):
    ps = date.fromisoformat(S["pool_start"])
    pool, rate = float(S["pool_amount"]), float(S["idle_rate"])
    members = pool_members(H, S)
    ev = {}                                   # date -> change in idle cash
    add = lambda d, x: ev.__setitem__(d, ev.get(d, 0.0) + x)
    opening, end_value, inv_flows, notes = 0.0, 0.0, [], []
    funds, invest_val = [], 0.0
    fund_buys = []                            # (date, amount) put into funds, for the monthly picture
    mix = {}                                  # safety band -> value today
    held = []                                 # open investments and their value today
    spans = []                                # (start, end, cost) of each investment
    by_id = {}                                # what each investment has earned inside the pool, after TDS
    fresh = {}                                # date -> money brought in from outside the pool (`new_money` holdings)
    set_aside = []                            # next premiums, kept apart: not in the pool's value, idle cash or return

    # altGraaf credits not tied to a deal: give each to the closed deal it repays
    ag = [r for r in hist if r["holding_id"] == "altgraaf" and r["date"] >= S["pool_start"]]
    for h in members:
        if h.get("sweep") or h["category"] in ("mf", "etf"):
            buys = h.get("buys") or [[h.get("value_date") or today.isoformat(), h.get("value") or 0]]
            v, as_of = fund_value(h)
            cost, paid = 0.0, 0.0
            for b in buys:
                d = max(date.fromisoformat(b[0]), ps); amt = float(b[1])
                from_returns = len(b) > 2 and b[2] == "returns"
                if not from_returns:
                    add(d, -amt)
                inv_flows.append((d, -amt)); cost += amt; paid += amt
                fund_buys.append((d, amt))
            inv_flows.append((today, v)); end_value += v; by_id[h["id"]] = v - paid
            funds.append({"id": h["id"], "name": h["name"], "platform": h.get("platform"), "value": round(v),
                          "cost": round(cost), "as_of": as_of, "sweep": bool(h.get("sweep")),
                          **fund_result(h, paid, v)})
            continue
        buys = [(date.fromisoformat(d), float(a)) for d, a in (h.get("buys") or [])]
        if not buys and h.get("purchase_date") and h.get("invested"):
            buys = [(date.fromisoformat(h["purchase_date"]), float(h["invested"]))]
        rows = [r for r in hist if r["holding_id"] == h["id"] and not r["source"].startswith("platform schedule")]
        if h["category"] == "invoice" and not rows and h.get("status") == "closed" and h.get("expected_net"):
            m = next((r for r in ag if abs(float(r["amount"]) - float(h["expected_net"])) < 1.5), None)
            if m:
                ag.remove(m); rows = [m]
            elif h.get("maturity"):
                rows = [{"date": h["maturity"], "amount": h["expected_net"], "principal": h.get("invested")}]
        end = h.get("closed_on") or (h.get("maturity") if h.get("status") == "closed" else None)
        if end and end < S["pool_start"]:
            continue
        if not buys:
            # older holding with no purchase record: count it at the principal it repaid / still owes
            owed = sum(float(r["principal"] or 0) for r in rows if r["date"] >= S["pool_start"])
            if h.get("status") != "closed":
                owed += float(h.get("face") or 0)
            if not owed:
                continue
            buys = [(ps, owed)]
            notes.append(h["name"])
        pre = [(d, a) for d, a in buys if d < ps]
        post_prin = [(date.fromisoformat(r["date"]), float(r["principal"] or 0)) for r in rows
                     if S["pool_start"] <= r["date"] <= today.isoformat() and float(r["principal"] or 0)]
        o = 0.0
        if pre:
            if engine.grows_inside(h):
                o = engine.worth_on(h, ps)        # growth before the start date belongs to the time before the pool
            elif h["category"] == "ptc" or h.get("amortising"):
                # repays principal every month and older repayments are not all recorded:
                # what was still owed on the start date = owed today + principal repaid since
                o = (float(h.get("face") or 0) if h.get("status") != "closed" else 0.0) + sum(a for _, a in post_prin)
            else:
                got = sum(float(r["principal"] or 0) for r in hist if r["holding_id"] == h["id"] and r["date"] < S["pool_start"])
                o = max(0.0, sum(a for _, a in pre) - got)
            opening += o; inv_flows.append((ps, -o))
        for d, a in buys:
            if d >= ps:
                add(d, -a); inv_flows.append((d, -a))
                if h.get("new_money"):
                    add(d, a); fresh[d] = fresh.get(d, 0.0) + a
        nx = h.get("next_premium")
        if nx and h.get("status") != "closed" and not any(abs((d - date.fromisoformat(nx["due"])).days) <= 90 for d, _ in buys):
            set_aside.append({"id": h["id"], "name": h["name"], "amount": nx["amount"], "due": nx["due"]})
        cr = []
        for r in rows:
            d = date.fromisoformat(r["date"])
            if d >= ps and d <= today:
                add(d, float(r["amount"])); inv_flows.append((d, float(r["amount"]))); cr.append((d, float(r["amount"])))
        cost = o + sum(a for d, a in buys if d >= ps)
        by_id[h["id"]] = sum(a for _, a in cr) - cost
        start = max(min(d for d, _ in buys), ps)
        if h.get("status") != "closed":
            tv = terminal_value(h, [(d, -a) for d, a in buys], cr, today) or cost
            by_id[h["id"]] += tv
            end_value += tv; invest_val += tv; inv_flows.append((today, tv))
            mix[safety_band(h)] = mix.get(safety_band(h), 0.0) + tv
            held.append({"id": h["id"], "value": round(tv)})
            stop = today + timedelta(days=1)
        else:
            stop = date.fromisoformat(end) if end else (max(c[0] for c in cr) if cr else today)
        spans.append((start, stop, cost, post_prin))

    # money you moved out of the pool: settings pool_withdrawals = [{"date", "amount", "note"}]
    out = {}
    for w in S.get("pool_withdrawals") or []:
        wd = date.fromisoformat(w["date"])
        if ps <= wd <= today:
            out[wd] = out.get(wd, 0.0) + float(w["amount"])
    withdrawn = 0.0

    unmatched_ag = sum(float(r["amount"]) for r in ag)
    cash = pool - opening - 0.0
    flows = [(ps, -pool)]
    added, idle_days, idle_interest = 0.0, 0.0, 0.0
    inv_rate = xirr(inv_flows) or 0.0
    idle_cost = 0.0
    monthly = []
    d = ps
    # The pool amount is fixed. Money brought in because a purchase came before the repayments is temporary: the pool owes it
    # to you and pays it back first, from the next cash that arrives.
    owed, temp = 0.0, []                      # temp: [{"date", "amount", "back", "cleared"}]
    while d <= today:
        cash += ev.get(d, 0.0) - fresh.get(d, 0.0)
        if cash < 0:
            added += -cash; owed += -cash; flows.append((d, cash))
            temp.append({"date": d.isoformat(), "amount": round(-cash, 2), "back": 0.0, "cleared": None}); cash = 0.0
        elif owed > 0 and cash > 0:
            back = min(cash, owed)
            cash -= back; owed -= back; flows.append((d, back))
            for t in temp:                    # oldest first
                x = min(back, t["amount"] - t["back"])
                t["back"] += x; back -= x
                if not t["cleared"] and t["amount"] - t["back"] < 0.01:
                    t["cleared"] = d.isoformat()
        if d in out:                          # only money that was idle can leave; it goes back to you
            w = min(out[d], cash)
            withdrawn += w; cash -= w; flows.append((d, w))
        it = cash * rate / 365
        idle_interest += it; cash += it
        idle_days += cash
        idle_cost += cash * max(inv_rate - rate, 0) / 365
        if d.day == 1 or d == today:
            inv = sum(c - sum(x for t, x in pp if t <= d) for a, b, c, pp in spans if a <= d < b)
            # past months: money put in by then (past values are not recorded); today: the value
            fv = sum(a for t, a in fund_buys if t <= d) if d < today else sum(f["value"] for f in funds)
            monthly.append({"date": d.isoformat(), "invested": round(inv), "funds": round(fv), "idle": round(cash)})
        d += timedelta(days=1)
    nav = cash + end_value
    flows.append((today, nav))
    r = xirr(flows)
    mix["Bank / funds"] = mix.get("Bank / funds", 0.0) + cash + sum(f["value"] for f in funds)
    own = nav - owed                          # what is yours after the pool pays back what it still owes you
    sharpe = _sharpe(today, own, pool - withdrawn)
    days = max((today - ps).days, 1)
    return {"amount": pool, "start": S["pool_start"], "idle_rate": rate, "categories": S["pool_categories"],
            "exclude_before": S["pool_exclude_before"],
            "value_now": round(own), "gain": round(own - pool + withdrawn), "withdrawn": round(withdrawn), "by_id": {k: round(v, 2) for k, v in by_id.items()},
            "temp_total": round(added), "temp_owed": round(owed), "temp": [{**t, "back": round(t["back"], 2)} for t in temp],
            "irr": None if r is None else round(100 * r, 2),
            "invest_irr": round(100 * inv_rate, 2) if inv_rate else None,
            "idle_now": round(cash), "idle_avg": round(idle_days / days), "idle_interest": round(idle_interest),
            "idle_cost": round(idle_cost), "in_investments": round(invest_val), "in_funds": round(sum(f["value"] for f in funds)),
            "funds": funds, "funds_total": funds_total(funds), "set_aside": set_aside, "monthly": monthly, "members": len(members),
            "no_purchase_record": notes, "altgraaf_unmatched": round(unmatched_ag),
            "mix": [{"band": k, "value": round(v), "pct": round(100 * v / nav, 1) if nav else 0}
                    for k, v in sorted(mix.items(), key=lambda kv: BANDS.index(kv[0]) if kv[0] in BANDS else 99)],
            "sharpe": sharpe, "held": held}


def reinvest(today=None):
    """Cash to reinvest: idle cash, money in funds, what comes back in the next 30 days, and opportunities."""
    today = today or date.today()
    S = {**POOL_DEFAULT, **engine.settings()}
    H = engine.load_holdings()["holdings"]
    p = pool_fund(today, H, engine.load_history(), S)
    ids = {h["id"] for h in pool_members(H, S)}
    soon = []
    for e in engine.build_expected(H, today, today + timedelta(days=30)):
        if e["hid"] in ids and e["due"] >= today:
            h = next(x for x in H if x["id"] == e["hid"])
            soon.append({"date": e["due"].isoformat(), "name": h["name"], "platform": h.get("platform"),
                         "amount": round(e["amount"], 2), "principal": round(e.get("principal") or 0, 2)})
    soon.sort(key=lambda x: x["date"])
    opp = engine.load_json(engine.DATA / "opportunities.json", {"read_at": None, "items": []})
    return {"today": today.isoformat(), "idle_now": p["idle_now"], "idle_rate": p["idle_rate"], "funds": p["funds"], "funds_total": p["funds_total"],
            "in_funds": p["in_funds"], "coming": soon, "coming_total": round(sum(x["amount"] for x in soon)),
            "pool_irr": p["irr"], "invest_irr": p["invest_irr"], "idle_cost": p["idle_cost"], "opportunities": opp}


BANDS = ["AAA / AA (very safe)", "A (safe)", "BBB (moderate)", "Invoice deals (altGraaf)", "Unrated / unknown", "Bank fixed deposits", "Insurance policies", "Bank / funds"]


def safety_band(h):
    if h["category"] == "invoice":
        return "Invoice deals (altGraaf)"
    if h["category"] == "fd":
        return "Bank fixed deposits"
    if h["category"] == "policy":
        return "Insurance policies"
    import re
    r = (h.get("risk_rating") or h.get("rating") or "").upper().replace("(CE)", "").strip()
    r = re.sub(r"^(IND|CRISIL|ICRA|CARE|ACUITE|BWR|INFOMERICS|IVR)\s*", "", r)
    if r.startswith("AA"):
        return "AAA / AA (very safe)"
    if r.startswith("A") and not r.startswith("AA"):
        return "A (safe)"
    if r.startswith("BBB"):
        return "BBB (moderate)"
    return "Unrated / unknown"


def _sharpe(today, nav, capital, rf=0.065):
    """Keeps one pool value per month (data/pool_history.csv) and, once 6 months exist, a Sharpe-style ratio:
    (yearly return − risk-free rate) ÷ yearly ups and downs of the monthly return. rf = 6.5% (about a 1-year T-bill)."""
    import csv
    p = engine.DATA / "pool_history.csv"
    rows = list(csv.DictReader(open(p))) if p.exists() else []
    month = today.strftime("%Y-%m")
    rows = [r for r in rows if r["month"] != month] + [{"month": month, "value": f"{nav:.0f}", "capital": f"{capital:.0f}"}]
    with open(p, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["month", "value", "capital"]); w.writeheader(); w.writerows(rows)
    rets = []
    for a, b in zip(rows, rows[1:]):
        va, vb = float(a["value"]), float(b["value"])
        added = float(b["capital"]) - float(a["capital"])
        if va > 0:
            rets.append((vb - added) / va - 1)
    if len(rets) < 6:
        return {"months": len(rows), "value": None, "note": f"Needs 6 months of pool values; {len(rows)} so far (one is saved each month you open this page)."}
    import statistics
    mean, sd = statistics.mean(rets) * 12, statistics.pstdev(rets) * 12 ** 0.5
    return {"months": len(rows), "value": round((mean - rf) / sd, 2) if sd else None, "rf": rf,
            "note": "Above 1 is good, above 2 very good. Bond pools look smooth, so read it with the rating mix."}
