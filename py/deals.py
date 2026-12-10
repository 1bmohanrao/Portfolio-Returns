"""New-deal watch: reads the deal lists that Grip, Wint Wealth and Digifinn show WITHOUT logging in, keeps the
ones that suit idle money, and raises a Mac notification only when a suitable deal appears that was not seen before.

Read only. Nothing here logs in, stores a password, or invests.

  python3 deals.py            check now (alerts on new suitable deals)
  python3 deals.py --quiet    check now, no notification (used by the app's Refresh button)
  python3 deals.py --install  run the check every 30 minutes in the background (macOS launchd)
  python3 deals.py --uninstall

What each platform shows without logging in (checked Dec 2026):
  Digifinn    the full list of bonds for sale (public API used by its own Explore page)
  Wint Wealth the full list of bonds (embedded in the home page)
  Grip        the deals featured on its public pages (about 40 of 70+); the full list needs a login
  altGraaf    nothing: deals are shown only after login, so it is not read here
"""
import json, re, ssl, subprocess, sys, time, urllib.error, urllib.request
from datetime import date, datetime, timedelta
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import engine
from risk import NOTCHES, ASSUMED, clean_rating

LIVE = engine.DATA / "deals_live.json"       # what the app's Opportunities page shows
SEEN = engine.DATA / "deals_seen.json"       # every suitable deal already alerted on
LOG = engine.DATA / "deals_check.log"
UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) "
      "Chrome/131.0 Safari/537.36")

DEFAULTS = {"deal_min_rating": "A",        # A or better
            "deal_max_days": 95,           # "about 90 days or less" (to maturity, or to the put/call date)
            "deal_show_liquid": True,      # also list longer secured sell-anytime bonds, but only exceptional ones:
            "deal_liquid_min_rating": "A+",  # rated A+ or better
            "deal_liquid_min_yield": 12,     # and paying 12% or more
            "deal_alerts": True,
            "deal_alert_liquid": True,     # exceptional sell-anytime deals are alerted too
            "deal_ntfy_topic": "",         # iPhone push through the free ntfy app (a hard-to-guess topic name)
            "deal_email_to": ""}           # Gmail address: alerts are emailed to it from itself
KEYCHAIN_SERVICE = "ReturnsChecker-Gmail"   # the Gmail app password lives in the macOS Keychain, never in a file


def cfg():
    s = engine.settings()
    return {k: s.get(k, v) for k, v in DEFAULTS.items()}


# ---------------------------------------------------------------- fetching
def _ctx():
    try:
        import certifi
        return ssl.create_default_context(cafile=certifi.where())
    except Exception:
        return ssl.create_default_context()


def get(url, accept="text/html,application/json", extra=None):
    h = {"User-Agent": UA, "Accept": accept, "Accept-Language": "en-IN,en;q=0.9"}
    h.update(extra or {})
    req = urllib.request.Request(url, headers=h)
    try:
        with urllib.request.urlopen(req, timeout=30, context=_ctx()) as r:
            return r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"HTTP {e.code}: {e.read()[:160].decode('utf-8', 'replace')}") from None


def _days(d):
    """days from today to a date given as YYYY-MM-DD or DD/MM/YYYY"""
    if not d:
        return None
    for f in ("%Y-%m-%d", "%d/%m/%Y", "%d %b %Y"):
        try:
            return (datetime.strptime(d[:10] if f == "%Y-%m-%d" else d, f).date() - date.today()).days
        except ValueError:
            pass
    return None


def _ymd_days(t):
    """'2y, 3m' / '11m, 20d' / '23 months' -> days"""
    if not t:
        return None
    t = str(t).lower()
    y = re.search(r"(\d+)\s*y", t); m = re.search(r"(\d+)\s*m", t); d = re.search(r"(\d+)\s*d", t)
    if not (y or m or d):
        return None
    return (int(y.group(1)) * 365 if y else 0) + (int(m.group(1)) * 30 if m else 0) + (int(d.group(1)) if d else 0)


def fetch_digifinn():
    base = "https://prod-api.digifinn.com/retail/partner/api/v1/partner/public/bonds?limit=100"
    hdr = {"Origin": "https://app.digifinn.com", "Referer": "https://app.digifinn.com/"}
    j = json.loads(get(base, "application/json, text/plain, */*", hdr))      # the site allows at most 100 a page
    rows = j.get("data", [])
    total = (j.get("meta") or {}).get("total_items") or 0
    while len(rows) < total:
        try:
            more = json.loads(get(f"{base}&offset={len(rows)}", "application/json, text/plain, */*", hdr)).get("data") or []
        except Exception:
            break
        if not more or more[0].get("isin") == rows[0].get("isin"):
            break
        rows += more
    out = []
    for b in rows:
        if b.get("sold_out") or b.get("transaction_type") not in (None, "BUY"):
            continue
        days = _ymd_days(b.get("tenure"))
        if days is None:
            days = _days(b.get("put_date") or b.get("call_date") or b.get("maturity_date"))
        out.append({"platform": "Digifinn", "id": f"digifinn:{b.get('isin')}:{b.get('partner_stocksheet_id')}",
                    "name": b.get("issuer_name"), "isin": b.get("isin"), "rating": b.get("rating"),
                    "rated_by": b.get("rating_agency"), "yield": _f(b.get("yield")), "days": days,
                    "tenure": b.get("tenure"), "maturity": b.get("maturity_date"),
                    "secured": (b.get("security_type") or "").lower() == "secured", "sell_anytime": False,
                    "min_invest": b.get("min_amount_value") or b.get("min_amount"), "payout": b.get("payout_frequency") or b.get("payout_type"),
                    "kind": "Bond", "left": b.get("available_quantity"),
                    "url": f"https://app.digifinn.com/bonds/issues/{b.get('partner_stocksheet_id')}"})
    return out


def _next_f_text(html):
    s = []
    for m in re.finditer(r'self\.__next_f\.push\(\[1,("(?:[^"\\]|\\.)*")\]\)', html):
        try:
            s.append(json.loads(m.group(1)))
        except ValueError:
            pass
    return "".join(s)


def _json_array_after(s, key):
    """every JSON array that follows "key":[ in s"""
    out, i = [], -1
    while True:
        i = s.find(f'"{key}":[', i + 1)
        if i < 0:
            return out
        try:
            arr, _ = json.JSONDecoder().raw_decode(s[i + len(key) + 3:])
            out.append(arr)
        except ValueError:
            pass


def fetch_wint():
    html = get("https://www.wintwealth.com/")
    arrs = _json_array_after(_next_f_text(html), "assetsData")
    if not arrs:
        raise RuntimeError("Wint page changed or was blocked (no bond list found)")
    seen, out = set(), []
    for a in (x for arr in arrs for x in arr if isinstance(x, dict) and x.get("isin")):
        if a["isin"] in seen or a.get("status") not in (None, "CURRENT") or not a.get("isPublic", True):
            continue
        seen.add(a["isin"])
        if (a.get("totalUnitsLeftInInventory") or 0) <= 0:
            continue
        y = a.get("reportedXirr") or a.get("targetXirr")
        y = y * 100 if y and y < 1 else y
        nat = (a.get("securityNature") or "")
        out.append({"platform": "Wint Wealth", "id": f"wint:{a['isin']}", "name": a.get("productName"), "isin": a["isin"],
                    "rating": a.get("bondRating"), "rated_by": a.get("bondRatingAgency"), "yield": _f(y),
                    "days": _days(a.get("maturityDate")), "tenure": a.get("timeLeftForMaturity"), "maturity": a.get("maturityDate"),
                    "secured": "secured" in nat.lower() and "unsecured" not in nat.lower(),
                    "sell_anytime": not a.get("sellBlocked"), "min_invest": a.get("currentPrice"),
                    "payout": a.get("interestRepayment"), "kind": a.get("productType") or "Bond",
                    "left": a.get("totalUnitsLeftInInventory"), "url": "https://www.wintwealth.com/bonds/listing/"})
    return out


GRIP_PAGES = ["/bonds", "/bonds/short-term-bonds", "/corporate-bonds", "/bonds/aaa-rated-bonds", "/bonds/aa-rated-bonds",
              "/bonds/explore", "/invoicex", "/sell-anytime", "/loanx", "/baskets", "/quick-start"]
GRIP_SKIP = ("High Yield FDs", "Mutual Funds", "FDs")


def fetch_grip():
    found, errs = {}, []
    for p in GRIP_PAGES:
        try:
            html = get("https://www.gripinvest.in" + p)
            m = re.search(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', html, re.S)
            if not m:
                continue
            stack = [json.loads(m.group(1)).get("props")]
            while stack:
                o = stack.pop()
                if isinstance(o, list):
                    stack.extend(o)
                elif isinstance(o, dict):
                    if o.get("assetID") is not None and o.get("financeProductType"):
                        found[o["assetID"]] = o
                    else:
                        stack.extend(o.values())
        except Exception as e:
            errs.append(f"{p}: {e}")
    if not found:
        raise RuntimeError("Grip pages gave no deals. " + "; ".join(errs[:2]))
    out = []
    for a in found.values():
        if a.get("financeProductType") in GRIP_SKIP or a.get("assetStatus") not in (None, "active"):
            continue
        md = a.get("assetMappingData") or {}
        mat = md.get("maturityDate") or md.get("dateOfMaturity")
        days = _days(mat)
        if days is None and str(a.get("tenure") or "").isdigit():
            days = int(a["tenure"]) * 30
        tags = a.get("perkTags") or []
        out.append({"platform": "Grip", "id": f"grip:{a['assetID']}", "name": a.get("partnerName"),
                    "isin": a.get("isinNumber"), "rating": md.get("rating") or a.get("rating"), "rated_by": md.get("ratedBy"),
                    "yield": _f(a.get("irr")), "days": days, "tenure": None, "maturity": mat,
                    "secured": bool(md.get("securityCover")), "sell_anytime": "Sell Anytime" in tags,
                    "min_invest": a.get("minInvestmentAmount"), "payout": md.get("couponInterestReturnFrequency") or md.get("interestReturnFrequency"),
                    "kind": a.get("productSubcategory") or a.get("financeProductType"), "left": None,
                    "url": "https://www.gripinvest.in/assets/bonds?filter=all"})
    return out


FETCHERS = {"Digifinn": fetch_digifinn, "Wint Wealth": fetch_wint, "Grip": fetch_grip}
COVERAGE = {"Digifinn": "full list, no login needed", "Wint Wealth": "full list, no login needed",
            "Grip": "only the deals Grip features publicly (about half); the rest need a login",
            "altGraaf": "not readable: deals appear only after an OTP login. Turn on new-deal notifications in the altGraaf app instead"}


def _f(x):
    try:
        return round(float(x), 2)
    except (TypeError, ValueError):
        return None


# ---------------------------------------------------------------- judging
def notch(r, kind=""):
    n = clean_rating(r)
    if n:
        return n, False
    return (ASSUMED["invoice"] if "invoice" in (kind or "").lower() else ASSUMED["unrated"]), True


def judge(d, c):
    n, assumed = notch(d.get("rating"), d.get("kind"))
    d["notch"], d["rating_assumed"] = n, assumed
    ok_rating = NOTCHES.index(n) <= NOTCHES.index(clean_rating(c["deal_min_rating"]) or "A")
    ok_liq_rating = NOTCHES.index(n) <= NOTCHES.index(clean_rating(c["deal_liquid_min_rating"]) or "A+")
    days = d.get("days")
    if ok_rating and days is not None and 0 < days <= c["deal_max_days"]:
        d["fit"] = "short"
    elif (c["deal_show_liquid"] and ok_liq_rating and d.get("secured") and d.get("sell_anytime")
          and not assumed and (d.get("yield") or 0) >= c["deal_liquid_min_yield"]):
        d["fit"] = "liquid"
    else:
        d["fit"] = None
    return d


# ---------------------------------------------------------------- alerting
def _keychain_password(email):
    try:
        r = subprocess.run(["security", "find-generic-password", "-s", KEYCHAIN_SERVICE, "-a", email, "-w"],
                           capture_output=True, text=True, timeout=10)
        return r.stdout.strip() if r.returncode == 0 else None
    except Exception:
        return None


def save_email_setup(email, app_password=None):
    """Keeps the address in settings and the 16-letter Gmail app password in the Keychain."""
    email = (email or "").strip()
    s = engine.settings()
    s["deal_email_to"] = email
    engine.save_settings(s)
    if email and app_password:
        pw = re.sub(r"\s", "", app_password)
        r = subprocess.run(["security", "add-generic-password", "-U", "-s", KEYCHAIN_SERVICE, "-a", email, "-w", pw],
                           capture_output=True, text=True, timeout=10)
        if r.returncode:
            raise ValueError("Could not save the password in the Keychain: " + (r.stderr.strip() or str(r.returncode)))
    return {"email": email, "email_ready": bool(email and _keychain_password(email))}


def set_ntfy(on):
    import secrets
    s = engine.settings()
    s["deal_ntfy_topic"] = (s.get("deal_ntfy_topic") or f"rc-deals-{secrets.token_hex(6)}") if on else ""
    engine.save_settings(s)
    return s["deal_ntfy_topic"]


def send_email(subject, html, text):
    to = cfg()["deal_email_to"]
    pw = _keychain_password(to) if to else None
    if not (to and pw):
        return "email not set up"
    import smtplib
    from email.message import EmailMessage
    m = EmailMessage()
    m["Subject"], m["From"], m["To"] = subject, f"Returns Checker <{to}>", to
    m.set_content(text)
    m.add_alternative(html, subtype="html")
    with smtplib.SMTP_SSL("smtp.gmail.com", 465, context=_ctx(), timeout=30) as sm:
        sm.login(to, pw)
        sm.send_message(m)
    return "sent"


def send_ntfy(title, text, click):
    topic = cfg()["deal_ntfy_topic"]
    if not topic:
        return "push not set up"
    req = urllib.request.Request(f"https://ntfy.sh/{topic}", data=text.encode(),
                                 headers={"Title": title.encode("ascii", "ignore").decode(), "Click": click,
                                          "Tags": "moneybag", "Priority": "high", "User-Agent": UA})
    urllib.request.urlopen(req, timeout=15, context=_ctx()).read()
    return "sent"


def notify(title, text, deals_list=()):
    """Mac notification + iPhone push (ntfy) + Gmail. Each one is tried on its own; returns what happened."""
    res = {}
    try:
        subprocess.run(["osascript", "-e", f'display notification {json.dumps(text)} with title {json.dumps(title)} sound name "Glass"'],
                       timeout=10, capture_output=True)
        res["mac"] = "shown"
    except Exception as e:
        res["mac"] = f"failed: {e}"
    click = deals_list[0]["url"] if deals_list else "https://app.digifinn.com/explore"
    try:
        res["iphone"] = send_ntfy(title, text, click)
    except Exception as e:
        res["iphone"] = f"failed: {e}"
    rows = "".join(f"<tr><td>{d['platform']}</td><td><a href=\"{d['url']}\">{d['name']}</a></td><td>{d['notch']}</td>"
                   f"<td>{d['yield']}%</td><td>{d['days']} days</td><td>{'secured' if d.get('secured') else 'unsecured'}"
                   f"{' · sell anytime' if d.get('sell_anytime') else ''}</td></tr>" for d in deals_list)
    html = (f"<p>{text}</p>" + (f"<table border=1 cellpadding=6 style='border-collapse:collapse'><tr><th>Platform</th><th>Issuer</th>"
            f"<th>Rating</th><th>Yield</th><th>Money back in</th><th></th></tr>{rows}</table>" if rows else "") +
            "<p style='color:#666'>From your Portfolio Returns Checker (read only). Open the deal on the platform and read its offer document before investing. "
            "All deals: open the app on your Mac → ⑧ New deals.</p>")
    plain = text + "\n\n" + "\n".join(f"{d['platform']}: {d['name']} {d['notch']} {d['yield']}% {d['days']} days {d['url']}" for d in deals_list)
    try:
        res["gmail"] = send_email(title, html, plain)
    except Exception as e:
        res["gmail"] = f"failed: {type(e).__name__}: {e}"[:200]
    return res


def test_alert():
    return notify("Test: deal alerts work", "This is a test from your Returns Checker. Real alerts look like this, with the deal's name, rating, yield and days.")


def _log(msg):
    with open(LOG, "a") as f:
        f.write(f"{datetime.now():%Y-%m-%d %H:%M} {msg}\n")
    try:  # keep the log short
        lines = LOG.read_text().splitlines()
        if len(lines) > 400:
            LOG.write_text("\n".join(lines[-300:]) + "\n")
    except Exception:
        pass


def check(alert=True):
    c = cfg()
    deals, status = [], {}
    for name, fn in FETCHERS.items():
        try:
            got = fn()
            status[name] = {"ok": True, "count": len(got), "coverage": COVERAGE[name]}
            deals += got
        except Exception as e:
            status[name] = {"ok": False, "error": f"{type(e).__name__}: {e}"[:300], "coverage": COVERAGE[name]}
    status["altGraaf"] = {"ok": None, "coverage": COVERAGE["altGraaf"]}
    for d in deals:
        judge(d, c)
    fits = [d for d in deals if d["fit"]]
    seen = engine.load_json(SEEN, {})
    now = datetime.now().isoformat(timespec="minutes")
    first_run = not SEEN.exists()
    new = [d for d in fits if d["id"] not in seen]
    for d in fits:
        d["first_seen"] = seen.get(d["id"], {}).get("first_seen", now)
        d["new"] = d["id"] not in seen or (datetime.now() - datetime.fromisoformat(d["first_seen"])) < timedelta(days=2)
        seen.setdefault(d["id"], {"first_seen": now, "name": d["name"], "platform": d["platform"], "fit": d["fit"]})
    SEEN.write_text(json.dumps(seen, indent=1))
    fits.sort(key=lambda d: (d["fit"] != "short", not d["new"], NOTCHES.index(d["notch"]), -(d["yield"] or 0)))
    out = {"checked_at": now, "criteria": c, "status": status, "deals": fits,
           "counts": {"read": len(deals), "short": sum(d["fit"] == "short" for d in fits), "liquid": sum(d["fit"] == "liquid" for d in fits)}}
    LIVE.write_text(json.dumps(out, indent=1, default=str))
    to_alert = [d for d in new if d["fit"] == "short" or c["deal_alert_liquid"]]
    if alert and c["deal_alerts"] and to_alert and not first_run:
        top = to_alert[0]
        more = f" (+{len(to_alert) - 1} more)" if len(to_alert) > 1 else ""
        sent = notify("New deal for idle money",
                      f"{top['platform']}: {top['name']} · {top['notch']} · {top['yield']}% · {top['days']} days{more}", to_alert)
        _log(f"alerted: {sent}")
    bad = [k for k, v in status.items() if v.get("ok") is False]
    _log(f"read {len(deals)}, suitable {len(fits)}, new {len(new)}{' (first run, no alert)' if first_run and new else ''}"
         f"{', failed: ' + ', '.join(bad) if bad else ''}")
    return out


# ---------------------------------------------------------------- background job
LABEL = "com.returnschecker.deals"
PLIST = Path.home() / "Library/LaunchAgents" / f"{LABEL}.plist"


def install(minutes=30):
    py = sys.executable
    PLIST.parent.mkdir(parents=True, exist_ok=True)
    PLIST.write_text(f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
 <key>Label</key><string>{LABEL}</string>
 <key>ProgramArguments</key><array><string>{py}</string><string>{HERE / 'deals.py'}</string></array>
 <key>WorkingDirectory</key><string>{HERE}</string>
 <key>StartInterval</key><integer>{minutes * 60}</integer>
 <key>RunAtLoad</key><true/>
 <key>StandardOutPath</key><string>{engine.DATA / 'deals_launchd.log'}</string>
 <key>StandardErrorPath</key><string>{engine.DATA / 'deals_launchd.log'}</string>
</dict></plist>
""")
    subprocess.run(["launchctl", "unload", str(PLIST)], capture_output=True)
    r = subprocess.run(["launchctl", "load", "-w", str(PLIST)], capture_output=True, text=True)
    print(f"Deal check runs every {minutes} minutes" + (f" (launchctl said: {r.stderr.strip()})" if r.stderr.strip() else "."))


def uninstall():
    subprocess.run(["launchctl", "unload", "-w", str(PLIST)], capture_output=True)
    PLIST.unlink(missing_ok=True)
    print("Deal check stopped.")


if __name__ == "__main__":
    a = sys.argv[1:]
    if "--install" in a:
        install()
    elif "--uninstall" in a:
        uninstall()
    else:
        r = check(alert="--quiet" not in a)
        for k, v in r["status"].items():
            print(f"{k:12} {'ok, ' + str(v['count']) + ' deals' if v.get('ok') else ('not read' if v.get('ok') is None else 'FAILED ' + v['error'])}")
        for d in r["deals"]:
            print(f"  [{d['fit']:6}] {'NEW ' if d['new'] else ''}{d['platform']:11} {d['name'][:40]:40} {d['notch']:4} {d['yield']}%  {d['days']} days")
