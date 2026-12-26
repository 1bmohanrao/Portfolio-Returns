"""Reconciliation engine: parse a pasted bank statement, build the payments expected from each holding,
match them, and keep the holdings list (data/holdings.json) up to date. Standard library only."""
import csv, io, json, re, shutil, statistics
from calendar import monthrange
from datetime import date, datetime, timedelta
from pathlib import Path

HERE = Path(__file__).resolve().parent
DATA = HERE / "data"
HOLDINGS = DATA / "holdings.json"
EXPECTED = DATA / "expected.csv"
HISTORY = DATA / "history.csv"
SETTINGS = DATA / "settings.json"
RUNS = DATA / "runs"
STMTS = DATA / "statements"          # every statement ever loaded, so checks done one file at a time add up
SNAPS = DATA / "platform_snapshots"
CHANGES = DATA / "portfolio_changes.csv"

FIXED = ("bond", "ptc", "invoice", "taxfree", "fd", "policy")
EQUITY = ("stock", "etf", "reit", "invit")
CAT_LABEL = {"bond": "Bond / NCD", "ptc": "Securitised debt (PTC)", "invoice": "Invoice discounting",
             "taxfree": "Tax-free bond", "fd": "Bank fixed deposit", "policy": "Life insurance policy", "stock": "Stock", "etf": "ETF", "mf": "Mutual fund",
             "reit": "REIT", "invit": "InvIT"}
TDS = 0.10
WINDOW = {"monthly": (-12, 10), "quarterly": (-15, 15), "annual": (-15, 20), "bullet": (-5, 10)}
TOL = {"bond": 0.12, "ptc": 0.60, "invoice": 0.03, "taxfree": 0.05, "fd": 0.02, "policy": 0.35}

DEFAULT_SETTINGS = {
    "purchase_keywords": ["ZERODHA", "GRIP INVEST", "GRIPINVEST", "WINT", "TEXTERITY", "ALTGRAAF", "DIGIFINN",
                          "STABLE MONEY", "INDIAN CLEARING", "ICCL", "NSE CLEARING", "NSCCL", "360 ONE", "BONDBAZAAR"],
    "ignore_patterns": ["EPFO PENSION", "PFN CMP", "INTEREST CREDIT"],
    # the platforms you invest through, and the words your bank uses for money sent to them.
    # Only these count as investments; bill payments and other transfers are left out.
    "platforms": [
        {"name": "Grip", "bank_words": ["GRIP INVEST", "GRIPINVEST", "GRIP BROKING"]},
        {"name": "Wint Wealth", "bank_words": ["WINT WEALTH", "WINTWEALTH"]},
        {"name": "altGraaf", "bank_words": ["ALTGRAAF", "TEXTERITY", "TEXTERIT"]},
        {"name": "Digifinn", "bank_words": ["DIGIFINN"]},
        {"name": "Zerodha", "bank_words": ["ZERODHA"]},
        {"name": "360 ONE", "bank_words": ["360 ONE", "360ONE", "IIFL WEALTH"]},
        {"name": "Stable Money", "bank_words": ["STABLEMONEY", "STABLE MONEY"]},
        {"name": "Bond purchase (clearing corporation)", "bank_words": ["INDIAN CLEARING", "BILL_INDCCL", "NSE CLEARING", "NSCCL"]},
    ],
    # a credit not matched to a holding is shown only if it looks like it comes from an investment
    "investment_words": ["ESCROW", "TRUST", "NCD", "DEBENTURE", "DIV", "COUPON", "REDEMPTION", "MATURITY", "PAYOUT",
                         "INVIT", "REIT", "INTEREST", "PTC", "SDI", "NACH", "ACH/", "CMS", "FINANCE", "FINSERV",
                         "CAPITAL", "MICROFIN", "INFRA"],
    "not_investment_words": ["IDIRECT", "EBA/", "SELF", "XFER", "SALARY", "REFUND", "CASHBACK", "REVERSAL", "UPI/"],
    "min_unrecognised": 100,
}


# ---------- small helpers ----------
def norm(s):
    return re.sub(r"[^A-Z0-9]", "", (s or "").upper())


def d(s):
    return date.fromisoformat(s) if isinstance(s, str) and s else s


def load_json(p, default):
    try:
        return json.loads(p.read_text())
    except Exception:
        return default


def settings():
    s = dict(DEFAULT_SETTINGS)
    s.update(load_json(SETTINGS, {}))
    return s


def save_settings(s):
    SETTINGS.write_text(json.dumps(s, indent=1))


def load_holdings():
    return load_json(HOLDINGS, {"holdings": []})


def save_holdings(data, action, detail):
    """Write holdings.json, keeping a dated backup and a line in portfolio_changes.csv."""
    bk = DATA / "backups"
    bk.mkdir(exist_ok=True)
    stamp = datetime.now().strftime("%Y-%m-%d_%H%M%S")
    if HOLDINGS.exists():
        shutil.copy2(HOLDINGS, bk / f"holdings_{stamp}.json")
    data["updated"] = date.today().isoformat()
    HOLDINGS.write_text(json.dumps(data, indent=1, ensure_ascii=False))
    new = not CHANGES.exists()
    with open(CHANGES, "a", newline="") as f:
        w = csv.writer(f)
        if new:
            w.writerow(["when", "action", "holding", "detail"])
        w.writerow([datetime.now().strftime("%Y-%m-%d %H:%M"), action, detail.get("name", ""), json.dumps(detail, ensure_ascii=False)])


def slug(s):
    return re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")[:40] or "holding"


# ---------- statement parsing ----------
MON = {m: i + 1 for i, m in enumerate("JAN FEB MAR APR MAY JUN JUL AUG SEP OCT NOV DEC".split())}
DATE_RE = re.compile(r"(?<!\d)(\d{4})-(\d{2})-(\d{2})(?!\d)|(?<!\d)(\d{1,2})[-/. ]([A-Za-z]{3,9}|\d{1,2})[-/., ]+(\d{4}|\d{2})(?!\d)")
AMT_RE = re.compile(r"(?<![\w.])(\d{1,3}(?:,\d{2,3})+|\d+)\.(\d{2})(?![\d])")


# the value date after the transaction date. "1.00   7717.58" is an amount and a balance, not a date, so a date in numbers
# must have the same separator twice and no spaces
VALUE_DATE_RE = re.compile(r"(?<![\d.,])(?:\d{4}-\d{2}-\d{2}|\d{1,2}([-/.])\d{1,2}\1(?:\d{4}|\d{2})|\d{1,2}[-/. ][A-Za-z]{3,9}[-/., ]+(?:\d{4}|\d{2}))(?![\d.])")


def drop_dates(s):
    """The line without its transaction date and value date."""
    return VALUE_DATE_RE.sub(" ", DATE_RE.sub(" ", s, count=1), count=1)


def parse_date(s):
    m = DATE_RE.search(s)
    if not m:
        return None, None
    try:
        if m.group(1):
            return date(int(m.group(1)), int(m.group(2)), int(m.group(3))), m
        dd, mm, yy = m.group(4), m.group(5), m.group(6)
        mon = int(mm) if mm.isdigit() else MON.get(mm[:3].upper())
        y = int(yy) + (2000 if len(yy) == 2 else 0)
        return date(y, mon, int(dd)), m
    except (TypeError, ValueError):
        return None, None


def amounts(s):
    return [float(a.replace(",", "") + "." + b) for a, b in AMT_RE.findall(s)]


def _tabular(lines):
    """Statements copied from Excel/CSV: a header row with Date / Debit / Credit / Balance columns."""
    for i, ln in enumerate(lines[:40]):
        low = ln.lower()
        if "date" in low and ("credit" in low or "deposit" in low) and ("debit" in low or "withdraw" in low):
            delim = "\t" if "\t" in ln else ("," if "," in ln else None)
            if not delim:
                return None
            rows = list(csv.reader(io.StringIO("\n".join(lines[i:])), delimiter=delim))
            hdr = [h.strip().lower() for h in rows[0]]

            def col(*names, avoid=()):
                for j, h in enumerate(hdr):
                    if any(n in h for n in names) and not any(a in h for a in avoid):
                        return j
                return None
            cd = col("txn date", "transaction date", "date", avoid=("value",))
            cn = col("description", "narration", "particular", "details", "remarks")
            cdr = col("debit", "withdraw")
            ccr = col("credit", "deposit")
            cb = col("balance")
            out = []
            for r in rows[1:]:
                if len(r) <= max(x for x in (cd, cdr, ccr) if x is not None):
                    continue
                dt, _ = parse_date(r[cd])
                if not dt:
                    continue
                cr = amounts(r[ccr] + ".00" if re.fullmatch(r"[\d,]+", r[ccr].strip() or "x") else r[ccr]) if ccr is not None else []
                dr = amounts(r[cdr] + ".00" if re.fullmatch(r"[\d,]+", r[cdr].strip() or "x") else r[cdr]) if cdr is not None else []
                bal = amounts(r[cb]) if cb is not None else []
                narr = r[cn].strip() if cn is not None else " ".join(r)
                if cr and cr[0] > 0:
                    out.append({"date": dt, "narration": narr, "amount": cr[0], "type": "CR", "balance": bal[0] if bal else None, "sure": True})
                elif dr and dr[0] > 0:
                    out.append({"date": dt, "narration": narr, "amount": dr[0], "type": "DR", "balance": bal[0] if bal else None, "sure": True})
            return out
    return None


BANKS = [("STATE BANK OF INDIA", "SBI"), ("SBIN0", "SBI"), ("ICICI BANK", "ICICI"), ("HDFC BANK", "HDFC"),
         ("AXIS BANK", "Axis"), ("KOTAK MAHINDRA", "Kotak"), ("IDFC FIRST", "IDFC First"), ("YES BANK", "Yes Bank")]


def bank_name(text):
    """Bank of a statement, from its header (the first lines, before any transaction narrations)."""
    head = text[:1200].upper()
    hits = [(head.find(key), name) for key, name in BANKS if key in head and not key.endswith("0")]
    if hits:
        return min(hits)[1]
    return "SBI" if "SBIN0" in head else None


def _join_wrapped(lines):
    """ICICI PDFs break a balance of a crore or more over the lines around the date line ("22531506.4" above, "6" below)."""
    out = list(lines)
    for i in range(1, len(out) - 1):
        if not re.match(r"\s*\d{1,5}\s+\d\d\.\d\d\.\d{4}\s", out[i]) or len(amounts(DATE_RE.sub(" ", out[i], count=1))) != 1:
            continue
        a = re.search(r"\s*(-?\d{7,}\.\d?)$", out[i - 1])
        if not a:
            continue
        for j in range(i + 1, min(i + 3, len(out))):
            b = re.search(r"(?:^|\s{2,})(\d{1,2})$", out[j])
            if b and re.search(r"\.\d\d$", a.group(1) + b.group(1)):
                out[i] = out[i].rstrip() + "   " + a.group(1) + b.group(1)
                out[i - 1], out[j] = out[i - 1][:a.start()], out[j][:b.start()]
                break
    return out


def parse_statement(text):
    """Returns (transactions, notes). Handles tab/CSV copies with a header, and free text copied from a PDF or
    net-banking page (one transaction starts at each line that begins with a date)."""
    lines = _join_wrapped([ln.rstrip() for ln in text.replace("\r", "").split("\n")])
    tab = _tabular([ln for ln in lines if ln.strip()])
    if tab is not None:
        return tab, [f"Read {len(tab)} transactions from a table with Debit / Credit columns."]
    # Some PDFs (SBI) print the first words of a description ABOVE the date line ("DEP TFR",
    # "WDL TFR INB Zerodha Broking"): such a line just before a date line belongs to the next transaction.
    START = re.compile(r"\s*(DEP|WDL|CEMTEX|CSH|CASH|BY|TO|INT|CHQ|ATM|NEFT|IMPS|UPI|ACH|NACH|RTGS|TFR|DEBIT|CREDIT|REV|SI)\b", re.I)
    NOISE = re.compile(r"\s*(page no|balance\s*$|txn date|date\s+value|statement of account|\*\*)", re.I)
    STOP = re.compile(r"\s*(statement summary|brought forward|closing balance|legends for transactions)", re.I)
    blocks, pending = [], []
    for ln in lines:
        if STOP.match(ln):
            break
        if not ln.strip() or NOISE.match(ln):
            continue
        dt = None
        if re.match(r"\s*\d", ln):
            body0 = re.sub(r"^\s*\d{1,5}\s+(?=\d{1,2}[-/. ])", "", ln).lstrip()     # ICICI: serial no. before the date
            m = DATE_RE.match(body0[:24])
            if m:
                dt, _ = parse_date(m.group(0))
                ln = body0
        if dt:
            pre = []
            while blocks and blocks[-1][2] and START.match(blocks[-1][2][-1]) and len(pre) < 1:
                pre.insert(0, blocks[-1][2].pop())
            # ICICI: the date line holds only numbers and the description starts on the line above it
            residue = re.sub(r"[\d,.\-/\s]", "", AMT_RE.sub(" ", DATE_RE.sub(" ", ln)))
            if not pre and not residue and blocks and blocks[-1][2]:
                pre = [blocks[-1][2].pop()]
            if not blocks and pending:
                pre = pending[-1:] if START.match(pending[-1]) else []
            blocks.append([dt, ln, [], pre])
        elif blocks:
            blocks[-1][2].append(ln.strip())
        else:
            pending.append(ln.strip())
    blocks = [[b[0], " ".join(b[3] + [b[1]] + b[2]), b[1]] for b in blocks]
    tx = []
    for dt, body, first in blocks:
        rest = drop_dates(body)                           # drop txn date and value date
        am = amounts(drop_dates(first)) or amounts(rest)   # amounts sit on the date line
        if not am:
            continue
        narr = AMT_RE.sub(" ", rest)
        narr = re.sub(r"(?<!\S)-(?!\S)", " ", narr)
        narr = re.sub(r"\s+", " ", narr).strip(" -")
        if len(am) >= 2:
            amt, bal = am[-2], am[-1]
            if re.search(r"\s-\d[\d,]*\.\d\d\s*$", first):      # overdrawn until the linked deposit is swept back
                bal = -bal
        else:
            amt, bal = am[0], None
        tx.append({"date": dt, "narration": narr, "amount": amt, "balance": bal, "type": None, "sure": False})
    # Credit or debit: from the running balance (works for oldest-first and newest-first statements)
    def fit(order):
        ok = 0
        for a, b in zip(order, order[1:]):
            if a["balance"] is not None and b["balance"] is not None and abs(abs(b["balance"] - a["balance"]) - b["amount"]) < 0.02:
                ok += 1
        return ok
    rev = list(reversed(tx))
    order = tx if fit(tx) >= fit(rev) else rev
    for a, b in zip(order, order[1:]):
        if a["balance"] is not None and b["balance"] is not None and abs(abs(b["balance"] - a["balance"]) - b["amount"]) < 0.02:
            b["type"] = "CR" if b["balance"] > a["balance"] else "DR"
            b["sure"] = True
    # rows of one day printed out of order: the balance before this row is on another row close by
    for i, t in enumerate(order):
        if t["type"] or t["balance"] is None:
            continue
        near = [x["balance"] for x in order[max(0, i - 4):i] + order[i + 1:i + 4] if x["balance"] is not None]
        up = any(abs(p + t["amount"] - t["balance"]) < 0.02 for p in near)
        down = any(abs(p - t["amount"] - t["balance"]) < 0.02 for p in near)
        if up != down:
            t["type"], t["sure"] = ("CR" if up else "DR"), True
    unsure = 0
    for t in tx:
        if t["type"]:
            continue
        n = t["narration"].upper()
        if re.match(r"(DEP|BY |CR|CREDIT|NEFT CR|IMPS CR|RTGS CR|CEMTEX DEP|INT\.? ?PD|INTEREST)", n) or " CR " in f" {n} ":
            t["type"] = "CR"
        elif re.match(r"(WDL|TO |DR|DEBIT|ATM|POS|UPI/DR|ACH DR|NACH DR|SI |BIL)", n) or " DR " in f" {n} ":
            t["type"] = "DR"
        else:
            t["type"] = "CR"
            unsure += 1
    notes = [f"Read {len(tx)} transactions from pasted text."]
    if unsure > 5:
        notes.append(f"{unsure} line(s) had no balance or DEP/WDL hint, so they were treated as credits. Paste with the Balance column for best results.")
    return tx, notes


# ---------- bank SMS alerts (provisional credits, confirmed later by the statement) ----------
SMS_FILE = DATA / "sms_alerts.txt"
SMS_ICLOUD = Path.home() / "Library" / "Mobile Documents" / "iCloud~is~workflow~my~workflows" / "Documents" / "bank_sms.txt"
SMS_SEP = re.compile(r"^\s*={3,}\s*(.*)$", re.M)
SMS_AMT = re.compile(r"(?:INR|Rs\.?|₹)\s*([\d,]+(?:\.\d{1,2})?)", re.I)
SMS_DATE2 = re.compile(r"(?<!\d)(\d{1,2})([A-Za-z]{3})(\d{2,4})(?![\dA-Za-z])")


def _sms_blocks(text):
    """The alerts file: each message starts with a line '=== <date received> | <sender>' (written by the iPhone
    Shortcut). Without those lines, messages are taken one per blank-line-separated block."""
    text = (text or "").replace("\r", "")
    parts = SMS_SEP.split(text)
    if len(parts) > 1:
        return [(parts[k].strip(), parts[k + 1].strip()) for k in range(1, len(parts) - 1, 2) if parts[k + 1].strip()]
    return [("", b.strip()) for b in re.split(r"\n\s*\n", text) if b.strip()]


def parse_sms(text, today=None):
    """Credit (and debit) alerts from bank SMSes or alert emails -> transactions like a statement's."""
    out = []
    for head, msg in _sms_blocks(text):
        one = re.sub(r"\s+", " ", msg)
        up = one.upper()
        if re.search(r"\bOTP\b|ONE TIME PASSWORD|WILL BE DEBITED|DUE ON|REQUEST", up):
            continue
        cr = re.search(r"CREDITED|DEPOSITED|RECEIVED|\bCR\b|CREDIT OF", up)
        dr = re.search(r"DEBITED|WITHDRAWN|SPENT|\bDR\b|DEBIT OF|PAID", up)
        if not cr and not dr:
            continue
        typ = "CR" if cr and (not dr or cr.start() < dr.start()) else "DR"
        m = SMS_AMT.search(one)
        if not m:
            continue
        try:
            amt = float(m.group(1).replace(",", ""))
        except ValueError:
            continue
        dt, _ = parse_date(one)
        if not dt:
            m2 = SMS_DATE2.search(one)
            if m2 and m2.group(2)[:3].upper() in MON:
                y = int(m2.group(3)); y += 2000 if y < 100 else 0
                try:
                    dt = date(y, MON[m2.group(2)[:3].upper()], int(m2.group(1)))
                except ValueError:
                    dt = None
        if not dt and head:
            dt, _ = parse_date(head)
        if not dt or (today and dt > today + timedelta(days=1)):
            continue
        bank = next((name for key, name in BANKS + [("SBI", "SBI"), ("ICICI", "ICICI")] if key in (head + " " + up).upper()), None)
        out.append({"date": dt, "narration": one, "amount": amt, "type": typ, "balance": None, "sure": True,
                    "bank": bank or "Bank", "sms": True})
    return out


def sms_text():
    """All alerts kept by the app, after taking in any new ones the iPhone Shortcut saved to iCloud Drive (Mac only)."""
    have = SMS_FILE.read_text() if SMS_FILE.exists() else ""
    try:
        if SMS_ICLOUD.exists():
            add_sms(SMS_ICLOUD.read_text())
            have = SMS_FILE.read_text() if SMS_FILE.exists() else ""
    except OSError:
        pass
    return have


def add_sms(text):
    """Keep new alerts (each message once). Returns how many were new and how many are credits."""
    have = SMS_FILE.read_text() if SMS_FILE.exists() else ""
    known = {re.sub(r"\s+", " ", m) for _, m in _sms_blocks(have)}
    new = []
    for head, m in _sms_blocks(text):
        k = re.sub(r"\s+", " ", m)
        if k not in known and parse_sms(f"=== {head}\n{m}\n"):      # keep only credit / debit alerts (no OTPs etc.)
            known.add(k); new.append(f"=== {head}\n{m}\n")
    if new:
        DATA.mkdir(parents=True, exist_ok=True)
        with open(SMS_FILE, "a") as f:
            f.write(("" if not have or have.endswith("\n") else "\n") + "".join(new))
    return {"new": len(new), "credits": len([t for t in parse_sms("".join(new)) if t["type"] == "CR"]),
            "total": len(_sms_blocks(SMS_FILE.read_text())) if SMS_FILE.exists() else 0}


# ---------- expected payments ----------
def load_expected():
    out = {}
    if EXPECTED.exists():
        for r in csv.DictReader(open(EXPECTED, newline="")):
            out.setdefault(r["holding_id"], []).append(
                {"due": d(r["date"]), "income": float(r["income_gross"] or 0), "principal": float(r["principal"] or 0), "basis": r["basis"]})
    return out


def load_history():
    if not HISTORY.exists():
        return []
    return list(csv.DictReader(open(HISTORY, newline="")))


def month_iter(a, b):
    y, m = a.year, a.month
    while (y, m) <= (b.year, b.month):
        yield y, m
        m += 1
        if m == 13:
            y, m = y + 1, 1


def due_dates(h, a, b):
    """Payment dates of holding h between a and b from its payout rule."""
    p = h.get("payout") or {}
    f = p.get("freq")
    start = d(h.get("purchase_date")) or date(2000, 1, 1)
    first = d(p.get("first")) or (start + timedelta(days=10))
    mat = d(h.get("maturity")) or date(2100, 1, 1)
    out = []
    if f in ("monthly", "quarterly", "annual"):
        day = p.get("day") or 28
        months = None
        if f == "quarterly":
            months = p.get("months") or sorted({(first.month - 1 + 3 * k) % 12 + 1 for k in range(4)})
        if f == "annual":
            months = [p.get("month")] if p.get("month") else []
        for y, m in month_iter(a - timedelta(days=31), b + timedelta(days=31)):
            if months is not None and m not in months:
                continue
            dd = date(y, m, min(day, monthrange(y, m)[1]))
            if first <= dd <= mat and a <= dd <= b:
                out.append(dd)
        if a <= mat <= b and mat not in out and f != "annual":
            out.append(mat)
    elif f == "bullet" and h.get("maturity") and a <= mat <= b:
        out.append(mat)
    return sorted(out)


def fd_compounds(h):
    """A bank deposit that adds its interest to the balance and pays everything at maturity."""
    return h["category"] == "fd" and (h.get("payout") or {}).get("freq") == "bullet"


def fd_value(h, on):
    """Worth of such a deposit on a day: compounded every quarter, as Indian banks do, less TDS if the bank deducts it."""
    amt, start, mat = float(h.get("invested") or h.get("face") or 0), d(h["purchase_date"]), d(h.get("maturity"))
    days = max(((min(on, mat) if mat else on) - start).days, 0)
    interest = amt * ((1 + float(h.get("coupon") or 0) / 4) ** (4 * days / 365) - 1)
    return amt + interest * (1 - (TDS if h.get("tds", True) else 0))


def policy_value(h, on):
    """Worth on a day of something valued by a reading (insurance policy, market-linked bond). With a `growth_rate` (a promised yearly return) it is the price paid
    growing at that rate from the purchase date. Otherwise it is the fund value last read from the site; for earlier days the value
    is spread evenly (same growth rate) between the price paid and that reading, as the site shows no past values."""
    cost, v = float(h.get("invested") or 0), float(h.get("value") or h.get("invested") or 0)
    start, read, mat = d(h["purchase_date"]), d(h.get("value_date")), d(h.get("maturity"))
    if h.get("growth_rate"):
        return cost * (1 + float(h["growth_rate"])) ** (max(((min(on, mat) if mat else on) - start).days, 0) / 365)
    paid = lambda upto: sum(float(b[1]) for b in h["buys"] if d(b[0]) <= upto) if h.get("buys") else cost
    if not read or on <= start or not cost:
        return paid(max(on, start))
    if on >= read:                            # premiums paid after the last reading are added at cost
        return v + paid(on) - paid(read)
    return paid(on) * (v / paid(read)) ** ((on - start).days / (read - start).days)


def by_reading(h):
    """Valued by what the site shows: insurance policies and market-linked bonds (which pay an index-linked amount at maturity)."""
    return h["category"] == "policy" or bool(h.get("market_linked"))


def grows_inside(h):
    """Investments that pay nothing until the end: what they earn is added to their value."""
    return by_reading(h) or fd_compounds(h)


def worth_on(h, on):
    return policy_value(h, on) if by_reading(h) else fd_value(h, on)


def rule_amount(h, due, prev_due, hist):
    """Expected net amount for a rule-based event (None = presence check only)."""
    cat = h["category"]
    mat = d(h.get("maturity"))
    principal = (h.get("face") or 0) if mat and due == mat else 0
    if cat == "policy":
        return h.get("expected_net"), h.get("invested") or 0, "the platform's illustration, not guaranteed"
    if h.get("market_linked"):
        return h.get("expected_net"), principal, "the protected amount; the index-linked part is not known until maturity"
    if fd_compounds(h):
        return fd_value(h, due), principal, "deposit + interest compounded quarterly"
    if cat == "invoice":
        if h.get("expected_net"):
            return h["expected_net"], h.get("invested") or 0, "altGraaf expected repayment"
        inv, cpn = h.get("invested") or 0, h.get("coupon") or 0
        days = (due - (d(h.get("purchase_date")) or due)).days
        inc = inv * cpn * days / 365
        return inv + inc * (1 - TDS), inv, "invested × rate × days (estimate)"
    if cat == "ptc" or h.get("amortising"):
        past = [float(r["amount"]) - float(r["principal"] or 0) * (h["category"] != "ptc") for r in hist
                if r["holding_id"] == h["id"] and r["date"] < due.isoformat() and not r["source"].startswith("platform schedule")]
        past = [x for x in past if x > 0][-3:]
        return (statistics.median(past) if past else None), 0, "typical of last 3 credits" if past else "no history yet"
    face, cpn = h.get("face") or 0, h.get("coupon") or 0
    if not face or not cpn:
        return (principal or None), principal, "maturity" if principal else "amount unknown"
    if cat == "taxfree":
        return face * cpn + principal, principal, "face × coupon (tax-free)"
    days = (due - prev_due).days if prev_due else {"monthly": 30, "quarterly": 91}.get((h.get("payout") or {}).get("freq"), 30)
    ifrom = d(h.get("interest_from"))          # new issue: the first coupon only covers the days from allotment
    if ifrom and ifrom < due and (not prev_due or prev_due < ifrom):
        days = (due - ifrom).days
    inc = face * cpn * days / 365
    return principal + inc * (1 - (TDS if h.get("tds", True) else 0)), principal, f"face × {cpn*100:.2f}% × {days} days, less 10% TDS"


def build_expected(holdings, a, b):
    proj = load_expected()
    hist = load_history()
    ev = []
    for h in holdings:
        if h["category"] not in FIXED:
            continue
        if h.get("status") == "closed" and h["category"] != "invoice":
            continue
        freq = (h.get("payout") or {}).get("freq") or "none"
        win = (-10, 60) if h["category"] == "policy" else WINDOW.get(freq, (-12, 10))    # insurers can take weeks to pay
        tds = (1 - TDS) if h.get("tds", True) else 1
        rows = proj.get(h["id"], [])
        lo = min((r["due"] for r in rows), default=None)
        hi = max((r["due"] for r in rows), default=None)
        for r in rows:
            if a <= r["due"] <= b:
                ev.append({"hid": h["id"], "due": r["due"], "amount": round(r["principal"] + r["income"] * tds, 2),
                           "principal": r["principal"], "basis": r["basis"] or "schedule", "win": win})
        dates = due_dates(h, a - timedelta(days=100), b)
        prev = None
        for dd in dates:
            p0 = prev
            prev = dd
            if dd < a:
                continue
            if lo and lo - timedelta(days=5) <= dd <= hi + timedelta(days=5):
                continue                                   # covered by the platform schedule
            amt, pr, basis = rule_amount(h, dd, p0, hist)
            ev.append({"hid": h["id"], "due": dd, "amount": round(amt, 2) if amt else None, "principal": pr,
                       "basis": basis, "win": win})
    ev.sort(key=lambda e: (e["due"], e["hid"]))
    return ev


# ---------- matching ----------
# some platforms pay from their own account (e.g. "GRIP INVEST TEC") instead of the issuer's escrow
PLATFORM_PAYERS = {"grip": ["GRIP INVEST", "GRIPINVEST"]}


def platform_hit(h, n, amount, expected):
    """The platform's name in the credit, and the amount equals the expected one (net or gross of TDS) within 3%."""
    names = PLATFORM_PAYERS.get((h.get("platform") or "").lower().split()[0] if h.get("platform") else "", [])
    if not expected or not any(norm(k) in n for k in names):
        return False
    return any(abs(amount - x) / x <= 0.03 for x in (expected, expected / 0.9))


def platform_of(n, S):
    """Which of your platforms a bank line (normalised) is for, or None."""
    for p in S.get("platforms") or []:
        if any(norm(w) and norm(w) in n for w in p.get("bank_words") or []):
            return p["name"]
    return None


def looks_like_investment(n, S):
    if any(norm(w) and norm(w) in n for w in S.get("not_investment_words") or []):
        return bool(platform_of(n, S))
    return bool(platform_of(n, S)) or any(norm(w) and norm(w) in n for w in S.get("investment_words") or [])


def kw_hit(h, n):
    return any(norm(k) and norm(k) in n for k in h.get("keywords") or [])


def _stmt_meta(t):
    tx, _ = parse_statement(t)
    if not tx:
        return None
    return {"bank": bank_name(t) or "Bank", "from": min(x["date"] for x in tx).isoformat(),
            "to": max(x["date"] for x in tx).isoformat(), "n": len(tx)}


def list_statements():
    out = []
    for m in sorted(STMTS.glob("*.json")) if STMTS.exists() else []:
        d = json.loads(m.read_text()); d["id"] = m.stem; out.append(d)
    return sorted(out, key=lambda d: (d["bank"], d["from"]))


def store_statements(texts):
    """Keep each new statement on file. Identical files are kept once."""
    import hashlib
    STMTS.mkdir(parents=True, exist_ok=True)
    for t in texts:
        if not t or not t.strip():
            continue
        sid = hashlib.sha1(t.strip().encode()).hexdigest()[:12]
        if (STMTS / f"{sid}.json").exists():
            continue
        meta = _stmt_meta(t)
        if not meta:
            continue
        meta["added"] = datetime.now().strftime("%Y-%m-%d %H:%M")
        (STMTS / f"{sid}.txt").write_text(t)
        (STMTS / f"{sid}.json").write_text(json.dumps(meta))
    return list_statements()


def statement_texts():
    return [(STMTS / f"{d['id']}.txt").read_text() for d in list_statements()]


def remove_statement(sid=None):
    for f in (STMTS.glob("*") if sid is None else STMTS.glob(f"{sid}.*")):
        if re.fullmatch(r"[0-9a-f]{12}\.(txt|json)", f.name):
            f.unlink()
    return list_statements()


def reconcile(text, today=None, sms=None):
    today = today or date.today()
    data = load_holdings()
    H = data["holdings"]
    byid = {h["id"]: h for h in H}
    S = settings()
    texts = text if isinstance(text, list) else [text]
    tx, notes = [], []
    seen_tx = set()
    cover = []                       # (bank, from, to) of each statement: only payments due inside one are judged
    for k, t in enumerate(x for x in texts if x and x.strip()):
        t_tx, t_notes = parse_statement(t)
        bank = bank_name(t) or f"Statement {k+1}"
        if t_tx:
            lo, hi = min(x["date"] for x in t_tx), max(x["date"] for x in t_tx)
            cover.append((bank, lo, hi))
            t_notes = [f"{bank}: " + n.replace("Read ", "read ").rstrip(".") + f", {lo.strftime('%d %b %Y')} – {hi.strftime('%d %b %Y')}." for n in t_notes[:1]] + t_notes[1:]
        for x in t_tx:
            x["bank"] = bank
        # overlapping statements of the same account (e.g. SBI FY 2025-26 + SBI Jan–Dec 2026): keep each transaction once
        new = [x for x in t_tx if (bank, x["date"], x["amount"], x["type"], x["balance"], norm(x["narration"])[:20]) not in seen_tx]
        for x in new:
            seen_tx.add((bank, x["date"], x["amount"], x["type"], x["balance"], norm(x["narration"])[:20]))
        if len(new) < len(t_tx):
            t_notes.append(f"{len(t_tx) - len(new)} transactions already in another {bank} statement were counted once.")
        tx += new
        notes += t_notes
    # bank SMS alerts: only for days after the statements end (the statement is the final record)
    n_sms = 0
    if sms:
        last = {}
        for bk, lo, hi in cover:
            last[bk] = max(last.get(bk, hi), hi)
        upto = max(last.values()) if last else None
        for x in parse_sms(sms, today):
            end = last.get(x["bank"], upto)
            if end and x["date"] <= end:
                continue
            key = (x["bank"], x["date"], x["amount"], x["type"])
            if key in seen_tx:
                continue
            seen_tx.add(key); tx.append(x); n_sms += 1
        if n_sms:
            notes.append(f"Bank SMS alerts: {n_sms} transaction(s) after the statements end were included (to be confirmed by the next statement).")
    if not tx:
        return {"error": "No transactions found. Paste the statement including the date and amount columns."}
    for i, t in enumerate(tx):
        t["i"] = i
        t["n"] = norm(t["narration"])
    a = min(t["date"] for t in tx)
    b = max(t["date"] for t in tx)
    credits = [t for t in tx if t["type"] == "CR"]
    ignore = [norm(p) for p in S["ignore_patterns"] if norm(p)]
    ev = build_expected(H, a - timedelta(days=10), b + timedelta(days=12))

    # score every possible (event, credit) pair, then assign greedily from the best
    pairs = []
    for ei, e in enumerate(ev):
        h = byid[e["hid"]]
        lo, hi = e["win"]
        for c in credits:
            gap = (c["date"] - e["due"]).days
            if not (lo <= gap <= hi):
                continue
            via_platform = False
            if not kw_hit(h, c["n"]):
                if not platform_hit(h, c["n"], c["amount"], e["amount"]):
                    continue
                via_platform = True
            err = abs(c["amount"] - e["amount"]) / e["amount"] if e["amount"] else 0.0
            if h["category"] == "invoice" and err > 0.05:
                continue
            pairs.append((abs(gap) + 60 * min(err, 2) + (30 if via_platform else 0), ei, c["i"]))
    pairs.sort()
    ev_used, cr_used = {}, {}
    for _, ei, ci in pairs:
        if ei in ev_used or ci in cr_used:
            continue
        ev_used[ei] = ci
        cr_used[ci] = ei

    # which bank(s) each holding pays into, learned from the credits matched in these statements
    paid_to = {}
    for ei, ci in ev_used.items():
        paid_to.setdefault(ev[ei]["hid"], set()).add(tx[ci]["bank"])
    rows, early = [], set()
    for ei, e in enumerate(ev):
        h = byid[e["hid"]]
        c = tx[ev_used[ei]] if ei in ev_used else None
        banks = paid_to.get(h["id"])
        spans = [(bk, lo, hi) for bk, lo, hi in cover if lo <= e["due"] <= hi]
        own = [sp for sp in spans if not banks or sp[0] in banks]
        if not c and not spans:
            continue                       # no statement covers this date and nothing was paid: not judged
        if c and e["due"] > b:
            early.add((e["hid"], e["due"]))
        grace_end = e["due"] + timedelta(days=e["win"][1])
        note = None
        if c:
            err = abs(c["amount"] - e["amount"]) / e["amount"] if e["amount"] else 0
            if h["category"] == "ptc" or h.get("amortising"):
                # instalments vary with prepayments: only a much smaller payment is a concern
                status = "received" if not e["amount"] or c["amount"] >= 0.5 * e["amount"] else "amount_differs"
            else:
                status = "received" if err <= TOL.get(h["category"], 0.1) else "amount_differs"
            if status == "amount_differs" and h.get("accept_differences"):
                status, note = "received", f"Small difference accepted by you (expected ₹{e['amount']:,.0f})"
        elif not own:
            status = "not_checked"
            note = f"Pays into {' / '.join(sorted(banks))}; no {' / '.join(sorted(banks))} statement loaded for this date."
        else:
            status = "missing" if grace_end < max(hi for bk, lo, hi in own) else "waiting"
            if status == "missing" and banks:
                others = sorted({bk for bk, _, _ in cover} - banks)
                note = (f"Not in the {' / '.join(sorted(banks))} statement, where it usually pays."
                        + (f" Also not in {' / '.join(others)}." if others and any(sp[0] in others for sp in spans) else
                           " If it was paid into another bank, load that bank's statement for this date."))
        rows.append({"hid": h["id"], "name": h["name"], "category": h["category"], "platform": h.get("platform"),
                     "due": e["due"].isoformat(), "expected": e["amount"], "principal": e["principal"], "basis": e["basis"],
                     "status": status, "got_date": c["date"].isoformat() if c else None, "got": c["amount"] if c else None,
                     "narration": c["narration"] if c else None, "grace_end": grace_end.isoformat(),
                     "bank": c["bank"] if c else None, "note": note, "via_sms": bool(c and c.get("sms"))})

    fi = [h for h in H if h["category"] in FIXED]
    eq = [h for h in H if h["category"] in ("stock", "etf", "reit", "invit") and h.get("status") != "closed"]
    extra, divs, unknown = [], [], []
    for c in credits:
        if c["i"] in cr_used:
            continue
        if any(p in c["n"] for p in ignore) or c["amount"] < 10:      # < ₹10: account-check penny credits
            continue
        hf = next((h for h in fi if kw_hit(h, c["n"])), None)
        he = None if hf else next((h for h in eq if kw_hit(h, c["n"])), None)
        item = {"i": c["i"], "date": c["date"].isoformat(), "amount": c["amount"], "narration": c["narration"]}
        if hf:
            item.update(hid=hf["id"], name="altGraaf – not matched to a deal" if hf["category"] == "invoice" else hf["name"])
            extra.append(item)
        elif he:
            item.update(hid=he["id"], name=he["name"], category=he["category"])
            divs.append(item)
        elif c["amount"] >= S["min_unrecognised"] and looks_like_investment(c["n"], S):
            unknown.append(item)

    # REIT / InvIT: quarterly payers; flag those with nothing in a period of 80+ days
    span = (b - a).days
    dist = []
    for h in eq:
        got = [x for x in divs if x["hid"] == h["id"]]
        if h["category"] in ("reit", "invit"):
            st = "received" if got else ("missing" if span >= 80 else "waiting")
        else:
            st = "received" if got else "none"
        dist.append({"hid": h["id"], "name": h["name"], "category": h["category"], "status": st,
                     "credits": got, "total": round(sum(x["amount"] for x in got), 2)})

    buys = []
    for t in tx:
        plat = platform_of(t["n"], S) if t["type"] == "DR" else None
        if plat:
            buys.append({"i": t["i"], "date": t["date"].isoformat(), "amount": t["amount"], "narration": t["narration"],
                         "platform_hint": plat})

    upcoming = []
    for e in build_expected(H, b + timedelta(days=1), b + timedelta(days=31)):
        h = byid[e["hid"]]
        if (e["hid"], e["due"]) in early:
            continue
        upcoming.append({"name": h["name"], "category": h["category"], "due": e["due"].isoformat(), "expected": e["amount"], "basis": e["basis"]})

    summ = {}
    for r in rows:
        s = summ.setdefault(r["category"], {"expected": 0, "received": 0, "n": 0, "ok": 0, "missing": 0, "differs": 0, "waiting": 0, "not_checked": 0})
        if r["status"] == "not_checked":
            s["not_checked"] += 1
            continue
        s["n"] += 1
        s["expected"] += r["expected"] or 0
        s["received"] += r["got"] or 0
        s[{"received": "ok", "amount_differs": "differs", "missing": "missing", "waiting": "waiting"}[r["status"]]] += 1
    return {"statements": [{"bank": bk, "from": lo.isoformat(), "to": hi.isoformat()} for bk, lo, hi in cover],
            "from": a.isoformat(), "to": b.isoformat(), "n_tx": len(tx), "n_credits": len(credits), "notes": notes,
            "rows": rows, "summary": summ, "extra": extra, "distributions": dist, "unknown": unknown,
            "purchases": buys, "upcoming": upcoming, "checked_at": datetime.now().strftime("%Y-%m-%d %H:%M")}


def save_run(result):
    """Keep the result and add the matched credits to history.csv (so typical amounts keep improving)."""
    RUNS.mkdir(parents=True, exist_ok=True)
    rid = datetime.now().strftime("%Y-%m-%d_%H%M")
    (RUNS / f"check_{rid}.json").write_text(json.dumps(result, indent=1, ensure_ascii=False))
    # a credit is already kept if the same holding has that amount on that day (even when the bank words differ, e.g. SMS or
    # Excel instead of the PDF), or the same bank line is there; lines are counted, so two equal repayments on one day both stay
    from collections import Counter
    old = [r for r in load_history() if r["amount"]]
    line = lambda dt, amt, narr: (dt, f"{float(amt):.2f}", norm(narr)[:30])
    have = {(r["date"], r["holding_id"], f'{float(r["amount"]):.2f}') for r in old}
    lines = Counter(line(r["date"], r["amount"], r["narration"]) for r in old)
    new = 0
    with open(HISTORY, "a", newline="") as f:
        w = csv.writer(f)
        items = [(r["got_date"], r["hid"], r["got"], r["principal"] if r["status"] == "received" else 0, r["narration"])
                 for r in result["rows"] if r["got"]]
        items += [(x["date"], x["hid"], x["amount"], 0, x["narration"]) for x in result["extra"] + [c for dd in result["distributions"] for c in dd["credits"]]]
        for dt, hid, amt, pr, narr in items:
            k, hk = line(dt, amt, narr), (dt, hid, f"{float(amt):.2f}")
            if hk in have or lines[k] > 0:
                lines[k] -= 1
                continue
            have.add(hk)
            w.writerow([dt, hid, amt, pr or 0, narr, f"check {rid}"])
            new += 1
    return {"id": rid, "history_added": new}


def list_runs():
    out = []
    for p in sorted(RUNS.glob("check_*.json"), reverse=True) if RUNS.exists() else []:
        r = load_json(p, {})
        c = {"received": 0, "amount_differs": 0, "missing": 0, "waiting": 0, "not_checked": 0}
        for x in r.get("rows", []):
            c[x["status"]] = c.get(x["status"], 0) + 1
        out.append({"id": p.stem[6:], "from": r.get("from"), "to": r.get("to"), "counts": c})
    return out


# ---------- holdings edits ----------
def upsert_holding(h):
    data = load_holdings()
    H = data["holdings"]
    if h.get("id") and any(x["id"] == h["id"] for x in H):
        old = next(x for x in H if x["id"] == h["id"])
        old.update(h)
        save_holdings(data, "edit", old)
        return old
    base = slug(h.get("name", "holding"))
    hid, n = base, 2
    ids = {x["id"] for x in H}
    while hid in ids:
        hid, n = f"{base}-{n}", n + 1
    h["id"] = hid
    h.setdefault("status", "active")
    h.setdefault("owner", "You")
    h.setdefault("tds", h.get("category") != "taxfree")
    h["added_on"] = date.today().isoformat()
    H.append(h)
    save_holdings(data, "add", h)
    return h


def close_holding(hid, when, reason):
    data = load_holdings()
    h = next(x for x in data["holdings"] if x["id"] == hid)
    h["status"] = "closed"
    h["closed_on"] = when or date.today().isoformat()
    h["closed_reason"] = reason or ""
    save_holdings(data, "close", h)
    return h


def add_keyword(hid, word):
    data = load_holdings()
    h = next(x for x in data["holdings"] if x["id"] == hid)
    kws = h.setdefault("keywords", [])
    if word and word not in kws:
        kws.append(word)
    save_holdings(data, "keyword", {"name": h["name"], "keyword": word})
    return h


def latest_result():
    """The most recent saved check (its debits and credits are used to cross-check the sites)."""
    runs = sorted(RUNS.glob("check_*.json")) if RUNS.exists() else []
    return load_json(runs[-1], None) if runs else None


def _close(a, b, tol):
    return a and b and abs(a - b) <= tol * max(a, b)


def snapshots_diff(result=None):
    """Compare the latest holdings list read from each site with the portfolio, and cross-check with the
    bank statement: new buys need a matching payment, holdings gone from a site need a principal credit,
    changed amounts are offered as updates."""
    H = load_holdings()["holdings"]
    result = result or latest_result()
    pays = (result or {}).get("purchases", [])
    credits = [{"date": r["got_date"], "amount": r["got"], "hid": r["hid"], "principal": r.get("principal") or 0}
               for r in (result or {}).get("rows", []) if r.get("got")]
    credits += [{"date": x["date"], "amount": x["amount"], "hid": x.get("hid"), "principal": 0}
                for x in (result or {}).get("extra", [])]
    latest = {}
    for p in sorted(SNAPS.glob("*.json")) if SNAPS.exists() else []:
        sn = load_json(p, None)
        if sn and sn.get("platform"):
            latest[sn["platform"]] = (p.name, sn)
    used_pay = set()
    out = []
    for plat, (fname, sn) in latest.items():
        P = norm(plat)
        mine = [h for h in H if h.get("status") != "closed" and (P in norm(h.get("platform", "")) or P == norm(h.get("demat") or ""))]
        idx_isin = {norm(h.get("isin")): h for h in H if h.get("isin") and h.get("status") != "closed"}
        idx_name = {norm(h["name"]): h for h in H if h.get("status") != "closed" and h["category"] != "invoice"}
        new, changed, seen = [], [], set()
        for it in sn.get("holdings", []):
            h = idx_isin.get(norm(it.get("isin"))) if it.get("isin") else None
            if not h and it.get("deal_id"):
                # two lots of the same deal can have the same amount (e.g. 2 x ₹1 L in IDPS0473): give each lot its own holding
                same = [x for x in H if x.get("deal_id") == it["deal_id"] and abs((x.get("invested") or 0) - (it.get("invested") or 0)) < 1
                        and x["id"] not in seen]
                h = next((x for x in same if x.get("status") != "closed"), None) or (same[0] if same else None)
            if not h and it.get("symbol"):
                h = next((x for x in H if x.get("symbol") == it["symbol"] and x.get("status") != "closed"), None)
            if not h and it.get("name") and it.get("category") != "invoice" and not it.get("deal_id"):
                nn = norm(it["name"])
                h = idx_name.get(nn) or next((x for k, x in idx_name.items() if len(nn) >= 8 and (k.startswith(nn) or nn.startswith(k))), None)
            if h:
                seen.add(h["id"])
                if h["category"] in FIXED and it.get("face") is not None and h.get("face") is not None and abs(it["face"] - h["face"]) >= 1:
                    changed.append({"id": h["id"], "name": h["name"], "field": "face", "label": "principal outstanding",
                                    "portfolio": h["face"], "site": it["face"]})
                if (h["category"] not in FIXED or by_reading(h)) and it.get("value") and it["value"] != h.get("value"):
                    changed.append({"id": h["id"], "name": h["name"], "field": "value", "label": "value",
                                    "portfolio": h.get("value"), "site": it["value"], "value_date": sn.get("taken")})
                continue
            # a new holding: look for the payment that bought it
            pay = None
            if it.get("invested"):
                bd = d(it.get("purchase_date")) if it.get("purchase_date") else None
                for k, x in enumerate(pays):
                    if k in used_pay or not _close(x["amount"], it["invested"], 0.03):
                        continue
                    if bd and abs((d(x["date"]) - bd).days) > 20:
                        continue
                    pay = x; used_pay.add(k); break
            it = dict(it, platform=it.get("platform") or plat)
            it["bank_check"] = (f"Payment of ₹{pay['amount']:,.0f} found on {pay['date']}" if pay else
                                ("No matching payment in the saved statement (paid from the broker balance or another bank?)"
                                 if result else "Run and save a check to cross-check the payment"))
            it["bank_ok"] = bool(pay)
            new.append(it)
        gone = []
        for h in mine:
            if h["id"] in seen or h["category"] not in FIXED or h["category"] == "fd":   # sites hide FD details
                continue
            mat = d(h.get("maturity"))
            back = [c for c in credits if c["hid"] == h["id"] and (c["principal"] or (h.get("face") and c["amount"] >= 0.9 * h["face"]))
                    and (not mat or d(c["date"]) >= mat - timedelta(days=20))]
            end = d(result["to"]) if result else None
            if back:
                chk, okb = f"₹{back[-1]['amount']:,.0f} came back on {back[-1]['date']}", True
            elif mat and end and mat > end:
                chk, okb = f"Due {mat.isoformat()}, after the saved statement ends; check again next month", None
            else:
                chk, okb = "No principal repayment seen in the saved statement", False
            gone.append({"id": h["id"], "name": h["name"], "maturity": h.get("maturity"), "bank_check": chk, "bank_ok": okb,
                         "back_date": back[-1]["date"] if back else None})
        out.append({"platform": plat, "file": fname, "taken": sn.get("taken"), "new": new, "changed": changed, "not_seen": gone})
    # money sent to a site with no new holding to explain it
    unexplained = [x for k, x in enumerate(pays) if k not in used_pay and any(norm(x.get("platform_hint", "")) in norm(p) or norm(p) in norm(x.get("platform_hint", "")) for p in latest)]
    return {"sites": out, "statement": {"from": result.get("from"), "to": result.get("to")} if result else None,
            "unexplained_payments": unexplained}
