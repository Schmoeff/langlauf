"""Liest jeden Morgen die Loipenberichte und schreibt data/status.json.

Quellen
- snow.myswitzerland.com (Schweiz Tourismus): offene/totale km und Schneehöhe
- Langlaufzentrum Gantrisch: eigene Tabelle (Adresse in LZG_URL, sobald bekannt)

Das Skript fragt vor jedem Abruf die robots.txt der Seite ab und lässt
Seiten aus, die das automatische Auslesen verbieten.
Nur Python-Standardbibliothek, keine Installation nötig.
"""
import html, json, re, sys, time, urllib.error, urllib.request, urllib.robotparser
from datetime import datetime, date, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent.parent
AREAS = json.loads((ROOT / "data/areas.json").read_text(encoding="utf-8"))
OUT = ROOT / "data/status.json"
DEBUG = ROOT / "data/debug"
UA = "Langlauf-Bern-Privatapp/1.0 (1x taeglich, private Nutzung; github.com/Schmoeff)"
MSW = "https://snow.myswitzerland.com/snow_reports/{}/"
LZG_URL = "https://biketom64.github.io/lzg-loipen-gpx/status.json"   # Daten der Tabelle auf lzg.ch
STALE_DAYS = 3        # ältere Meldungen gelten als "keine aktuelle Meldung"
TZ = ZoneInfo("Europe/Zurich")

_robots = {}
UA_TOKEN = "langlauf-bern-privatapp"

def parse_robots(body):
    """Gruppen aus robots.txt: {agent: [(allow, pfad), ...]}"""
    groups, agents, rules, last_was_agent = {}, [], [], False
    for raw in body.splitlines():
        line = raw.split("#", 1)[0].strip()
        if ":" not in line: continue
        k, v = [x.strip() for x in line.split(":", 1)]; k = k.lower()
        if k == "user-agent":
            if not last_was_agent and agents:
                for a in agents: groups.setdefault(a, []).extend(rules)
                agents, rules = [], []
            agents.append(v.lower()); last_was_agent = True
        elif k in ("allow", "disallow"):
            last_was_agent = False
            if v: rules.append((k == "allow", v))
    for a in agents: groups.setdefault(a, []).extend(rules)
    return groups

def rule_match(pattern, path):
    rx = "^" + re.escape(pattern).replace(r"\*", ".*")
    if rx.endswith(r"\$"): rx = rx[:-2] + "$"
    return re.match(rx, path) is not None

def robots_allows(groups, path):
    rules = next((r for a, r in groups.items() if a != "*" and a in UA_TOKEN), groups.get("*", []))
    best = None   # (länge, allow)
    for allow, pat in rules:
        if rule_match(pat, path):
            cand = (len(pat), allow)
            if best is None or cand[0] > best[0] or (cand[0] == best[0] and allow):
                best = cand
    return True if best is None else best[1]

def allowed(url):
    """robots.txt laden, protokollieren und nach Standard auswerten."""
    m = re.match(r"(https?://[^/]+)(/[^#]*)?", url); host, path = m[1], (m[2] or "/")
    if host not in _robots:
        groups, info = None, ""
        try:
            req = urllib.request.Request(host + "/robots.txt", headers={"User-Agent": UA})
            with urllib.request.urlopen(req, timeout=30) as r:
                body = r.read().decode("utf-8", "replace")
            info, groups = "HTTP 200\n" + body, parse_robots(body)
        except urllib.error.HTTPError as e:
            info = f"HTTP {e.code}"
            if 400 <= e.code < 500 and e.code not in (401, 403):   # keine robots.txt = erlaubt
                groups = {}
        except Exception as e:
            info = f"Fehler: {e}"
        DEBUG.mkdir(parents=True, exist_ok=True)
        (DEBUG / ("robots-" + re.sub(r"\W+", "_", host) + ".txt")).write_text(info[:5000], encoding="utf-8")
        print(f"  robots.txt {host}: {info.splitlines()[0] if info else '?'}")
        _robots[host] = groups
    g = _robots[host]
    return g is not None and robots_allows(g, path)

def get(url):
    if not allowed(url):
        raise PermissionError("robots.txt verbietet " + url)
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept-Language": "en"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return r.read().decode("utf-8", "replace")

def to_text(page):
    page = re.sub(r"(?is)<(script|style|noscript)[^>]*>.*?</\1>", " ", page)
    page = re.sub(r"(?s)<[^>]+>", " ", page)
    return re.sub(r"\s+", " ", html.unescape(page)).strip()

num = lambda s: float(s.replace(",", "."))
KM = r"(\d+(?:[.,]\d+)?)\s*/\s*(\d+(?:[.,]\d+)?)\s*km"

CAM_HOSTS = r"(roundshot|feratel|panomax|webcam|livecam|windy\.com/webcams|skiline|youtube\.com/live)"
def find_webcams(page, base):
    """Webcam-Links aus der Seite: zuerst externe Anbieter, dann der Webcam-Bereich von MySwitzerland."""
    from urllib.parse import urljoin
    ext, internal, imgs = [], [], []
    for attr, url in re.findall(r'\b(href|src|data-src)=["\']([^"\']+)["\']', page, re.I):
        u = html.unescape(urljoin(base, url))
        if not u.startswith("http") or not re.search(CAM_HOSTS, u, re.I): continue
        if re.search(r"\.(js|css)(\?|$)", u, re.I): continue
        if "myswitzerland.com" in u: (internal if attr.lower() == "href" else imgs).append(u)
        elif attr.lower() == "href": ext.append(u)
        else: imgs.append(u)
    out = []
    for u in ext + internal + imgs:
        if u not in out: out.append(u)
    return out[:3]

# Loipenzustand: Begriffe von MySwitzerland und vom Langlaufzentrum Gantrisch,
# übersetzt in eine gemeinsame Skala (höher = besser)
CONDS = r"(very good|good-fair|fair-good|good|fair|poor|closed|no info|end of season|on request)"
ZUSTAND = {"very good": "sehr gut", "good": "gut", "good-fair": "gut bis mittel", "fair-good": "gut bis mittel",
           "fair": "mittel", "poor": "schlecht",
           "sehr gut": "sehr gut", "gut": "gut", "mittel": "mittel", "fahrbar": "fahrbar", "schlecht": "schlecht"}
RANG = {"sehr gut": 6, "gut": 5, "gut bis mittel": 4, "mittel": 3, "fahrbar": 2, "schlecht": 1}

def best_zustand(words):
    """Bester bekannter Zustand aus einer Liste von Begriffen, sonst None."""
    z = [ZUSTAND[w] for w in words if w in ZUSTAND]
    return max(z, key=RANG.get) if z else None

def parse_msw(t):
    d = {}
    m = re.search(r"Cross-country classic\s*" + KM, t, re.I)
    if m: d["open_cl"], d["total_cl"] = num(m[1]), num(m[2])
    m = re.search(r"Cross-country\W*skating\s*" + KM, t, re.I)
    if m: d["open_sk"], d["total_sk"] = num(m[1]), num(m[2])
    m = re.search(r"Cross-country classic\s*" + KM + r"\s*Conditions\s+" + CONDS, t, re.I)
    if m: d["cond"] = d["cond_cl"] = m[3].lower()
    m = re.search(r"Cross-country\W*skating\s*" + KM + r"\s*Conditions\s+" + CONDS, t, re.I)
    if m: d["cond_sk"] = m[3].lower()
    m = re.search(r"Depth of snow in resort at (\d+) met(?:re|er)s?\s*(\d+)\s*cm", t, re.I)
    if m: d["snow_low_alt"], d["snow_low"] = int(m[1]), int(m[2])
    m = re.search(r"Depth of snow on upper runs at (\d+) met(?:re|er)s?\s*(\d+)\s*cm", t, re.I)
    if m: d["snow_top_alt"], d["snow_top"] = int(m[1]), int(m[2])
    m = re.search(r"Last snowfall in resort\s*(\d\d\.\d\d\.\d{4})", t, re.I)
    if m: d["last_snowfall"] = m[1]
    m = re.search(r"Last update:?\s*(\d\d\.\d\d\.\d{4})(?:,\s*(\d\d:\d\d))?", t, re.I)
    if m: d["report_date"], d["report_time"] = m[1], m[2]
    m = re.search(r"Season start:?\s*(\d\d\.\d\d\.\d{4})", t, re.I)
    if m: d["season_start"] = m[1]
    if re.search(r"does not provide current data", t, re.I): d["no_data"] = True
    m = re.search(r"(?:night|illuminated)[^.]{0,60}?(\d+(?:[.,]\d+)?)\s*/\s*(\d+(?:[.,]\d+)?)\s*km", t, re.I)
    if m: d["night_km"] = num(m[2])
    return d

CLOSED = {"geschlossen", "", "-", "zu"}
def parse_lzg_json(j):
    secs, oc, osk, tot = [], 0.0, 0.0, 0.0
    for x in j.get("sectors", []):
        km = num(str(x.get("km") or "0")); tot += km
        kl, sk = (x.get("klassisch") or "").strip().lower(), (x.get("skating") or "").strip().lower()
        if kl not in CLOSED: oc += km
        if sk not in CLOSED: osk += km
        secs.append({"name": x.get("name", ""), "klassisch": kl, "skating": sk, "km": km,
                     "bemerkung": (x.get("bemerkung") or "").strip(" -")})
    upd = j.get("updatedAt")
    d = {"source": "Langlaufzentrum Gantrisch", "urls": ["https://www.lzg.ch/"], "sectors": secs,
         "open_cl": oc, "total_cl": tot, "open_sk": osk, "total_sk": tot,
         "open_km": max(oc, osk), "total_km": tot}
    d["status"] = "offen" if d["open_km"] > 0 else "geschlossen"
    z = best_zustand([x for sec in secs for x in (sec["klassisch"], sec["skating"])])
    if z and d["status"] == "offen": d["zustand"] = z
    if upd:
        t = datetime.fromisoformat(upd.replace("Z", "+00:00")).astimezone(TZ)
        d["report_date"], d["report_time"] = t.strftime("%d.%m.%Y"), t.strftime("%H:%M")
    return d

def fresh(d):
    if not d.get("report_date"): return True  # kein Datum gefunden: nicht verwerfen
    rd = datetime.strptime(d["report_date"], "%d.%m.%Y").date()
    return (date.today() - rd) <= timedelta(days=STALE_DAYS)

def combine(area, reps):
    """Mehrere Stationen eines Gebiets zusammenzählen."""
    use = [r for r in reps if not r.get("no_data") and fresh(r) and ("open_cl" in r or "open_sk" in r)]
    res = {"source": "MySwitzerland", "urls": [MSW.format(s) for s in area["msw"]]}
    snow = [r for r in reps if fresh(r) and not r.get("no_data") and ("snow_low" in r or "snow_top" in r)]
    if snow:
        r = snow[0]
        res.update({k: r[k] for k in ("snow_low", "snow_low_alt", "snow_top", "snow_top_alt") if k in r})
    cams = [c for r in reps for c in r.get("webcams", [])]
    if cams: res["webcams"] = list(dict.fromkeys(cams))[:3]
    nk = [r["night_km"] for r in reps if r.get("night_km")]
    if nk: res["night_km"] = sum(nk)
    for k in ("last_snowfall", "report_date", "report_time", "season_start"):
        v = next((r[k] for r in reps if r.get(k)), None)
        if v: res[k] = v
    if use:
        oc = sum(r.get("open_cl", 0) for r in use); tc = sum(r.get("total_cl", 0) for r in use)
        os_ = sum(r.get("open_sk", 0) for r in use); ts = sum(r.get("total_sk", 0) for r in use)
        res.update(open_cl=round(oc, 1), total_cl=round(tc, 1), open_sk=round(os_, 1), total_sk=round(ts, 1))
        res["open_km"] = round(max(oc, os_), 1); res["total_km"] = round(max(tc, ts), 1)
        res["status"] = "offen" if res["open_km"] > 0 else "geschlossen"
        if res["status"] == "offen":   # Zustand nur aus aktuellen Meldungen offener Gebiete
            c = next((r["cond"] for r in use if r.get("cond")), None)
            if c: res["cond"] = c
            z = best_zustand([w for r in use for w in (r.get("cond_cl"), r.get("cond_sk"))])
            if z: res["zustand"] = z
    elif any(r.get("season_start") for r in reps):
        res["status"] = "saisonstart"
    else:
        res["status"] = "keine Meldung"
    return res



def main():
    import shutil
    shutil.rmtree(DEBUG / "probe", ignore_errors=True)   # Erkundungsdaten nicht mehr behalten
    (DEBUG / "beispiel-roh.html").unlink(missing_ok=True)
    DEBUG.mkdir(parents=True, exist_ok=True)
    status, errors = {}, []
    for a in AREAS:
        if a.get("lzg") and LZG_URL:
            try:
                status[a["id"]] = parse_lzg_json(json.loads(get(LZG_URL)))
                s_ = status[a["id"]]
                print(f"{a['name']}: {s_['open_km']}/{s_['total_km']} km offen, {s_.get('zustand','–')} (LZG)"); continue
            except Exception as e:
                errors.append(f"{a['name']}: LZG {e}")
        if not a["msw"]:
            continue
        reps = []
        for s in a["msw"]:
            try:
                url = MSW.format(s); page = get(url); t = to_text(page)
                (DEBUG / f"{s}.txt").write_text(t[:20000], encoding="utf-8")
                if not (DEBUG / "beispiel-roh.html").exists():
                    (DEBUG / "beispiel-roh.html").write_text(page[:400000], encoding="utf-8")
                r = parse_msw(t); r["webcams"] = find_webcams(page, url)
                reps.append(r)
            except Exception as e:
                errors.append(f"{a['name']} ({s}): {e}")
            time.sleep(2)  # schonend abrufen
        if reps:
            status[a["id"]] = combine(a, reps)
            s = status[a["id"]]
            print(f"{a['name']}: {s['status']} {s.get('open_km','')}/{s.get('total_km','')} km, {s.get('zustand','–')}, "
                  f"Schnee {s.get('snow_low','–')}/{s.get('snow_top','–')} cm")
    OUT.write_text(json.dumps({"updated": datetime.now(TZ).isoformat(timespec="minutes"),
                               "areas": status, "errors": errors}, ensure_ascii=False, indent=1), encoding="utf-8")
    for e in errors: print("FEHLER:", e)
    print(f"{len(status)} Gebiete gespeichert, {len(errors)} Fehler")
    if not status: sys.exit(1)

if __name__ == "__main__":
    main()
