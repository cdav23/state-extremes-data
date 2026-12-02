"""Pixel maps of each state: projection, inside-the-state mask, and the
inverse-distance grids the app colors in."""
import math

AL = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz"


def polys(states_geojson, name, abbr):
    f = next(f for f in states_geojson["features"] if f["properties"]["name"] == name)
    g = f["geometry"]
    out = [p[0] for p in (g["coordinates"] if g["type"] == "MultiPolygon" else [g["coordinates"]])]
    if abbr == "AK":
        # mainland, the panhandle and Kodiak; the far Aleutians (and the
        # date-line crossing) would shrink everything else
        out = [p for p in out if all(-169 < x < 0 for x, _ in p)]
    return out


class Map:
    def __init__(self, P=None, maxw=0, h=0, saved=None):
        if saved:
            self.lon0, self.lat1, self.k, self.sc, self.w, self.h = (saved[k] for k in ("lon0", "lat1", "k", "sc", "w", "h"))
            self.mask = [[c == "#" for c in row] for row in saved["mask"]]
            return
        lons = [x for p in P for x, _ in p]
        lats = [y for p in P for _, y in p]
        self.lon0, lon1, lat0, self.lat1 = min(lons), max(lons), min(lats), max(lats)
        self.k = math.cos(math.radians((lat0 + self.lat1) / 2))
        self.sc = min((maxw - 1) / ((lon1 - self.lon0) * self.k), (h - 1) / (self.lat1 - lat0))
        self.w = int(math.ceil((lon1 - self.lon0) * self.k * self.sc - 1e-6)) + 1
        self.h = int(math.ceil((self.lat1 - lat0) * self.sc - 1e-6)) + 1
        self.mask = [[self._inside(P, *self.ll(x + 0.5, y + 0.5)) for x in range(self.w)] for y in range(self.h)]
        # a sliver of a state can fall between pixel centres: keep at least
        # one pixel per polygon so small islands still show
        for p in P:
            cx = sum(x for x, _ in p) / len(p)
            cy = sum(y for _, y in p) / len(p)
            x, y = self.xy(cy, cx)
            self.mask[y][x] = True

    def save(self):
        return {"lon0": self.lon0, "lat1": self.lat1, "k": self.k, "sc": self.sc, "w": self.w, "h": self.h,
                "mask": ["".join("#" if c else "." for c in row) for row in self.mask]}

    def px(self, lat, lon):
        return (lon - self.lon0) * self.k * self.sc, (self.lat1 - lat) * self.sc

    def ll(self, x, y):
        return self.lat1 - y / self.sc, self.lon0 + x / (self.k * self.sc)

    @staticmethod
    def _inside(P, lat, lon):
        n = 0
        for p in P:
            j, c = len(p) - 1, False
            for i in range(len(p)):
                xi, yi = p[i]
                xj, yj = p[j]
                if (yi > lat) != (yj > lat) and lon < (xj - xi) * (lat - yi) / (yj - yi) + xi:
                    c = not c
                j = i
            n += c
        return n % 2 == 1

    def xy(self, lat, lon):
        x, y = self.px(lat, lon)
        return [min(self.w - 1, max(0, round(x - 0.5))), min(self.h - 1, max(0, round(y - 0.5)))]

    def grid(self, pts, lo, hi):
        """pts [(lat, lon, value)] -> rows of level characters ('.' = outside)."""
        import numpy as np
        if not pts:
            return ["".join("." if not c else "0" for c in row) for row in self.mask]
        P = np.array([self.px(la, lo_) for la, lo_, _ in pts])
        V = np.array([v for _, _, v in pts], dtype=float)
        ys, xs = np.nonzero(np.array(self.mask))
        C = np.stack([xs + 0.5, ys + 0.5], axis=1)
        D = ((C[:, None, :] - P[None, :, :]) ** 2).sum(axis=2)
        k = min(6, len(pts))
        idx = np.argpartition(D, k - 1, axis=1)[:, :k]
        d = np.take_along_axis(D, idx, axis=1)
        v = V[idx]
        w = 1.0 / np.maximum(d, 1e-6)
        val = (w * v).sum(axis=1) / w.sum(axis=1)
        near = d.min(axis=1) < 0.3
        val[near] = v[np.arange(len(v)), d.argmin(axis=1)][near]
        lev = np.clip(np.round((val - lo) / (hi - lo) * 61), 0, 61).astype(int)
        rows = [["."] * self.w for _ in range(self.h)]
        for x, y, l in zip(xs, ys, lev):
            rows[y][x] = AL[l]
        return ["".join(r) for r in rows]
