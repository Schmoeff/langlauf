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
LZG_URL = ""          # Adresse der LZG-Loipentabelle, sobald bekannt
STALE_DAYS = 3        # ältere Meldungen gelten als "keine aktuelle Meldung"
TZ = ZoneInfo("Europe/Zurich")

_robots = {}
def allowed(url):
    """robots.txt selbst laden, Ergebnis protokollieren und auswerten."""
    host = re.match(r"https?://[^/]+", url).group(0)
    if host not in _robots:
        rp, info = None, ""
        try:
            req = urllib.request.Request(host + "/robots.txt", headers={"User-Agent": UA})
            with urllib.request.urlopen(req, timeout=30) as r:
                body = r.read().decode("utf-8", "replace")
            info = f"HTTP 200\n{body}"
            rp = urllib.robotparser.RobotFileParser(); rp.parse(body.splitlines())
        except urllib.error.HTTPError as e:
            info = f"HTTP {e.code}"
            if 400 <= e.code < 500 and e.code not in (401, 403):   # keine robots.txt = alles erlaubt
                rp = urllib.robotparser.RobotFileParser(); rp.parse([])
        except Exception as e:
            info = f"Fehler: {e}"
        DEBUG.mkdir(parents=True, exist_ok=True)
        (DEBUG / ("robots-" + re.sub(r"\W+", "_", host) + ".txt")).write_text(info[:5000], encoding="utf-8")
        print(f"  robots.txt {host}: {info.splitlines()[0] if info else '?'}")
        _robots[host] = rp
    rp = _robots[host]
    return bool(rp) and rp.can_fetch(UA, url)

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

def parse_msw(t):
    d = {}
    m = re.search(r"Cross-country classic\s*" + KM, t, re.I)
    if m: d["open_cl"], d["total_cl"] = num(m[1]), num(m[2])
    m = re.search(r"Cross-country\W*skating\s*" + KM, t, re.I)
    if m: d["open_sk"], d["total_sk"] = num(m[1]), num(m[2])
    m = re.search(r"Cross-country classic\s*" + KM + r"\s*Conditions\s+([a-z\- ]+?)\s+Cross", t, re.I)
    if m: d["cond"] = m[3].strip()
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
    return d

def parse_lzg(t):
    d = {}
    m = re.search(r"Offenes Loipennetz Total\W*(?:-\s*)*(\d+(?:[.,]\d+)?)\s*km", t, re.I)
    if m: d["open_km"] = num(m[1])
    rows = re.findall(r"Sektor [^:]+:", t)
    d["sectors"] = len(rows)
    d["sectors_open"] = len(re.findall(r"\b(FAHRBAR|GUT|SEHR GUT|MITTEL)\b", t))  # grob, nur Info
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
    for k in ("last_snowfall", "report_date", "report_time", "season_start", "cond"):
        v = next((r[k] for r in reps if r.get(k)), None)
        if v: res[k] = v
    if use:
        oc = sum(r.get("open_cl", 0) for r in use); tc = sum(r.get("total_cl", 0) for r in use)
        os_ = sum(r.get("open_sk", 0) for r in use); ts = sum(r.get("total_sk", 0) for r in use)
        res.update(open_cl=round(oc, 1), total_cl=round(tc, 1), open_sk=round(os_, 1), total_sk=round(ts, 1))
        res["open_km"] = round(max(oc, os_), 1); res["total_km"] = round(max(tc, ts), 1)
        res["status"] = "offen" if res["open_km"] > 0 else "geschlossen"
    elif any(r.get("season_start") for r in reps):
        res["status"] = "saisonstart"
    else:
        res["status"] = "keine Meldung"
    return res


PROBE_URLS = ["https://www.lzg.ch/", "https://www.loipen.net/embed/gantrisch"]

def probe_gantrisch():
    """Erkundung: Woher lädt lzg.ch die Loipentabelle? Speichert Rohdaten nach data/debug/probe."""
    from urllib.parse import urljoin
    pdir = DEBUG / "probe"; pdir.mkdir(parents=True, exist_ok=True)
    found = []
    for i, url in enumerate(PROBE_URLS):
        try:
            page = get(url)
        except Exception as e:
            found.append(f"{url}: {e}"); continue
        (pdir / f"page{i}.html").write_text(page, encoding="utf-8")
        found.append(f"== {url} ({len(page)} Zeichen)")
        srcs = re.findall(r'<(?:script|iframe)[^>]+src=["\']([^"\']+)', page, re.I)
        found += ["  src: " + urljoin(url, x) for x in srcs]
        found += ["  url im Text: " + x for x in sorted(set(re.findall(r'https?://[^"\'\s<>()]+', page)))
                  if re.search(r"json|api|loip|sheet|csv|data|embed", x, re.I)]
        for j, src in enumerate(srcs):
            full = urljoin(url, src)
            if not re.search(r"lzg|loipen|gantrisch", full, re.I) and not src.startswith("/"):
                continue
            try:
                js = get(full)
            except Exception as e:
                found.append(f"  {full}: {e}"); continue
            (pdir / f"page{i}-script{j}.txt").write_text(js[:300000], encoding="utf-8")
            found += ["    in Script: " + x for x in sorted(set(re.findall(r'https?://[^"\'\s<>()`]+', js)))
                      if re.search(r"json|api|loip|sheet|csv|data", x, re.I)][:40]
            time.sleep(1)
        time.sleep(2)
    (pdir / "fundstellen.txt").write_text("\n".join(found), encoding="utf-8")
    print("\n".join(found))

def main():
    DEBUG.mkdir(parents=True, exist_ok=True)
    status, errors = {}, []
    for a in AREAS:
        if a.get("lzg") and LZG_URL:
            try:
                t = to_text(get(LZG_URL)); (DEBUG / "lzg.txt").write_text(t[:20000], encoding="utf-8")
                d = parse_lzg(t)
                if "open_km" in d:
                    status[a["id"]] = {"source": "Langlaufzentrum Gantrisch", "urls": [LZG_URL],
                                       "open_km": d["open_km"], "total_km": a["cl"],
                                       "status": "offen" if d["open_km"] > 0 else "geschlossen"}
                    print(f"{a['name']}: {d['open_km']} km offen (LZG)"); continue
                errors.append(f"{a['name']}: LZG-Tabelle ohne 'Offenes Loipennetz Total'")
            except Exception as e:
                errors.append(f"{a['name']}: LZG {e}")
        if not a["msw"]:
            continue
        reps = []
        for s in a["msw"]:
            try:
                t = to_text(get(MSW.format(s)))
                (DEBUG / f"{s}.txt").write_text(t[:20000], encoding="utf-8")
                reps.append(parse_msw(t))
            except Exception as e:
                errors.append(f"{a['name']} ({s}): {e}")
            time.sleep(2)  # schonend abrufen
        if reps:
            status[a["id"]] = combine(a, reps)
            s = status[a["id"]]
            print(f"{a['name']}: {s['status']} {s.get('open_km','')}/{s.get('total_km','')} km, "
                  f"Schnee {s.get('snow_low','–')}/{s.get('snow_top','–')} cm")
    try:
        probe_gantrisch()
    except Exception as e:
        print("Erkundung Gantrisch fehlgeschlagen:", e)
    OUT.write_text(json.dumps({"updated": datetime.now(TZ).isoformat(timespec="minutes"),
                               "areas": status, "errors": errors}, ensure_ascii=False, indent=1), encoding="utf-8")
    for e in errors: print("FEHLER:", e)
    print(f"{len(status)} Gebiete gespeichert, {len(errors)} Fehler")
    if not status: sys.exit(1)

if __name__ == "__main__":
    main()
