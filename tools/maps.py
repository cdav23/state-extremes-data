"""Builds model/maps.json: for each state a 192-wide map (up to 80x30) and a
64-wide map (62x24 under a header for wide states, else down the left side,
up to 34x31).  python tools/maps.py"""
import json, sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "model"))
from common import STATES  # noqa: E402
from geo import Map, polys  # noqa: E402

gj = json.loads((ROOT / "tools" / "states.json").read_text())
out = {}
for ab, (name, _) in STATES.items():
    P = polys(gj, name, ab)
    L = Map(P, 80, 30)
    asp = L.w / L.h
    S = Map(P, 62, 24) if asp >= 1.6 else Map(P, 34, 31)
    out[ab] = {"L": L.save(), "S": S.save(), "smode": "wide" if asp >= 1.6 else "tall"}
    print(ab, L.w, L.h, out[ab]["smode"], S.w, S.h)
(ROOT / "model" / "maps.json").write_text(json.dumps(out, separators=(",", ":")))
