"""Every /api/... request of the checker, as one function, so the Mac server (app.py) and the iPhone app
(the same Python running inside the phone's browser) answer in exactly the same way."""
import csv, json
from pathlib import Path

import engine, irr, tax, risk, trades, lots

LAST = {}            # last check result, kept until saved
PHONE = False        # True when running inside the iPhone app
BUNDLE_SKIP = ("backups/", "tax_papers/", "cache/upstox", "deals_seen")


class NotFound(Exception):
    pass


def export_bundle():
    """All the data files as {relative path: text}: used to copy the data between the Mac and the iPhone."""
    out = {}
    for f in sorted(engine.DATA.rglob("*")):
        rel = f.relative_to(engine.DATA).as_posix()
        if f.is_file() and not rel.startswith(BUNDLE_SKIP) and f.suffix in (".json", ".csv", ".txt"):
            out[rel] = f.read_text()
    return {"app": "returns-checker", "version": 1, "files": out}


def import_bundle(b):
    files = (b or {}).get("files") or {}
    if (b or {}).get("app") != "returns-checker" or "holdings.json" not in files:
        raise ValueError("This is not a Returns Checker data file.")
    # keep a copy of what is replaced
    if engine.HOLDINGS.exists():
        bk = engine.DATA / "backups"; bk.mkdir(parents=True, exist_ok=True)
        from datetime import datetime
        (bk / f"before_import_{datetime.now():%Y-%m-%d_%H%M%S}.json").write_text(json.dumps(export_bundle()))
    n = 0
    for rel, text in files.items():
        if ".." in rel or rel.startswith("/"):
            continue
        p = engine.DATA / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
        n += 1
    return {"files": n}


def handle(method, path, q=None, b=None, local=True, extra_settings=None):
    """Returns the answer for one request; raises NotFound for an unknown path."""
    q = q or {}
    b = b or {}
    one = lambda k, dflt=None: (q.get(k) or [dflt])[0]
    if method == "GET":
        if path == "/api/holdings":
            data = engine.load_holdings()
            for h in data["holdings"]:              # funds with a unit count: show today's value, not the stored one
                if h.get("units") and h.get("status") != "closed":
                    v, d = irr.fund_value(h)
                    h.update(value=round(v, 2), value_date=d)
            return data
        if path == "/api/performance":
            import prices
            return prices.performance(force="refresh" in q)
        if path == "/api/income":
            import prices
            rows, a, z = prices.fixed_income_yield()
            return {"rows": rows, "from": a, "to": z}
        if path == "/api/statements":
            return engine.list_statements()
        if path == "/api/runs":
            return engine.list_runs()
        if path == "/api/run":
            return json.loads((engine.RUNS / f"check_{one('id')}.json").read_text())
        if path == "/api/snapshots":
            return engine.snapshots_diff(LAST or None)
        if path == "/api/settings":
            s = engine.settings()
            if not local:
                s = {k: v for k, v in s.items() if k != "phone_pin"}
            s["is_mac"] = local and not PHONE
            s["is_phone_app"] = PHONE
            s.update(extra_settings or {})
            return s
        if path == "/api/irr":
            return irr.report()
        if path == "/api/tax":
            rep = tax.report(one("fy"), one("owner", "You"))
            U = tax.due(rep)
            return {**rep, "due": U, "pool": tax.pool_tax(rep, irr.report()["pool"], U)}
        if path == "/api/lots":
            return lots.report()
        if path == "/api/lots/bonds":
            return lots.bond_report()
        if path == "/api/lots/sell":
            return lots.what_if(one("id"), one("qty"), one("price"), one("date"))
        if path == "/api/risk":
            return risk.report()
        if path == "/api/reinvest":
            return irr.reinvest()
        if path == "/api/changes":
            rows = list(csv.reader(open(engine.CHANGES, newline="")))[1:][-60:] if engine.CHANGES.exists() else []
            return [r[:3] for r in rows]
        if path == "/api/trades":
            sync = trades.sync_mac() if (local and not PHONE) else {"applied": [], "already": 0, "review": [], "errors": []}
            return {**sync, "recent": trades.recent(), "is_mac": local and not PHONE}
        if path == "/api/export":
            return export_bundle()
        if path == "/api/deals":
            d = engine.load_json(engine.DATA / "deals_live.json", {}) or {}
            from pathlib import Path as _P
            d["alerts_on"] = (_P.home() / "Library/LaunchAgents/com.returnschecker.deals.plist").exists() and not PHONE
            d["can_refresh"] = local and not PHONE
            if local and not PHONE:
                import deals
                c = deals.cfg()
                d["ntfy_topic"] = c["deal_ntfy_topic"]
                d["email"] = c["deal_email_to"]
                d["email_ready"] = bool(c["deal_email_to"] and deals._keychain_password(c["deal_email_to"]))
            return d
        raise NotFound(path)

    if path == "/api/check":
        texts = b.get("texts") or [b.get("text", "")]
        engine.store_statements(texts)            # statements loaded on earlier days still count
        res = engine.reconcile(engine.statement_texts() or texts, sms=engine.sms_text())
        res["on_file"] = engine.list_statements()
        LAST.clear(); LAST.update(res)
        return res
    if path == "/api/sms":
        return engine.add_sms(b.get("text", ""))
    if path == "/api/tax_inputs":
        return tax.save_due(b)
    if path == "/api/tax_paper":
        return tax.save_paper(b)
    if path == "/api/tax_split":
        return tax.save_split(b["id"], b.get("split"), b.get("fy"))
    if path == "/api/statements/remove":
        return engine.remove_statement(b.get("id"))
    if path == "/api/save_run":
        if not LAST:
            raise ValueError("run a check first")
        return engine.save_run(LAST)
    if path == "/api/holding":
        return engine.upsert_holding(b)
    if path == "/api/close":
        return engine.close_holding(b["id"], b.get("when"), b.get("reason"))
    if path == "/api/keyword":
        return engine.add_keyword(b["id"], b["word"])
    if path == "/api/ignore":
        s = engine.settings()
        if b.get("pattern") and b["pattern"] not in s["ignore_patterns"]:
            s["ignore_patterns"].append(b["pattern"])
        engine.save_settings(s)
        return s
    if path == "/api/settings":
        if not local:
            b = {k: v for k, v in b.items() if k not in ("phone_access", "phone_pin")}   # only the Mac changes these
        if b.get("new_pin"):
            import secrets
            b.pop("new_pin"); b["phone_pin"] = f"{secrets.randbelow(10**6):06d}"
        s = engine.settings(); s.update(b); engine.save_settings(s)
        return {"ok": True}
    if path == "/api/trade/parse":
        return trades.parse(b.get("text", ""))
    if path == "/api/trade":
        return trades.add(b, on_mac=local and not PHONE)
    if path == "/api/trades/take_in":
        return trades.take_in(b.get("texts") or [])
    if path == "/api/trade/dismiss":
        return trades.dismiss(b.get("raw", ""))
    if path == "/api/import":
        return import_bundle(b)
    if path == "/api/deals/refresh":
        if PHONE:
            raise ValueError("Deals are read by the Mac. Open the app on the Mac, or wait for its next check.")
        import deals
        return deals.check(alert=False)
    if path == "/api/deals/alerts":
        if not local or PHONE:
            raise ValueError("Only the Mac can switch deal alerts on or off.")
        import deals
        deals.install() if b.get("on") else deals.uninstall()
        return {"ok": True}
    if path in ("/api/deals/push", "/api/deals/email", "/api/deals/test"):
        if not local or PHONE:
            raise ValueError("Set up alerts in the app on the Mac.")
        import deals
        if path == "/api/deals/push":
            return {"topic": deals.set_ntfy(bool(b.get("on")))}
        if path == "/api/deals/email":
            return deals.save_email_setup(b.get("email"), b.get("app_password"))
        return deals.test_alert()
    raise NotFound(path)
