"""Builds model/stations.json: every airport (ASOS/AWOS) and every gauge
(HADS/DCP) in the 50 states that reports air temperature or rain, with a
readable place name.

  python tools/stations.py [--gaz 2023_Gaz_place_national.txt]

Run by hand or weekly by the workflow. Sources: IEM network lists and the
IEM current-conditions table (which gauges carry a temperature or rain
sensor); Census gazetteer for place names.
"""
import argparse, io, json, math, re, sys, time, urllib.request, zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "model"))
from common import STATES, UA, miles, short_name  # noqa: E402

GAZ_URL = "https://www2.census.gov/geo/docs/maps-data/data/gazetteer/2023_Gazetteer/2023_Gaz_place_national.zip"

# Airports go by the city they serve, not the nearest town.
AIRPORT_CITY = {"IXA": "ROANOKE RAPIDS", "AVL": "ASHEVILLE", "HKY": "HICKORY", "RDU": "RALEIGH-DURHAM",
                "HSE": "HATTERAS", "EWN": "NEW BERN", "NKT": "CHERRY POINT", "MRH": "BEAUFORT", "TNB": "BOONE",
                "DFW": "DALLAS-FT WORTH", "IAH": "HOUSTON", "MSP": "MINNEAPOLIS", "SEA": "SEATTLE",
                "DCA": "WASHINGTON", "IAD": "DULLES", "BWI": "BALTIMORE", "JFK": "NEW YORK", "LGA": "NEW YORK",
                "EWR": "NEWARK", "ORD": "CHICAGO", "MDW": "CHICAGO", "ATL": "ATLANTA", "CVG": "COVINGTON",
                "MSY": "NEW ORLEANS", "SLC": "SALT LAKE CITY", "STL": "ST LOUIS", "LAX": "LOS ANGELES",
                "SFO": "SAN FRANCISCO", "PHX": "PHOENIX", "LAS": "LAS VEGAS", "DEN": "DENVER", "DTW": "DETROIT"}


CACHE = ROOT / "cache" / "stations"


def get(url, tries=4):
    import hashlib
    CACHE.mkdir(parents=True, exist_ok=True)
    cp = CACHE / hashlib.md5(url.encode()).hexdigest()
    if cp.exists() and time.time() - cp.stat().st_mtime < 86400:
        return cp.read_bytes()
    b = _get(url, tries)
    cp.write_bytes(b)
    return b


def _get(url, tries):
    for i in range(tries):
        try:
            time.sleep(1.5)
            with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=180) as r:
                return r.read()
        except Exception as e:
            if i == tries - 1:
                raise
            print("  retry", url[:90], e)
            time.sleep(10 * (i + 1))


def airport_name(raw):
    n = raw.upper().replace("_", " ")
    n = re.sub(r"\(.*?\)", "", n)
    n = n.split("/")[0]
    n = re.sub(r"\b(INTL|INTERNATIONAL|ARPT|AIRPORT|AIRPARK|AIRSTRIP|SEAPLANE BASE|SPB|HELIPORT|MUNI|MUNICIPAL|MCPL|"
               r"REGIONAL|RGNL|REG|FIELD|FLD|CO|COUNTY|CNTY|AFB|AAF|AF|AUX|NAS|NAF|NOLF|OLF|ARB|MCAS|ANGB|JRB|ASOS|AWOS|APT|"
               r"EXECUTIVE|EXEC|MEMORIAL|MEML|METRO|METROPOLITAN|DOWNTOWN|INDUSTRIAL)\b", "", n)
    n = re.sub(r"\s+", " ", n).strip(" -.,")
    n = re.sub(r" [A-Z]{2}$", "", n).split("-")[0].strip()
    n = re.sub(r"^(ST|SAINT)\.? ", "ST ", n)
    return n


def load_places(gaz):
    by = {}
    for line in gaz.splitlines()[1:]:
        f = line.split("\t")
        if len(f) < 12:
            continue
        name = re.sub(r" (city and borough|consolidated government.*|unified government.*|metropolitan government.*|"
                      r"municipality|city|town|village|CDP|borough|plantation|corporation)$", "", f[3].strip())
        name = re.sub(r"\s*\(.*?\)", "", name)
        by.setdefault(f[0], []).append((name.upper(), float(f[10]), float(f[11]), float(f[8])))
    return by


def place_label(lat, lon, pl):
    # Nearest place; "NR X" past 4 miles. Bigger places win ties a little,
    # and very long names lose a little so a CDP like "THE UNIVERSITY OF
    # VIRGINIA'S COLLEGE AT WISE" gives way to the town next door.
    def score(p):
        return miles((lat, lon), (p[1], p[2])) - min(p[3], 25) * 0.08 + max(0, len(p[0]) - 16) * 0.4
    best = min(pl, key=score)
    d = miles((lat, lon), (best[1], best[2]))
    return best[0] if d <= 4 else "NR " + best[0]


def in_state(P, lat, lon, buf=3.0):
    """Inside the state's outline, or within a few miles of it (piers,
    coastal stations); offshore platforms and buoys are left out."""
    from geo import Map
    if Map._inside(P, lat, lon):
        return True
    return any(miles((lat, lon), (y, x)) <= buf for p in P for x, y in p[::1])


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--gaz", help="local copy of 2023_Gaz_place_national.txt")
    a = ap.parse_args()
    if a.gaz:
        gaz = Path(a.gaz).read_text(encoding="latin-1")
    else:
        z = zipfile.ZipFile(io.BytesIO(get(GAZ_URL)))
        gaz = z.read(z.namelist()[0]).decode("latin-1")
    places = load_places(gaz)
    print("national current conditions (which gauges have temp/rain sensors)...")
    cur = json.loads(get("https://mesonet.agron.iastate.edu/api/1/currents.json?networkclass=DCP"))
    sensors = set()
    for x in cur["data"]:
        if x.get("tmpf") is not None or x.get("max_tmpf") is not None or x.get("pday") is not None:
            sensors.add(x["station"])
    print(" gauges with temp or rain:", len(sensors))
    from geo import polys
    gj = json.loads((ROOT / "tools" / "states.json").read_text())
    out = {}
    for st in STATES:
        P = polys(gj, STATES[st][0], st)
        pl = places[st]
        n0 = len(out)
        for net in ("ASOS", "DCP"):
            try:
                g = json.loads(get(f"https://mesonet.agron.iastate.edu/geojson/network/{st}_{net}.geojson"))
            except Exception as e:
                print(" ", st, net, "skipped:", e)
                continue
            for f in g["features"]:
                p = f["properties"]
                sid = p["sid"]
                if net == "DCP" and sid not in sensors:
                    continue
                if p.get("online") is False or sid in out:
                    continue
                lon, lat = f["geometry"]["coordinates"]
                if not in_state(P, lat, lon):
                    continue
                if net == "ASOS":
                    nm = AIRPORT_CITY.get(sid) or airport_name(p["sname"]) or place_label(lat, lon, pl)
                else:
                    nm = place_label(lat, lon, pl)
                out[sid] = {"st": st, "net": net, "lat": round(lat, 4), "lon": round(lon, 4),
                            "elev": round((p.get("elevation") or 0) * 3.281), "name": nm, "s": short_name(nm)}
        print(st, len(out) - n0)
    (ROOT / "model" / "stations.json").write_text(json.dumps(out, separators=(",", ":")))
    print("stations", len(out))


if __name__ == "__main__":
    main()
