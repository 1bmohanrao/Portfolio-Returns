"""Buys and sells added the moment they happen (from the iPhone or the Mac), without waiting for the monthly
platform read. A trade can come from a pasted broker/platform SMS or email, or from the quick form.

Each saved trade updates the holdings at once and is written as one block to a trades file, so the other device
can take it in:
  - Mac: appends to iCloud Drive/Shortcuts/portfolio_trades.txt itself, and reads that file (plus any trade-*.txt
    the iPhone saved there) every time the portfolio is opened.
  - iPhone: shares a small trade-*.txt file (Save to Files -> iCloud Drive -> Shortcuts), and reads the Mac's file
    with "Update from iCloud". An iPhone Shortcuts automation can also append broker SMSes to portfolio_trades.txt;
    those are shown for review, never added blindly.
Every trade has an id, so taking in the same file twice changes nothing. Standard library only."""
import hashlib, json, re
from datetime import date, datetime, timedelta
from pathlib import Path

import engine

JOURNAL = engine.DATA / "trades.json"           # {"applied": {id: trade}, "seen": [hash of raw SMS dealt with]}
ICLOUD_DIR = engine.SMS_ICLOUD.parent            # iCloud Drive/Shortcuts (Mac path)
ICLOUD_FILE = ICLOUD_DIR / "portfolio_trades.txt"
EQUITY = ("stock", "etf", "mf", "reit", "invit")
FIXED = engine.FIXED
BLOCK = re.compile(r"^\s*={3,}\s*(.*)$", re.M)

PLATFORMS = [("altGraaf", r"alt\s*graaf|texterity|altsmart|altarmour|IDPS\d"), ("Grip", r"\bgrip\b"),
             ("Wint Wealth", r"\bwint\b"), ("Digifinn", r"digifinn"), ("Stable Money", r"stable\s*money"),
             ("Zerodha", r"zerodha|\bkite\b|coin by zerodha"), ("360 ONE", r"360\s*one|iifl wealth"),
             ("Groww", r"\bgroww\b"), ("Upstox", r"upstox"), ("Jiraaf", r"jiraaf"), ("Aspero", r"aspero"),
             ("Tap Invest", r"tap\s*invest"), ("IndiaBonds", r"indiabonds"), ("Golden Pi", r"golden\s*pi")]
BUY_W = r"\b(bought|buy|purchased?|invested|investment (?:of|in|is|has)|allotted|allotment|subscribed|subscription|credited to your demat|credit(?:ed)? in your demat|order (?:executed|placed|confirmed)|units? allotted|successfully invested|sip)\b"
SELL_W = r"\b(sold|sell|sale|redeemed|redemption|debited from your demat|debit(?:ed)? (?:from|in) your demat|withdrawn|withdrawal|exited|exit)\b"
AMT = re.compile(r"(?:INR|Rs\.?|₹)\s*([\d,]+(?:\.\d{1,2})?)", re.I)
MON = {m: i for i, m in enumerate(["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)}


# ---------- journal ----------
def journal():
    j = engine.load_json(JOURNAL, None) or {}
    j.setdefault("applied", {}); j.setdefault("seen", [])
    return j


def save_journal(j):
    JOURNAL.write_text(json.dumps(j, indent=1, ensure_ascii=False))


def raw_key(text):
    return hashlib.sha1(re.sub(r"\s+", " ", text).strip().lower().encode()).hexdigest()[:16]


# ---------- reading an SMS or email ----------
def _dates(text):
    """Every date written in the text, in order: 10/12/2026, 10-12-26, 10 Dec 2026, Dec 10, 2026, 2026-12-10, 10DEC26."""
    out = []
    for m in re.finditer(r"(?<!\d)(\d{4})-(\d{1,2})-(\d{1,2})(?!\d)", text):
        out.append((m.start(), m.group(1), m.group(2), m.group(3)))
    for m in re.finditer(r"(?<![\d/.-])(\d{1,2})[/.-](\d{1,2})[/.-](\d{2,4})(?!\d)(?![/.-]\d)", text):
        out.append((m.start(), m.group(3), m.group(2), m.group(1)))
    for m in re.finditer(r"(?<![\dA-Za-z])(\d{1,2})(?:st|nd|rd|th)?[\s-]*([A-Za-z]{3})[a-z]*[\s,'-]*(\d{2,4})(?!\d)", text):
        if m.group(2).lower() in MON:
            out.append((m.start(), m.group(3), MON[m.group(2).lower()], m.group(1)))
    for m in re.finditer(r"\b([A-Za-z]{3})[a-z]*\.?\s+(\d{1,2})(?:st|nd|rd|th)?,?\s+(\d{4})", text):
        if m.group(1).lower() in MON:
            out.append((m.start(), m.group(3), MON[m.group(1).lower()], m.group(2)))
    res = []
    for pos, y, mo, dd in sorted(out):
        y = int(y); y = y + 2000 if y < 100 else y
        try:
            res.append((pos, date(y, int(mo), int(dd))))
        except ValueError:
            pass
    return res


def _num(s):
    return float(s.replace(",", ""))


def parse(text, today=None):
    """Best guess of one trade from a broker / platform SMS or email. Every field can be corrected in the form."""
    today = today or date.today()
    t = " ".join((text or "").split())
    low = t.lower()
    g = {"side": None, "platform": None, "category": None, "name": None, "amount": None, "date": today.isoformat(),
         "units": None, "price": None, "coupon": None, "maturity": None, "deal_id": None, "isin": None, "symbol": None,
         "payout_freq": None, "found": []}
    b, s = re.search(BUY_W, low), re.search(SELL_W, low)
    if b or s:
        g["side"] = "sell" if s and (not b or s.start() < b.start()) else "buy"
        g["found"].append("buy or sell")
    for name, pat in PLATFORMS:
        if re.search(pat, t, re.I):
            g["platform"] = name; g["found"].append("platform"); break
    m = re.search(r"\b(IDPS\d{3,})\b", t, re.I)
    if m:
        g["deal_id"] = m.group(1).upper(); g["category"] = "invoice"; g["platform"] = "altGraaf"
    m = re.search(r"\b(IN[EF0-9][A-Z0-9]{8}\d)\b", t)
    if m:
        g["isin"] = m.group(1); g["found"].append("ISIN")
    # amounts: prefer the one next to invest/amount/value words; else the largest
    amts = [(mm.start(), _num(mm.group(1))) for mm in AMT.finditer(t)]
    if amts:
        near = [a for p, a in amts if re.search(r"(invest|amount|value|principal|consideration|total|paid|of)\W*$", low[max(0, p - 30):p])]
        g["amount"] = round(near[0] if near else max(a for _, a in amts), 2); g["found"].append("amount")
    m = re.search(r"(?:bought|sold|buy|sell)\s+(\d[\d,]*)\s+(?!%)", low) or re.search(r"(\d[\d,]*(?:\.\d+)?)\s*(?:shares?|units?|qty|quantity|nos\.?|debentures?|bonds?|ncds?)\b", low) or \
        re.search(r"\b(?:qty|quantity|units?)\s*[:\-]?\s*(\d[\d,]*(?:\.\d+)?)", low)
    if m:
        g["units"] = _num(m.group(1)); g["found"].append("units")
    m = re.search(r"(?:@|at (?:a )?(?:price of )?|price[:\s]+|nav (?:of )?)\s*(?:rs\.?|inr|₹)?\s*([\d,]+(?:\.\d+)?)(?![\d.]|\s*%)", low)
    if m:
        g["price"] = _num(m.group(1))
        if g["amount"] is None and g["units"]:
            g["amount"] = round(g["price"] * g["units"], 2)
    m = re.search(r"(\d{1,2}(?:\.\d{1,3})?)\s*%\s*(?:p\.?a\.?|xirr|irr|yield|coupon|return|interest|per annum)?", low)
    if m and 3 <= float(m.group(1)) <= 30:
        g["coupon"] = float(m.group(1)); g["found"].append("rate")
    ds = _dates(t)
    if ds:
        mat = [d for p, d in ds if re.search(r"(matur|due|repay|redemption|tenure|until|till|end)", low[max(0, p - 40):p])]
        other = [d for p, d in ds if d not in mat]
        if mat:
            g["maturity"] = mat[0].isoformat(); g["found"].append("maturity")
        if other:
            g["date"] = min(other, key=lambda d: abs((d - today).days)).isoformat()
    m = re.search(r"(\d{1,4})\s*days?\b", low)
    if m and not g["maturity"] and re.search(r"tenure|days? deal|for \d+ days|in \d+ days", low):
        g["maturity"] = (date.fromisoformat(g["date"]) + timedelta(days=int(m.group(1)))).isoformat(); g["found"].append("maturity")
    if re.search(r"\bmonthly\b", low): g["payout_freq"] = "monthly"
    elif re.search(r"\bquarterly\b", low): g["payout_freq"] = "quarterly"
    # what was bought
    if not g["category"]:
        if re.search(r"\b(mutual fund|folio|nav|units? allotted|sip|amfi|cams|kfin)", low): g["category"] = "mf"
        elif re.search(r"\breit\b", low): g["category"] = "reit"
        elif re.search(r"\binvit\b", low): g["category"] = "invit"
        elif re.search(r"\b(ptc|sdi|securiti[sz]ed)\b", low): g["category"] = "ptc"
        elif re.search(r"\b(ncd|bond|debenture|coupon)\b", low) or g["platform"] in ("Grip", "Wint Wealth", "Digifinn", "Stable Money", "Jiraaf", "Aspero", "IndiaBonds", "Golden Pi"):
            g["category"] = "bond"
        elif re.search(r"\betf\b|bees\b", low): g["category"] = "etf"
        elif g["units"] or re.search(r"\b(shares?|equity|nse|bse|demat)\b", low): g["category"] = "stock"
    m = re.search(r"(?i:bought|sold|buy|sell|purchased?)\s+(?:\d[\d,]*\s+)?(?i:shares?\s+of\s+|units?\s+of\s+|qty\s+)?([A-Z][A-Z0-9&\-]{1,19})\b", t)
    if m and m.group(1) not in ("INR", "RS", "NSE", "BSE", "CDSL", "NSDL"):
        g["symbol"] = m.group(1); g["found"].append("symbol")
    m = next((x for x in re.finditer(r"\b(?:in|of|for|into)\s+(?:the\s+)?(?:deal\s+|bond\s+|scheme\s+|fund\s+)?([A-Z][A-Za-z0-9&.\-]*(?:\s+[A-Z0-9][A-Za-z0-9&.%\-]*){0,5})", t)
              if not re.match(r"(INR|Rs|RS|Your|NSE|BSE)\b", x.group(1))), None)
    if g["deal_id"]:
        pr = re.search(r"\b(alt(?:smart|armour|pro|safe|plus))\b", t, re.I)
        g["name"] = f"altGraaf {g['deal_id']}" + (f" ({pr.group(1)[:3].lower() + pr.group(1)[3:].capitalize()})" if pr else "")
    elif m:
        g["name"] = m.group(1).strip(" .,")
    elif g["symbol"]:
        g["name"] = g["symbol"]
    g["match"] = match(g)
    if g["match"]:
        h = next(x for x in engine.load_holdings()["holdings"] if x["id"] == g["match"])
        g["category"], g["platform"] = h["category"], g["platform"] or h.get("platform")
    return g


def match(g, H=None):
    """The holding a trade is about: by deal ID, ISIN or symbol, else by name words on the same platform."""
    H = H if H is not None else engine.load_holdings()["holdings"]
    act = [h for h in H if h.get("status") != "closed"]
    for k, hk in (("deal_id", "deal_id"), ("isin", "isin"), ("symbol", "symbol")):
        v = (g.get(k) or "").upper()
        if v:
            h = next((h for h in act if (h.get(hk) or "").upper() == v), None)
            if h:
                return h["id"]
    if g.get("deal_id"):
        return None                                   # a new altGraaf deal
    words = {w for w in re.findall(r"[A-Z0-9]{3,}", (g.get("name") or "").upper()) if w not in ("LTD", "LIMITED", "THE", "FUND", "PLAN", "GROWTH", "DIRECT")}
    best, score = None, 0
    for h in act:
        if g.get("platform") and h.get("platform") and g["platform"] != h["platform"] and h.get("demat") != g["platform"]:
            continue
        hw = set(re.findall(r"[A-Z0-9]{3,}", h["name"].upper()))
        sc = len(words & hw)
        if sc > score:
            best, score = h["id"], sc
    return best if score >= 1 and (score >= 2 or len(words) <= 2) else None


# ---------- applying a trade ----------
def new_id():
    return datetime.now().strftime("%Y%m%d%H%M%S") + "-" + hashlib.sha1(str(datetime.now().timestamp()).encode()).hexdigest()[:4]


def _keywords(h, H):
    if h.get("keywords"):
        return h["keywords"]
    if h["category"] == "invoice" or h.get("platform") == "altGraaf":
        return ["TEXTERITY", "ALTGRAAF", "RTGS UTR NO IDFBR"]
    words = [w for w in re.findall(r"[A-Za-z]{3,}", h.get("name", "")) if w.upper() not in ("LTD", "LIMITED", "THE", "BOND", "NCD", "SDI", "PTC")]
    return [" ".join(words[:2]).upper()] if words else []


def apply(tr, source="this device"):
    """Change the holdings for one trade. Returns {"status": "added"|"already"|..., "holding": ...}."""
    j = journal()
    tid = tr.get("id") or new_id()
    tr["id"] = tid
    if tid in j["applied"]:
        return {"status": "already", "id": tid}
    side, amt, when = tr.get("side"), float(tr.get("amount") or 0), tr.get("date") or date.today().isoformat()
    date.fromisoformat(when)
    if side not in ("buy", "sell"):
        raise ValueError("Say whether it was a buy or a sell.")
    if amt <= 0:
        raise ValueError("Enter the amount.")
    data = engine.load_holdings()
    H = data["holdings"]
    if any(h.get("trade_id") == tid for h in H):
        j["applied"][tid] = tr; save_journal(j)
        return {"status": "already", "id": tid}
    h = next((x for x in H if x["id"] == tr.get("hid")), None) if tr.get("hid") else None
    if tr.get("hid") and not h:
        # the other device made this holding with a trade we have not seen: find it by its trade id or name
        h = next((x for x in H if x.get("name") == (tr.get("holding") or {}).get("name") and x.get("status") != "closed"), None)
    stamp = f"{when}: {side} ₹{amt:,.0f} ({source})"
    if side == "buy" and not h:
        n = dict(tr.get("holding") or {})
        if not n.get("name") or not n.get("category"):
            raise ValueError("Give the new investment a name and a type.")
        n.update(platform=n.get("platform") or tr.get("platform") or "", trade_id=tid, purchase_date=when, buys=[[when, amt]])
        n.pop("id", None)
        if n["category"] in EQUITY:
            n.update(value=amt, value_date=when)
            if n["category"] in ("reit", "invit"):
                n.setdefault("payout", {"freq": "quarterly-distribution"})
        else:
            n["invested"] = amt
            n["face"] = float(n.get("face") or amt)
            if n["category"] == "invoice":
                n["payout"] = {"freq": "bullet"}
                n["demat"] = n.get("demat") or "—"; n["rating"] = n.get("rating") or "Unrated"
            n.setdefault("payout", {"freq": "monthly"})
            if n.get("coupon") and not n.get("expected_irr"):
                n["expected_irr"] = n["coupon"]
        n["keywords"] = _keywords(n, H)
        n["notes"] = (n.get("notes") or "") + ("; " if n.get("notes") else "") + "added from a trade " + stamp
        out = engine.upsert_holding(n)
        status = "added"
    elif side == "buy":
        h.setdefault("buys", [])
        if h["category"] in EQUITY:
            if not h["buys"] and h.get("value"):
                h["buys"].append([h.get("value_date") or when, h["value"]])
            h.setdefault("trades", []).append([when, amt])
        else:
            if not h["buys"] and h.get("invested") and h.get("purchase_date"):
                h["buys"].append([h["purchase_date"], h["invested"]])
            h["invested"] = round(float(h.get("invested") or 0) + amt, 2)
            h["face"] = round(float(h.get("face") or 0) + float(tr.get("face") or amt), 2)
        h["buys"].append([when, amt])
        h["notes"] = ((h.get("notes") or "") + "; bought more " + stamp).lstrip("; ")
        engine.save_holdings(data, "buy", {**h, "trade": tid})
        out, status = h, "bought more"
    else:
        if not h:
            raise ValueError("Pick the investment that was sold.")
        h.setdefault("sells", []).append([when, amt])
        if tr.get("all", True):
            h["status"] = "closed"; h["closed_on"] = when
            h["closed_reason"] = f"sold for ₹{amt:,.0f} ({source})"
            status = "sold"
        else:
            if h["category"] in EQUITY:
                h.setdefault("trades", []).append([when, -amt])
            else:
                f = float(tr.get("face") or amt)
                old = float(h.get("face") or 0) or 1
                k = max(0.0, 1 - f / old)
                h["face"] = round(old * k, 2)
                if h.get("invested"):
                    h["invested"] = round(float(h["invested"]) * k, 2)
            h["notes"] = ((h.get("notes") or "") + "; sold part " + stamp).lstrip("; ")
            status = "sold part"
        engine.save_holdings(data, "sell", {**h, "trade": tid})
        out = h
    j = journal()
    j["applied"][tid] = {**tr, "applied_at": datetime.now().strftime("%Y-%m-%d %H:%M"), "made": out["id"]}
    if tr.get("raw"):
        k = raw_key(tr["raw"])
        if k not in j["seen"]:
            j["seen"].append(k)
    save_journal(j)
    return {"status": status, "id": tid, "holding": out}


def block(tr, who):
    t = {k: v for k, v in tr.items() if k not in ("raw", "made", "applied_at") and v not in (None, "", [])}
    return f"=== {datetime.now():%Y-%m-%d %H:%M} | trade from {who}\nTRADE {json.dumps(t, ensure_ascii=False)}\n"


def add(tr, on_mac=False):
    """Save a trade from the form: apply it here and give back the text block for the other device."""
    r = apply(tr, "Mac" if on_mac else "iPhone")
    j = journal()
    b = block(j["applied"].get(r["id"], tr), "Mac" if on_mac else "iPhone")
    r["block"] = b
    r["file"] = f"trade-{r['id']}.txt"
    if on_mac:
        try:
            ICLOUD_DIR.mkdir(parents=True, exist_ok=True)
            with open(ICLOUD_FILE, "a") as f:
                f.write(b)
            r["shared"] = True
        except Exception as e:                   # iCloud Drive off: the trade still counts on the Mac
            r["shared"] = False; r["share_error"] = str(e)[:120]
    return r


def dismiss(raw):
    j = journal()
    k = raw_key(raw)
    if k not in j["seen"]:
        j["seen"].append(k)
    save_journal(j)
    return {"ok": True}


# ---------- taking in trades files ----------
def _blocks(text):
    parts = BLOCK.split(text or "")
    if len(parts) == 1:
        return [("", text)] if (text or "").strip() else []
    return [(parts[i].strip(), parts[i + 1].strip()) for i in range(1, len(parts) - 1, 2) if parts[i + 1].strip()]


def take_in(texts):
    """Trades written by the other device are applied; broker SMSes copied by a Shortcut are returned for review."""
    applied, already, review, errors = [], 0, [], []
    j = journal()
    for text in texts:
        for head, body in _blocks(text):
            if body.startswith("TRADE {"):
                try:
                    tr = json.loads(body[6:].splitlines()[0] if "\n" in body else body[6:])
                    r = apply(tr, "from " + (head.split("from")[-1].strip() or "the other device"))
                    if r["status"] == "already":
                        already += 1
                    else:
                        applied.append({"status": r["status"], "name": r["holding"]["name"], "amount": tr.get("amount"), "date": tr.get("date")})
                except Exception as e:
                    errors.append(f"{type(e).__name__}: {e}"[:160])
            elif raw_key(body) not in j["seen"]:
                g = parse(body)
                if g["side"] and g["amount"]:
                    g["raw"] = body; g["head"] = head
                    review.append(g)
    return {"applied": applied, "already": already, "review": review, "errors": errors}


def icloud_texts():
    """Mac only: the shared trades file and any trade files the iPhone saved next to it."""
    out = []
    if ICLOUD_DIR.exists():
        for p in [ICLOUD_FILE] + sorted(ICLOUD_DIR.glob("trade-*.txt")):
            try:
                if p.exists():
                    out.append(p.read_text())
            except Exception:
                pass
    return out


def sync_mac():
    try:
        return take_in(icloud_texts())
    except Exception as e:
        return {"applied": [], "already": 0, "review": [], "errors": [str(e)[:160]]}


def recent(n=15):
    j = journal()
    L = sorted(j["applied"].values(), key=lambda t: t.get("applied_at", ""), reverse=True)[:n]
    return [{**{k: t.get(k) for k in ("id", "side", "date", "amount", "platform", "applied_at")},
             "hid": t.get("made") or t.get("hid"), "name": (t.get("holding") or {}).get("name") or t.get("name")} for t in L]
