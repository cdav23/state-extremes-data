"""Builds the State Extremes feed: feed/<ST>.json for each of the 50 states.

Each file holds the state's highest and lowest temperatures so far today
(with times), the coolest high and warmest low, top gust, biggest swing,
driest air, rain totals, snow reports, pixel maps for the app, and the
state flag.

  python build_feed.py [--store PATH] [--out DIR] [--only NC,VA]

Each run fetches only what is new since the last run (IEM ASOS airports in
one request, IEM HADS gauges in batches, NWS snow reports in one request)
When IEM is down, airport readings come from aviationweather.gov instead
(no gauges or new snow reports until IEM is back).
and keeps the day's readings in a store file that the workflow carries
from run to run. A missing or stale store just means one bigger fetch.
"""
import argparse, csv, gzip, io, json, re, statistics, sys, threading, time, urllib.error, urllib.request
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from common import STATES, UA, miles, short_name  # noqa: E402
from geo import Map  # noqa: E402

IEM = "https://mesonet.agron.iastate.edu"
AWC = "https://aviationweather.gov/api/data/metar"
AWC_ROWS = 400            # aviationweather.gov returns at most this many reports per request (newest first)
AWC_THREADS = 4          # requests at a time (the site allows 100 a minute)
AWC_BUDGET = 300          # seconds: airports not caught up by then finish on the next run
HADS_BATCH = 450          # station ids per HADS request (URL length limit)
HADS_LOOKBACK = 3         # hours: satellite-relayed gauges arrive late
HADS_BUDGET = 240         # seconds: past this, the rest of the gauge batches wait for the next run
ASOS_LOOKBACK = 0.75      # hours
LAST = HERE / "state" / "last.json"


def log(*a):
    print(*a, flush=True)


class RateLimited(Exception):
    """IEM answered 429 Too Many Requests: retrying only makes it worse."""


def _fetch(url, timeout):
    """One request with a hard wall-clock limit: urlopen's timeout only covers
    a silent socket, and a server that trickles or stalls can hold it far longer.
    A request that runs over is left to its (daemon) thread."""
    box = {}

    def go():
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=timeout) as r:
                box["v"] = r.read().decode("utf-8", "replace")
        except BaseException as e:
            box["e"] = e
    t = threading.Thread(target=go, daemon=True)
    t.start()
    t.join(timeout + 5)
    if t.is_alive():
        raise TimeoutError(f"no full reply in {timeout + 5} s")
    if "e" in box:
        raise box["e"]
    return box["v"]


def get(url, tries=4, timeout=120):
    for i in range(tries):
        try:
            time.sleep(1.0)
            return _fetch(url, timeout)
        except urllib.error.HTTPError as e:
            if e.code == 429:
                raise RateLimited(url[:100]) from e
            if i == tries - 1:
                raise
            log("  retry", url[:100], e)
            time.sleep(8 * (i + 1))
        except Exception as e:
            if i == tries - 1:
                raise
            log("  retry", url[:100], e)
            time.sleep(8 * (i + 1))


def iso(t):
    return t.strftime("%Y-%m-%dT%H:%MZ")


# ---------- store: today's readings for every station ----------
# stn[sid] = {"d": local date, "T": [[utc minute, F*10], ...], "R": {hour: in}, "G": [mph, min], "H": [rh, min]}

def load_store(p):
    try:
        with gzip.open(p, "rt") as f:
            s = json.load(f)
        if s.get("v") == 2:
            return s
    except Exception:
        pass
    return {"v": 2, "asos_to": None, "hads_to": None, "stn": {}}


def save_store(p, s):
    p.parent.mkdir(parents=True, exist_ok=True)
    with gzip.open(p, "wt") as f:
        json.dump(s, f, separators=(",", ":"))


def umin(t):
    return int(t.timestamp() // 60)


def from_umin(m):
    return datetime.fromtimestamp(m * 60, tz=timezone.utc)


def fetch_asos(stores, sts, ets, day_of):
    nets = "&".join(f"network={st}_ASOS" for st in STATES)
    url = (f"{IEM}/cgi-bin/request/asos.py?{nets}&data=tmpf&data=p01i&data=gust&data=relh&sts={iso(sts)}&ets={iso(ets)}"
           "&tz=Etc/UTC&format=onlycomma&latlon=no&missing=M&trace=T&report_type=3&report_type=4")
    n = 0
    for r in csv.DictReader(io.StringIO(get(url, tries=2, timeout=120))):
        s = stores(r["station"])
        if s is None:
            continue
        t = datetime.fromisoformat(r["valid"]).replace(tzinfo=timezone.utc)
        if not day_of(r["station"], t):
            continue
        m = umin(t)
        n += 1
        if r["tmpf"] not in ("M", ""):
            s["T"].append([m, round(float(r["tmpf"]) * 10)])
        g = r.get("gust", "M")
        if g not in ("M", ""):
            v = float(g) * 1.15078
            if v <= 130 and v > (s["G"] or [0])[0]:
                s["G"] = [round(v, 1), m]
        h = r.get("relh", "M")
        if h not in ("M", "") and 5 <= float(h) <= 100 and float(h) < (s["H"] or [999])[0]:
            s["H"] = [round(float(h), 1), m]
        p = r["p01i"]
        if p not in ("M", ""):
            v = 0.0001 if p == "T" else float(p)
            # p01i builds through the hour and resets after the routine
            # report just before the hour; keep each hour's largest value
            hk = (t + timedelta(minutes=8)).strftime("%d%H")
            s["R"][hk] = max(s["R"].get(hk, 0), v)
    return n


def iem_up():
    """Quick look before the IEM requests, so a dead server doesn't burn
    the job's time on timeouts."""
    for i in range(2):
        try:
            _fetch(IEM + "/", 20)
            return True
        except urllib.error.HTTPError as e:
            if e.code < 500:
                return True
        except Exception:
            pass
        time.sleep(5)
    return False


def icao(sid, st):
    if len(sid) != 3:
        return sid
    return ("PA" if st == "AK" else "PH" if st == "HI" else "K") + sid


def awc_rows(rows, by_icao, stores, day_of):
    n = 0
    for r in rows:
        sid = by_icao.get(r.get("icaoId"))
        s = stores(sid) if sid else None
        if s is None or not r.get("obsTime"):
            continue
        t = datetime.fromtimestamp(r["obsTime"], timezone.utc)
        if not day_of(sid, t):
            continue
        m = umin(t)
        n += 1
        c = r.get("temp")
        tg = re.search(r" T([01])(\d{3})([01])(\d{3})", r.get("rawOb") or "")
        if tg:   # remarks T-group: tenths of a degree
            c = int(tg[2]) / 10 * (-1 if tg[1] == "1" else 1)
        if c is not None:
            s["T"].append([m, round((c * 9 / 5 + 32) * 10)])
        g = r.get("wgst")
        if g:
            v = float(g) * 1.15078
            if v <= 130 and v > (s["G"] or [0])[0]:
                s["G"] = [round(v, 1), m]
        d = r.get("dewp")
        if c is not None and d is not None:
            h = 100 * np.exp(17.625 * d / (243.04 + d)) / np.exp(17.625 * c / (243.04 + c))
            if 5 <= h <= 100 and h < (s["H"] or [999])[0]:
                s["H"] = [round(float(h), 1), m]
        p = r.get("precip")
        if p is not None:
            v = max(float(p), 0.0001)
            hk = (t + timedelta(minutes=8)).strftime("%d%H")
            s["R"][hk] = max(s["R"].get(hk, 0), v)
    return n


def fetch_awc(asos, stores, marks, base, now, day_of):
    """Airport reports from aviationweather.gov while IEM is down.
    asos: {sid: state}; marks: {sid: iso time fetched up to}; base: window
    start for airports with no mark. -> (readings, airports caught up, airports)"""
    by_icao = {icao(sid, st): sid for sid, st in asos.items()}
    groups = defaultdict(list)
    for code, sid in by_icao.items():
        t = datetime.fromisoformat(marks[sid]) - timedelta(hours=ASOS_LOOKBACK) if sid in marks else base
        hrs = max(1, min(24, -(-(now - t) // timedelta(hours=1))))
        groups[hrs].append(code)
    todo = []
    for hrs, codes in sorted(groups.items()):
        size = max(4, AWC_ROWS // (hrs * 2 + 2))
        todo += [(codes[i:i + size], hrs) for i in range(0, len(codes), size)]

    def ask(job):
        codes, hrs = job
        try:
            return json.loads(get(f"{AWC}?ids={','.join(codes)}&format=json&hours={hrs}", tries=3, timeout=60) or "[]")
        except Exception as e:
            log("  awc batch failed", hrs, codes[0], e)
            return None

    n = done = 0
    t0 = time.time()
    with ThreadPoolExecutor(AWC_THREADS) as pool:
        while todo and time.time() - t0 < AWC_BUDGET:
            jobs, todo = todo[:AWC_THREADS * 4], todo[AWC_THREADS * 4:]
            for (codes, hrs), rows in zip(jobs, pool.map(ask, jobs)):
                if rows is None:
                    continue
                if len(rows) >= AWC_ROWS and len(codes) > 1:
                    # cut off: the oldest reports are missing, so ask in halves
                    h = len(codes) // 2
                    todo += [(codes[:h], hrs), (codes[h:], hrs)]
                    continue
                n += awc_rows(rows, by_icao, stores, day_of)
                for code in codes:
                    marks[by_icao[code]] = now.isoformat()
                done += len(codes)
    return n, done, len(by_icao)


def fetch_hads(ids, stores, sts, ets, day_of):
    """-> (readings, failed batches, batches)"""
    n = bad = 0
    nb = (len(ids) + HADS_BATCH - 1) // HADS_BATCH
    t0 = time.time()
    for i in range(0, len(ids), HADS_BATCH):
        if time.time() - t0 > HADS_BUDGET:
            log(f"  hads out of time, {nb - i // HADS_BATCH} batches left for the next run")
            bad += nb - i // HADS_BATCH
            break
        qs = "&".join("stations=" + s for s in ids[i:i + HADS_BATCH])
        try:
            txt = get(f"{IEM}/cgi-bin/request/hads.py?{qs}&sts={iso(sts)}&ets={iso(ets)}&what=txt&delim=comma",
                      tries=1, timeout=60)
        except RateLimited:
            log(f"  hads rate-limited (429), {nb - i // HADS_BATCH} batches left for the next run")
            bad += nb - i // HADS_BATCH
            break
        except Exception as e:
            log("  hads batch failed", i, e)
            bad += 1
            continue
        rd = csv.reader(io.StringIO(txt))
        head = next(rd, None)
        if not head or head[0] != "station":
            continue
        tcols = [j for j, c in enumerate(head) if c.startswith("TA") and not re.match(r"TA.R.[XN]", c)]
        pcols = [j for j, c in enumerate(head) if c.startswith("PPH")]
        for row in rd:
            if len(row) < 2:
                continue
            s = stores(row[0])
            if s is None:
                continue
            t = datetime.fromisoformat(row[1]).replace(tzinfo=timezone.utc)
            if not day_of(row[0], t):
                continue
            m = umin(t)
            n += 1
            for j in tcols:
                if j < len(row) and row[j]:
                    s["T"].append([m, round(float(row[j]) * 10)])
                    break
            for j in pcols:
                if j < len(row) and row[j]:
                    hk = t.strftime("%d%H")
                    s["R"][hk] = max(s["R"].get(hk, 0), float(row[j]))
                    break
    return n, bad, nb


def fetch_snow(sts, ets):
    """NWS local storm reports of snow, by state: {ST: [{name, v, lat, lon, t}]}."""
    g = json.loads(get(f"{IEM}/geojson/lsr.geojson?sts={iso(sts)}&ets={iso(ets)}", tries=2, timeout=60))
    out = defaultdict(list)
    for ft in g.get("features", []):
        p = ft["properties"]
        tt = (p.get("typetext") or "").upper()
        if "SNOW" not in tt or "BLOWING" in tt or p.get("magf") in (None, "") or p.get("state") not in STATES:
            continue
        v = float(p["magf"])
        if not 0 < v <= 120:
            continue
        lon, lat = ft["geometry"]["coordinates"]
        out[p["state"]].append({"city": p.get("city") or "", "v": v, "lat": lat, "lon": lon, "t": p.get("valid")})
    return out


# ---------- glitch filters ----------

def clean_series(obs):
    """[(utc min, F)] -> kept obs. Drops impossible values, one-reading
    spikes (8 F off the median of readings within 90 minutes) and sensors
    stuck on one value all day."""
    obs = sorted(set((m, v) for m, v in obs if -60 <= v <= 130))
    if not obs:
        return []
    ms = np.array([m for m, _ in obs])
    vs = np.array([v for _, v in obs])
    keep = []
    for i in range(len(obs)):
        lo, hi = np.searchsorted(ms, ms[i] - 90), np.searchsorted(ms, ms[i] + 90, side="right")
        near = np.concatenate([vs[lo:i], vs[i + 1:hi]])
        if len(near) >= 2 and abs(vs[i] - np.median(near)) > 8:
            continue
        keep.append(obs[i])
    if len(keep) >= 8 and len(set(v for _, v in keep)) == 1:
        return []
    return keep


def dist_matrix(lat, lon):
    la, lo = np.radians(lat), np.radians(lon)
    x = (lo[:, None] - lo[None, :]) * np.cos((la[:, None] + la[None, :]) / 2)
    y = la[:, None] - la[None, :]
    return 3958.8 * np.sqrt(x * x + y * y)


def neighbor_check(ids, vals, lat, lon, elev, tol, kind):
    """Each station vs the elevation-adjusted median of its 6 nearest
    neighbours within 75 miles (3.5 F per 1000 ft); returns ids that
    disagree by more than tol in the suspicious direction (or 1.6 x tol
    either way)."""
    if len(ids) < 4:
        return {}
    D = dist_matrix(lat, lon)
    np.fill_diagonal(D, np.inf)
    bad = {}
    order = np.argsort(D, axis=1)[:, :6]
    for i, s in enumerate(ids):
        nb = [j for j in order[i] if D[i, j] <= 75]
        if len(nb) < 3:
            continue
        med = float(np.median([vals[j] - (elev[i] - elev[j]) * 0.0035 for j in nb]))
        off = vals[i] - med
        t = tol[i] if isinstance(tol, (list, np.ndarray)) else tol
        if (kind == "hi" and off > t) or (kind == "lo" and off < -t) or abs(off) > t * 1.6:
            bad[s] = round(off, 1)
    return bad


def anchor_check(rows, stns, loose):
    """Gauges vs the nearest airports. Each station's average reading is
    compared with the elevation-adjusted median average of the 3 nearest
    airports within 60 miles. A gauge that fits once its numbers are read
    as Celsius is converted (some report Celsius under a Fahrenheit code);
    one still more than 15 F off is dropped."""
    air = [s for s in rows if stns[s]["net"] == "ASOS" and rows[s]["n"] >= 8]
    if len(air) < 3:
        return
    alat = np.array([stns[s]["lat"] for s in air])
    alon = np.array([stns[s]["lon"] for s in air])
    amean = np.array([rows[s]["mean"] for s in air])
    aelev = np.array([stns[s]["elev"] for s in air], dtype=float)
    for s in [s for s in rows if stns[s]["net"] != "ASOS"]:
        m = stns[s]
        la, lo = np.radians(m["lat"]), np.radians(m["lon"])
        d = 3958.8 * np.sqrt(((np.radians(alon) - lo) * np.cos(la)) ** 2 + (np.radians(alat) - la) ** 2)
        near = [i for i in np.argsort(d)[:3] if d[i] <= 60]
        if len(near) < 2:
            continue
        ref = float(np.median([amean[i] - (m["elev"] - aelev[i]) * 0.0035 for i in near]))
        diff = rows[s]["mean"] - ref
        if abs(diff) <= 12 * loose:
            continue
        r = rows[s]
        if abs(r["mean"] * 1.8 + 32 - ref) < 6 * loose:
            for k in ("hi", "lo"):
                r[k] = (r[k][0], r[k][1] * 1.8 + 32)
            r["mean"] = r["mean"] * 1.8 + 32
            r["celsius"] = True
        elif abs(diff) > 15 * loose:
            del rows[s]


def sun_check(rows, stns, loose, already):
    """A gauge's high more than 7 F above every one of the 3 nearest
    airports within 50 miles (elevation-adjusted) is a sun-heated sensor."""
    air = [s for s in rows if stns[s]["net"] == "ASOS" and rows[s]["n"] >= 8 and s not in already]
    bad = {}
    if len(air) < 3:
        return bad
    alat = np.radians([stns[s]["lat"] for s in air])
    alon = np.radians([stns[s]["lon"] for s in air])
    ahi = np.array([rows[s]["hi"][1] for s in air])
    aelev = np.array([stns[s]["elev"] for s in air], dtype=float)
    for s in rows:
        m = stns[s]
        if m["net"] == "ASOS" or s in already:
            continue
        la, lo = np.radians(m["lat"]), np.radians(m["lon"])
        d = 3958.8 * np.sqrt(((alon - lo) * np.cos(la)) ** 2 + (alat - la) ** 2)
        near = [i for i in np.argsort(d)[:3] if d[i] <= 50]
        if len(near) < 2:
            continue
        top = max(ahi[i] - (m["elev"] - aelev[i]) * 0.0035 for i in near)
        if rows[s]["hi"][1] - top > 7 * loose:
            bad[s] = round(rows[s]["hi"][1] - top, 1)
    return bad


# ---------- one state ----------

def state_feed(ab, stns, store, maps, flags, snow, last, now):
    name, tzname = STATES[ab]
    tz = ZoneInfo(tzname)
    day = now.astimezone(tz).date().isoformat()
    mL, mS = Map(saved=maps[ab]["L"]), Map(saved=maps[ab]["S"])
    loose = 1.8 if ab == "AK" else 1.0   # winter inversions

    def hm(m):
        return from_umin(m).astimezone(tz).strftime("%H:%M")

    rows = {}
    for sid, meta in stns.items():
        s = store["stn"].get(sid)
        if not s or s["d"] != day:
            continue
        k = clean_series([(m, v / 10) for m, v in s["T"]])
        if len(k) < 3:
            continue
        hi = max(k, key=lambda o: (o[1], -o[0]))
        lo = min(k, key=lambda o: (o[1], o[0]))
        rows[sid] = {"hi": hi, "lo": lo, "first": k[0][0], "last": k[-1][0], "n": len(k),
                     "mean": sum(v for _, v in k) / len(k)}
    anchor_check(rows, stns, loose)
    ids = sorted(rows)
    lat = np.array([stns[s]["lat"] for s in ids])
    lon = np.array([stns[s]["lon"] for s in ids])
    elev = np.array([stns[s]["elev"] for s in ids], dtype=float)
    def two_pass(key, tol, kind):
        # the worst readings come out first so they can't prop up their
        # neighbours' medians on the second pass
        vals = [rows[s][key][1] for s in ids]
        first = neighbor_check(ids, vals, lat, lon, elev, tol * 1.6, kind)
        keep = [i for i, s in enumerate(ids) if s not in first]
        # unshielded gauges get a tighter leash than airport sensors
        tl = [tol * (1.0 if stns[ids[i]]["net"] == "ASOS" else 7.0 / 9.0) for i in keep]
        bad = neighbor_check([ids[i] for i in keep], [vals[i] for i in keep], lat[keep], lon[keep], elev[keep], tl, kind)
        bad.update(first)
        return bad

    bad_hi = two_pass("hi", 9 * loose, "hi")
    bad_lo = two_pass("lo", 12 * loose, "lo")
    bad_hi.update(sun_check(rows, stns, loose, bad_hi))

    def ent(sid, v, m=None, nm=None, la=None, lo_=None):
        st = stns.get(sid, {})
        la = st.get("lat") if la is None else la
        lo_ = st.get("lon") if lo_ is None else lo_
        nm = nm or st["name"]
        return {"name": nm, "s": st.get("s") if not nm or nm == st.get("name") else short_name(nm),
                "v": v, "t": hm(m) if m is not None else "", "L": mL.xy(la, lo_), "S": mS.xy(la, lo_)}

    def uniq(L, n=4):
        seen, out = set(), []
        for e in L:
            key = e["name"][3:] if e["name"].startswith("NR ") else e["name"]
            if key not in seen:
                seen.add(key)
                out.append(e)
            if len(out) == n:
                break
        return out

    ok_hi = [s for s in ids if s not in bad_hi]
    ok_lo = [s for s in ids if s not in bad_lo]
    high = uniq(ent(s, round(rows[s]["hi"][1]), rows[s]["hi"][0]) for s in
                sorted(ok_hi, key=lambda s: (-round(rows[s]["hi"][1]), rows[s]["hi"][0])))
    low = uniq(ent(s, round(rows[s]["lo"][1]), rows[s]["lo"][0]) for s in
               sorted(ok_lo, key=lambda s: (round(rows[s]["lo"][1]), rows[s]["lo"][0])))
    end = max((r["last"] for r in rows.values()), default=umin(now))
    t0 = min((r["first"] for r in rows.values()), default=umin(now))
    # Coolest high: only stations still reporting in the last 2 hours, so a
    # gauge that quit at 9 AM can't claim it. Warmest low: only stations
    # reporting since within an hour of midnight, so the whole night counts.
    cool = uniq(ent(s, round(rows[s]["hi"][1]), rows[s]["hi"][0]) for s in
                sorted((s for s in ok_hi if s not in bad_lo and rows[s]["n"] >= 8 and end - rows[s]["last"] <= 120),
                       key=lambda s: (round(rows[s]["hi"][1]), rows[s]["hi"][0])))
    warm = uniq(ent(s, round(rows[s]["lo"][1]), rows[s]["lo"][0]) for s in
                sorted((s for s in ok_lo if s not in bad_hi and rows[s]["n"] >= 8 and rows[s]["first"] - t0 <= 60),
                       key=lambda s: (-round(rows[s]["lo"][1]), rows[s]["lo"][0])))

    def peak(key, top, lim):
        D = {sid: store["stn"][sid][key] for sid in stns if stns[sid]["net"] == "ASOS"
             and sid in store["stn"] and store["stn"][sid]["d"] == day and store["stn"][sid][key]}
        for sid, (v, m) in sorted(D.items(), key=lambda x: -x[1][0] if top else x[1][0]):
            a = stns[sid]
            nb = [D[o][0] for o in D if o != sid and miles((a["lat"], a["lon"]), (stns[o]["lat"], stns[o]["lon"])) <= 60]
            if nb and ((top and v > max(nb) * 1.8 and v > 40) or (not top and v < min(nb) - lim)):
                continue
            return [ent(sid, round(v), m)]
        return []

    gust, dry = peak("G", True, 0), peak("H", False, 25)
    sw = sorted(((round(rows[s]["hi"][1]) - round(rows[s]["lo"][1]), s) for s in ids
                 if s not in bad_hi and s not in bad_lo and rows[s]["n"] >= 8), key=lambda x: (-x[0], x[1]))
    swing = [{"name": stns[s]["name"], "s": stns[s]["s"], "v": d, "lo": round(rows[s]["lo"][1]),
              "hi": round(rows[s]["hi"][1])} for d, s in sw[:1]]

    # Rain: hourly amounts over 4 in. are dropped; a total needs a neighbour
    # within 30 miles with a quarter of it, and 0.25 in.+ at a gauge whose
    # neighbours within 25 miles are mostly dry is a lone glitch.
    tot = {}
    for sid in stns:
        s = store["stn"].get(sid)
        if s and s["d"] == day and s["R"]:
            tot[sid] = sum(x for x in s["R"].values() if x <= 4.0)
    rid = sorted(tot)
    bad_rain = set()
    if rid:
        D = dist_matrix(np.array([stns[s]["lat"] for s in rid]), np.array([stns[s]["lon"] for s in rid]))
        V = np.array([tot[s] for s in rid])
        for i, s in enumerate(rid):
            v = V[i]
            if v < 0.10:
                continue
            nb30 = (D[i] <= 30) & (np.arange(len(rid)) != i)
            nb25 = (D[i] <= 25) & (np.arange(len(rid)) != i)
            dry25 = nb25 & (V < 0.01)
            lone = v >= 0.25 and nb25.sum() >= 3 and dry25.sum() * 3 >= nb25.sum() * 2
            if not (V[nb30] >= v * 0.25).any() or lone:
                bad_rain.add(s)
    wet = sorted((s for s in rid if s not in bad_rain and tot[s] >= 0.01), key=lambda s: -tot[s])
    rain = uniq(ent(s, round(tot[s], 2)) for s in wet)

    # Snow: NWS spotter/co-op reports for today, best per place.
    best = {}
    for r in snow.get(ab, []):
        c = r["city"].upper()
        parts = c.split(" ")
        nm = ("NR " + " ".join(parts[2:]) if parts and parts[0].replace(".", "").isdigit() and len(parts) > 2 else c)
        if nm not in best or r["v"] > best[nm]["v"]:
            best[nm] = {"name": nm, "v": r["v"], "lat": r["lat"], "lon": r["lon"]}
    sn = sorted(best.values(), key=lambda e: -e["v"])
    snow_today = None
    if sn:
        snow_today = {"n": len(sn), "top": [ent(None, e["v"], None, e["name"], e["lat"], e["lon"]) for e in sn[:3]],
                      "dotsL": [mL.xy(e["lat"], e["lon"]) + [e["v"]] for e in sn],
                      "dotsS": [mS.xy(e["lat"], e["lon"]) + [e["v"]] for e in sn]}
        if sn[0]["v"] >= 1.0 or (sn[0]["v"] >= 0.1 and len(sn) >= 2):
            last.setdefault(ab, {})["snow"] = {"date": day, "v": sn[0]["v"], "name": sn[0]["name"]}
    if rain and rain[0]["v"] >= 0.05:
        last.setdefault(ab, {})["rain"] = {"date": day, "v": rain[0]["v"], "name": rain[0]["name"]}

    def last_of(k):
        e = (last.get(ab) or {}).get(k)
        if not e or e["date"] == day:
            return None
        return dict(e, s=short_name(e["name"]))

    hi_pts = [(stns[s]["lat"], stns[s]["lon"], rows[s]["hi"][1]) for s in ok_hi]
    lo_pts = [(stns[s]["lat"], stns[s]["lon"], rows[s]["lo"][1]) for s in ok_lo]
    rain_pts = [(stns[s]["lat"], stns[s]["lon"], tot[s]) for s in rid if s not in bad_rain]
    asof = max((r["last"] for r in rows.values()), default=umin(now))
    return {
        "v": 1, "abbr": ab, "name": name.upper(), "date": day, "as_of": hm(asof), "built": now.strftime("%Y-%m-%dT%H:%MZ"),
        "n_temp": len(rows), "n_rain": len(tot), "n_wet": len(wet),
        "mapL": [mL.w, mL.h], "mapS": [mS.w, mS.h], "smode": maps[ab]["smode"], "flag": flags.get(ab),
        "high": high, "low": low, "cool_high": cool[:3], "warm_low": warm[:3],
        "gust": gust, "dry": dry, "swing": swing, "rain": rain[:3],
        "hiL": mL.grid(hi_pts, -40, 110), "hiS": mS.grid(hi_pts, -40, 110),
        "loL": mL.grid(lo_pts, -40, 110), "loS": mS.grid(lo_pts, -40, 110),
        "rainL": mL.grid(rain_pts, 0, 6.2) if wet else None, "rainS": mS.grid(rain_pts, 0, 6.2) if wet else None,
        "snow": snow_today, "last_snow": last_of("snow"), "last_rain": last_of("rain"),
        "filtered": {"high": len(bad_hi), "low": len(bad_lo), "rain": len(bad_rain)},
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--store", default=str(HERE.parent / "cache" / "store.json.gz"))
    ap.add_argument("--out", default=str(HERE.parent / "feed"))
    ap.add_argument("--only")
    a = ap.parse_args()
    t_start = time.time()
    now = datetime.now(timezone.utc).replace(second=0, microsecond=0)
    stns = json.loads((HERE / "stations.json").read_text())
    maps = json.loads((HERE / "maps.json").read_text())
    flags = json.loads((HERE / "flags.json").read_text())
    last = json.loads(LAST.read_text()) if LAST.exists() else {}
    only = a.only.split(",") if a.only else list(STATES)
    store = load_store(Path(a.store))
    # each state's "today" starts at its own local midnight
    start = {ab: datetime.combine(now.astimezone(ZoneInfo(tz)).date(), datetime.min.time(), ZoneInfo(tz)).astimezone(timezone.utc)
             for ab, (_, tz) in STATES.items()}
    day = {ab: now.astimezone(ZoneInfo(tz)).date().isoformat() for ab, (_, tz) in STATES.items()}
    earliest = min(start.values())

    def stores(sid):
        m = stns.get(sid)
        if not m:
            return None
        s = store["stn"].get(sid)
        if not s or s["d"] != day[m["st"]]:
            s = store["stn"][sid] = {"d": day[m["st"]], "T": [], "R": {}, "G": None, "H": None}
        return s

    def day_of(sid, t):
        return t >= start[stns[sid]["st"]]

    # drop stations whose day has rolled over
    for sid in list(store["stn"]):
        if sid not in stns or store["stn"][sid]["d"] != day[stns[sid]["st"]]:
            del store["stn"][sid]

    def since(key, back):
        t = store.get(key)
        t = datetime.fromisoformat(t) - timedelta(hours=back) if t else earliest
        return max(t, earliest)

    # A source that fails is skipped for this run: the feed still publishes
    # from everything already stored, and its "fetched up to" mark stays put
    # so the next run asks for the missed window again.
    sa = since("asos_to", ASOS_LOOKBACK)
    up = iem_up()
    asos_ok = up
    if up:
        try:
            n = fetch_asos(stores, sa, now + timedelta(minutes=1), day_of)
            store["asos_to"] = now.isoformat()
            store.pop("awc_to", None)
            log(f"asos {n} obs since {sa:%H:%MZ}")
        except Exception as e:
            asos_ok = False
            log(f"asos FAILED this run, kept stored readings: {e}")
    else:
        log("IEM not answering: skipping its airport, gauge and snow requests")
    if not asos_ok:
        asos = {sid: m["st"] for sid, m in stns.items() if m["net"] != "DCP"}
        n, done, na = fetch_awc(asos, stores, store.setdefault("awc_to", {}), sa, now, day_of)
        log(f"aviationweather.gov {n} obs ({done}/{na} airports caught up)")
        if n == 0 and not up:
            raise SystemExit("IEM and aviationweather.gov both unreachable")
    if up:
        dcp = sorted(s for s, m in stns.items() if m["net"] == "DCP")
        sh = since("hads_to", HADS_LOOKBACK)
        n, bad, nb = fetch_hads(dcp, stores, sh, now + timedelta(minutes=1), day_of)
        if bad == 0:
            store["hads_to"] = now.isoformat()
        log(f"hads {n} obs since {sh:%H:%MZ} ({len(dcp)} gauges, {bad}/{nb} batches failed)")
    # dedupe readings that came in twice (overlapping windows)
    for s in store["stn"].values():
        s["T"] = sorted({m: v for m, v in s["T"]}.items())
        s["T"] = [list(x) for x in s["T"]]
    try:
        if not up:
            raise RuntimeError("IEM down")
        snow = fetch_snow(earliest, now + timedelta(minutes=1))
        store["snow"] = snow
    except Exception as e:
        # keep the last reports we had rather than showing no snow
        log(f"snow reports FAILED this run, kept the last ones: {e}")
        snow = store.get("snow") or {}
    save_store(Path(a.store), store)
    snow = {ab: [r for r in L if r["t"] and datetime.fromisoformat(r["t"].replace("Z", "+00:00")) >= start[ab]]
            for ab, L in snow.items()}
    log("snow reports", {k: len(v) for k, v in snow.items() if v})
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    by_state = defaultdict(dict)
    for sid, m in stns.items():
        by_state[m["st"]][sid] = m
    index = {}
    for ab in only:
        f = state_feed(ab, by_state[ab], store, maps, flags, snow, last, now)
        (out / f"{ab}.json").write_text(json.dumps(f, separators=(",", ":")))
        index[ab] = {"as_of": f["as_of"], "n": f["n_temp"], "hi": f["high"][0]["v"] if f["high"] else None,
                     "lo": f["low"][0]["v"] if f["low"] else None}
    (out / "index.json").write_text(json.dumps({"built": now.isoformat(), "states": index}, separators=(",", ":")))
    LAST.parent.mkdir(exist_ok=True)
    LAST.write_text(json.dumps(last, indent=1, sort_keys=True))
    log(f"built {len(only)} states in {time.time() - t_start:.0f}s")


if __name__ == "__main__":
    main()
