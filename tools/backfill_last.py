"""One-time fill of model/state/last.json: each state's most recent snow
(NWS storm reports, walking back a month at a time) and most recent rain
(airport daily totals). After this the feed keeps it current.

  python tools/backfill_last.py [--months 36]"""
import argparse, json, sys, time, urllib.request
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "model"))
from common import STATES, UA  # noqa: E402

LAST = ROOT / "model" / "state" / "last.json"


def get(url):
    for i in range(4):
        try:
            time.sleep(1.5)
            with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=300) as r:
                return json.loads(r.read())
        except Exception as e:
            if i == 3:
                raise
            print("  retry", e)
            time.sleep(10 * (i + 1))


def snow_name(city):
    parts = city.upper().split(" ")
    return "NR " + " ".join(parts[2:]) if parts and parts[0].replace(".", "").isdigit() and len(parts) > 2 else city.upper()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--months", type=int, default=36)
    a = ap.parse_args()
    now = datetime.now(timezone.utc)
    today = {ab: now.astimezone(ZoneInfo(tz)).date() for ab, (_, tz) in STATES.items()}
    last = json.loads(LAST.read_text()) if LAST.exists() else {}
    # snow: newest day per state with 1 in.+ or 2+ reports of 0.1 in.+,
    # asked state by state (the archive caps an answer at 10,000 reports)
    for ab in STATES:
        if "snow" in last.get(ab, {}):
            continue
        end = now
        for _ in range(a.months // 3):
            start = end - timedelta(days=92)
            g = get(f"https://mesonet.agron.iastate.edu/geojson/lsr.geojson?states={ab}"
                    f"&sts={start:%Y-%m-%dT%H:%MZ}&ets={end:%Y-%m-%dT%H:%MZ}")
            days = {}
            for ft in g["features"]:
                p = ft["properties"]
                tt = (p.get("typetext") or "").upper()
                if p.get("state") != ab or "SNOW" not in tt or "BLOWING" in tt or p.get("magf") in (None, ""):
                    continue
                v = float(p["magf"])
                if not 0 < v <= 120:
                    continue
                d = datetime.fromisoformat(p["valid"].replace("Z", "+00:00")).astimezone(ZoneInfo(STATES[ab][1])).date()
                if d < today[ab]:
                    days.setdefault(d, []).append((v, snow_name(p.get("city") or "")))
            hit = None
            for d in sorted(days, reverse=True):
                L = sorted(days[d], reverse=True)
                if L[0][0] >= 1.0 or (L[0][0] >= 0.1 and len(L) >= 2):
                    hit = (d, L[0])
                    break
            if hit:
                last.setdefault(ab, {})["snow"] = {"date": hit[0].isoformat(), "v": hit[1][0], "name": hit[1][1]}
                break
            end = start
        print(ab, "snow", last.get(ab, {}).get("snow"))
    # rain: newest day with an airport total of 0.05 in.+ (this month and last)
    st = json.loads((ROOT / "model" / "stations.json").read_text())
    for ab in STATES:
        if "rain" in last.get(ab, {}):
            continue
        best = None
        t = today[ab]
        for y, mo in ((t.year, t.month), ((t.replace(day=1) - timedelta(days=1)).year, (t.replace(day=1) - timedelta(days=1)).month)):
            g = get(f"https://mesonet.agron.iastate.edu/api/1/daily.json?network={ab}_ASOS&year={y}&month={mo}")
            for r in g.get("data", []):
                d = date.fromisoformat(r["date"])
                p = r.get("precip")
                if d >= t or p is None or p < 0.05 or p > 15 or r["station"] not in st:
                    continue
                if best is None or (d, p) > (best[0], best[1]):
                    best = (d, p, st[r["station"]]["name"])
            if best:
                break
        if best:
            last.setdefault(ab, {})["rain"] = {"date": best[0].isoformat(), "v": round(best[1], 2), "name": best[2]}
        print(ab, "rain", best)
    LAST.parent.mkdir(exist_ok=True)
    LAST.write_text(json.dumps(last, indent=1, sort_keys=True))


if __name__ == "__main__":
    main()
