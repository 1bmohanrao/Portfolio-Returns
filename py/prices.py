"""Prices for the performance view. Public sources, no login:
  stocks / ETFs / REITs / InvITs : Upstox daily candles (instrument list from assets.upstox.com)
  mutual funds                   : api.mfapi.in (AMFI NAV history)"""
import gzip, json, time, urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta

import engine

CACHE = engine.DATA / "cache"
UA = {"User-Agent": "Mozilla/5.0"}


def get(url, timeout=25):
    with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=timeout) as r:
        raw = r.read()
    return gzip.decompress(raw) if raw[:2] == b"\x1f\x8b" else raw


def instruments():
    CACHE.mkdir(parents=True, exist_ok=True)
    f = CACHE / "upstox_nse.json"
    if f.exists() and time.time() - f.stat().st_mtime < 30 * 86400:
        return json.loads(f.read_text())
    arr = json.loads(get("https://assets.upstox.com/market-quote/instruments/exchange/NSE.json.gz", 90))
    sym, name = {}, {}
    for x in arr:
        if x.get("segment") != "NSE_EQ":
            continue
        sym[x.get("trading_symbol")] = x["instrument_key"]
        name[engine.norm(x.get("name"))] = [x["instrument_key"], x.get("trading_symbol"), x.get("name")]
    out = {"sym": sym, "name": name}
    f.write_text(json.dumps(out))
    return out


def series_equity(key):
    to = date.today().isoformat()
    fr = (date.today() - timedelta(days=400)).isoformat()
    k = key.replace("|", "%7C")
    j = json.loads(get(f"https://api.upstox.com/v3/historical-candle/{k}/days/1/{to}/{fr}"))
    return sorted((c[0][:10], float(c[4])) for c in j["data"]["candles"])


def series_mf(code):
    j = json.loads(get(f"https://api.mfapi.in/mf/{code}"))
    s = []
    for r in j["data"]:
        dd, mm, yy = r["date"].split("-")
        if f"{yy}-{mm}-{dd}" >= (date.today() - timedelta(days=400)).isoformat():
            s.append((f"{yy}-{mm}-{dd}", float(r["nav"])))
    return sorted(s), j["meta"].get("scheme_name")


def fund_series(codes):
    """{scheme code: [[date, NAV], ...]} from the published NAVs, read again every 6 hours. If the site cannot be
    reached the last NAVs read are used, and it is tried again after 15 minutes."""
    f = CACHE / "fund_nav.json"
    c = engine.load_json(f, {}) or {}
    now, changed = time.time(), False
    for code in {str(x) for x in codes}:
        e = c.get(code) or {}
        if now < e.get("next", 0):
            continue
        try:
            s, _ = series_mf(code)
            if not s:
                raise ValueError("no NAVs")
            c[code] = {"nav": s, "next": now + 6 * 3600}
        except Exception:
            c[code] = {"nav": e.get("nav") or [], "next": now + 900}
        changed = True
    if changed:
        CACHE.mkdir(parents=True, exist_ok=True)
        f.write_text(json.dumps(c))
    return {k: v["nav"] for k, v in c.items()}


STAMP_DUTY = 0.00005      # taken from every mutual fund purchase


def fund_worth(h, series=None):
    """(value, date) of a fund whose unit count is recorded, at the last published NAV; None without units or NAVs.
    `units` holds the units confirmed up to `units_date`. Later buys are turned into units at the NAV of the next
    working day after the bank debit (an estimate until the confirmed units are recorded) and count at the amount
    paid until that NAV is out. Later sales are taken off at the NAV of their day."""
    if not (h.get("units") and h.get("units_date") and h.get("mf_code")):
        return None
    s = series if series is not None else fund_series([h["mf_code"]]).get(str(h["mf_code"]))
    if not s:
        return None
    units, waiting = float(h["units"]), 0.0
    for b in h.get("buys") or []:
        if b[0] > h["units_date"]:
            after = [p for d, p in s if d > b[0]]
            if after:
                units += float(b[1]) * (1 - STAMP_DUTY) / after[0]
            else:
                waiting += float(b[1])
    for d, a in h.get("sells") or []:
        if d > h["units_date"]:
            units -= float(a) / (at(s, d) or s[-1][1])
    return round(max(units, 0.0) * s[-1][1] + waiting, 2), s[-1][0]


def at(series, day):
    """Last price on or before day."""
    best = None
    for dd, p in series:
        if dd <= day:
            best = p
        else:
            break
    return best


def one(h, inst):
    out = {"id": h["id"], "name": h["name"], "category": h["category"], "owner": h.get("owner", "You"),
           "platform": h.get("platform"), "base_value": h.get("value"), "base_date": h.get("value_date")}
    try:
        if h["category"] == "mf":
            if not h.get("mf_code"):
                raise ValueError("no scheme code; set one in the Portfolio tab")
            s, plan = series_mf(h["mf_code"])
            out["plan"] = plan
        else:
            key = inst["sym"].get(h.get("symbol") or "")
            if not key and h.get("search_name"):
                nn = engine.norm(h["search_name"])
                hit = next((v for k, v in inst["name"].items() if k.startswith(nn) or nn.startswith(k) and len(k) > 8), None)
                if hit:
                    key = hit[0]
                    out["plan"] = f"matched {hit[1]}"
            if not key:
                raise ValueError(f"symbol {h.get('symbol') or h.get('search_name')} not found on NSE list")
            s = series_equity(key)
        if not s:
            raise ValueError("no prices")
        last_d, last = s[-1]
        today = date.fromisoformat(last_d)
        out.update(price=last, price_date=last_d)
        for lab, days in (("r1m", 30), ("r3m", 91), ("r6m", 182), ("r1y", 365)):
            p0 = at(s, (today - timedelta(days=days)).isoformat())
            out[lab] = None if not p0 else round(100 * (last / p0 - 1), 2)
        pb = at(s, h.get("value_date") or last_d)
        if pb and h.get("value"):
            out["value_now"] = round(h["value"] * last / pb, 2)
            out["since_base_pct"] = round(100 * (last / pb - 1), 2)
        for td, ta in h.get("trades") or []:        # buys (+) and part sells (−) since the value date, at that day's price
            pt = at(s, td) or pb
            if pt:
                out["value_now"] = round((out.get("value_now") or 0) + float(ta) * last / pt, 2)
        w = fund_worth(h, s) if h["category"] == "mf" else None
        if w:                                       # the unit count is known: value it directly
            out["value_now"] = w[0]
            out["base_value"] = round((h.get("value") or 0) + sum(float(b[1]) for b in h.get("buys") or [] if b[0] > h["units_date"]), 2)
        out["spark"] = [p for _, p in s[-130:]][::3]
    except Exception as e:
        out["error"] = f"{type(e).__name__}: {e}"[:160]
    return out


def performance(force=False):
    CACHE.mkdir(parents=True, exist_ok=True)
    f = CACHE / "performance.json"
    if not force and f.exists() and time.time() - f.stat().st_mtime < 6 * 3600:
        return json.loads(f.read_text())
    H = [h for h in engine.load_holdings()["holdings"]
         if h["category"] in ("stock", "etf", "mf", "reit", "invit") and h.get("status") != "closed"]
    try:
        inst = instruments()
    except Exception as e:
        inst = {"sym": {}, "name": {}}
        err = f"Could not load the NSE instrument list: {e}"
    else:
        err = None
    with ThreadPoolExecutor(8) as ex:
        rows = list(ex.map(lambda h: one(h, inst), H))
    res = {"at": datetime.now().strftime("%Y-%m-%d %H:%M"), "rows": rows, "error": err}
    f.write_text(json.dumps(res))
    return res


def fixed_income_yield():
    """Income actually received per holding over the last 90 days of history, annualised on outstanding."""
    H = {h["id"]: h for h in engine.load_holdings()["holdings"]}
    hist = engine.load_history()
    if not hist:
        return [], None, None
    end = max(r["date"] for r in hist)
    start = (date.fromisoformat(end) - timedelta(days=91)).isoformat()
    agg = {}
    for r in hist:
        if r["date"] > start and r["holding_id"] in H:
            a = agg.setdefault(r["holding_id"], [0.0, 0.0])
            a[0] += float(r["amount"] or 0)
            a[1] += float(r["principal"] or 0)
    out = []
    for hid, (tot, pr) in agg.items():
        h = H[hid]
        if h.get("status") == "closed" or h["category"] not in engine.FIXED:
            continue
        inc = tot - pr
        base = h.get("face") or h.get("invested") or 0
        out.append({"name": h["name"], "category": h["category"], "platform": h.get("platform"),
                    "received": round(tot, 2), "income": round(inc, 2), "outstanding": base,
                    "annualised_pct": round(100 * inc * 4 / base, 2) if base and h["category"] in ("bond", "taxfree") else None})
    return sorted(out, key=lambda x: -x["received"]), start, end
