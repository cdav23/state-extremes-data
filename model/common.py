"""Shared bits: the 50 states, distances, short names."""
import math, re

UA = {"User-Agent": "state-extremes-feed (github.com/cdav23/state-extremes-data)"}

# abbr: (name, time zone the state's "today" runs on)
STATES = {
    "AL": ("Alabama", "America/Chicago"), "AK": ("Alaska", "America/Anchorage"),
    "AZ": ("Arizona", "America/Phoenix"), "AR": ("Arkansas", "America/Chicago"),
    "CA": ("California", "America/Los_Angeles"), "CO": ("Colorado", "America/Denver"),
    "CT": ("Connecticut", "America/New_York"), "DE": ("Delaware", "America/New_York"),
    "FL": ("Florida", "America/New_York"), "GA": ("Georgia", "America/New_York"),
    "HI": ("Hawaii", "Pacific/Honolulu"), "ID": ("Idaho", "America/Boise"),
    "IL": ("Illinois", "America/Chicago"), "IN": ("Indiana", "America/Indiana/Indianapolis"),
    "IA": ("Iowa", "America/Chicago"), "KS": ("Kansas", "America/Chicago"),
    "KY": ("Kentucky", "America/New_York"), "LA": ("Louisiana", "America/Chicago"),
    "ME": ("Maine", "America/New_York"), "MD": ("Maryland", "America/New_York"),
    "MA": ("Massachusetts", "America/New_York"), "MI": ("Michigan", "America/Detroit"),
    "MN": ("Minnesota", "America/Chicago"), "MS": ("Mississippi", "America/Chicago"),
    "MO": ("Missouri", "America/Chicago"), "MT": ("Montana", "America/Denver"),
    "NE": ("Nebraska", "America/Chicago"), "NV": ("Nevada", "America/Los_Angeles"),
    "NH": ("New Hampshire", "America/New_York"), "NJ": ("New Jersey", "America/New_York"),
    "NM": ("New Mexico", "America/Denver"), "NY": ("New York", "America/New_York"),
    "NC": ("North Carolina", "America/New_York"), "ND": ("North Dakota", "America/Chicago"),
    "OH": ("Ohio", "America/New_York"), "OK": ("Oklahoma", "America/Chicago"),
    "OR": ("Oregon", "America/Los_Angeles"), "PA": ("Pennsylvania", "America/New_York"),
    "RI": ("Rhode Island", "America/New_York"), "SC": ("South Carolina", "America/New_York"),
    "SD": ("South Dakota", "America/Chicago"), "TN": ("Tennessee", "America/Chicago"),
    "TX": ("Texas", "America/Chicago"), "UT": ("Utah", "America/Denver"),
    "VT": ("Vermont", "America/New_York"), "VA": ("Virginia", "America/New_York"),
    "WA": ("Washington", "America/Los_Angeles"), "WV": ("West Virginia", "America/New_York"),
    "WI": ("Wisconsin", "America/Chicago"), "WY": ("Wyoming", "America/Denver"),
}


def miles(a, b):
    p1, p2 = math.radians(a[0]), math.radians(b[0])
    d = math.sin((p2 - p1) / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(math.radians(b[1] - a[1]) / 2) ** 2
    return 3958.8 * 2 * math.asin(math.sqrt(min(1.0, d)))


ABBR = [(r"\bMOUNT\b", "MT"), (r"\bFORT\b", "FT"), (r"\bSAINT\b", "ST"), (r"\bSAINTE\b", "STE"),
        (r"\bPOINT\b", "PT"), (r"\bPORT\b", "PT"), (r"\bBEACH\b", "BCH"), (r"\bSPRINGS\b", "SPGS"),
        (r"\bSPRING\b", "SPG"), (r"\bHEIGHTS\b", "HTS"), (r"\bCENTER\b", "CTR"), (r"\bJUNCTION\b", "JCT"),
        (r"\bLAKE\b", "LK"), (r"\bMOUNTAINS?\b", "MTN"), (r"\bNORTH\b", "N"), (r"\bSOUTH\b", "S"), (r"\bEAST\b", "E"), (r"\bWEST\b", "W"),
        (r"\bISLAND\b", "IS"), (r"\bVILLAGE\b", "VLG"), (r"\bCREEK\b", "CRK"), (r"\bRIVER\b", "RIV"),
        (r"\bGLACIER\b", "GLCR"), (r"\bHARBOR\b", "HBR"), (r"\bVALLEY\b", "VLY")]


def short_name(nm, n=12):
    """A name for the 64-wide pages: 12 characters at most, cut at a word."""
    s = re.sub(r"\s+", " ", nm.upper()).strip()
    if len(s) <= n:
        return s
    s = re.sub(r"\b(ESTATES|SEAPLANE BASE|SPB|AIRSTRIP|INTERCONTINENTAL|COMMUNITY|SETTLEMENT)\b", "", s).strip()
    s = re.sub(r"\s+", " ", s)
    for pat, rep in ABBR:
        if len(s) <= n:
            break
        s = re.sub(pat, rep, s)
    if len(s) > n and s.startswith("NR "):
        s = s[3:]
    if len(s) > n:
        cut = ""
        for w in re.split(r"(?<=[ \-])", s):
            if len((cut + w).rstrip(" -")) > n:
                break
            cut += w
        cut = cut.strip(" -")
        if len(cut) <= 3:
            # the cut left only a stub like "LK" or "FT": keep the name's longest word instead
            word = max(re.split(r"[ \-]+", s), key=len).strip(".")
            cut = word[:n] if len(word) > len(cut) else cut
        s = cut or s[:n]
    return s
