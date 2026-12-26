"""Run by GitHub Actions every day at noon IST (see .github/workflows/deals.yml): reads the public deal lists with the
app's own deals.py and saves them as deals/latest.json, which the iPhone app shows when it is online.
Only public market data goes here (deal names, ratings, yields). Nothing personal, no logins, no alerts."""
import json, shutil, sys
from pathlib import Path

SITE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SITE / "py"))
import engine, deals

engine.DATA.mkdir(parents=True, exist_ok=True)
out = SITE / "deals"; out.mkdir(exist_ok=True)
if (out / "seen.json").exists():            # keeps the NEW tags right from one day to the next
    shutil.copy(out / "seen.json", deals.SEEN)
r = deals.check(alert=False)
r["source"] = "daily public check (GitHub)"
r.pop("criteria", None); r["criteria"] = deals.DEFAULTS
(out / "latest.json").write_text(json.dumps(r, indent=1, default=str))
shutil.copy(deals.SEEN, out / "seen.json")
for k, v in r["status"].items():
    print(k, "ok" if v.get("ok") else v.get("error") or "not read", v.get("count", ""))
print(r["counts"])
