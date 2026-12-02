"""Builds model/flags.json: each state flag as tiny pixel art for the intro
page (36 wide on the 192 version, 20 wide on the 64), from the public-domain
flag renders on Wikimedia Commons.  python tools/flags.py [--only VA,NC]"""
import argparse, io, json, sys, time, urllib.parse, urllib.request
from pathlib import Path
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "model"))
from common import STATES, UA  # noqa: E402

FILE = {"GA": "Flag_of_Georgia_(U.S._state).svg", "WA": "Flag_of_Washington.svg"}
CACHE = ROOT / "cache" / "flags"
SIZES = {"L": (36, 27), "S": (20, 15)}


def src(ab):
    CACHE.mkdir(parents=True, exist_ok=True)
    p = CACHE / f"{ab}.png"
    if not p.exists():
        name = FILE.get(ab, "Flag_of_" + STATES[ab][0].replace(" ", "_") + ".svg")
        url = "https://commons.wikimedia.org/wiki/Special:FilePath/" + urllib.parse.quote(name) + "?width=480"
        time.sleep(1)
        with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=60) as r:
            p.write_bytes(r.read())
    return Image.open(p).convert("RGB")


def pixel_art(img, box, colors):
    bw, bh = box
    w, h = img.size
    # fit the box, keep the flag's shape
    s = min(bw / w, bh / h)
    tw, th = max(1, round(w * s)), max(1, round(h * s))
    small = img.resize((tw, th), Image.Resampling.BOX)
    q = small.quantize(colors=colors, method=Image.Quantize.MEDIANCUT, dither=Image.Dither.NONE)
    pal = q.getpalette()[:colors * 3]
    used = sorted(set(q.getdata()))
    remap = {c: i for i, c in enumerate(used)}
    hexes = ["#%02X%02X%02X" % tuple(pal[c * 3:c * 3 + 3]) for c in used]
    al = "0123456789ABCDEF"
    rows = ["".join(al[remap[q.getpixel((x, y))]] for x in range(tw)) for y in range(th)]
    return {"w": tw, "h": th, "pal": hexes, "rows": rows}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--only")
    a = ap.parse_args()
    out_p = ROOT / "model" / "flags.json"
    out = json.loads(out_p.read_text()) if out_p.exists() else {}
    for ab in (a.only.split(",") if a.only else STATES):
        img = src(ab)
        out[ab] = {"L": pixel_art(img, SIZES["L"], 12), "S": pixel_art(img, SIZES["S"], 8)}
        print(ab, img.size, out[ab]["L"]["w"], "x", out[ab]["L"]["h"])
    out_p.write_text(json.dumps(out, separators=(",", ":")))


if __name__ == "__main__":
    main()
