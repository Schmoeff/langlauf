"""Berechnet die Autofahrt ab der Heimadresse zu jeder Loipe -> data/routes.json

- Die Adresse kommt aus dem GitHub-Geheimnis HOME_ADDRESS und wird nirgends gespeichert
  oder ausgegeben. In routes.json stehen nur Minuten und Kilometer.
- Adresse -> Koordinaten: Suchdienst von swisstopo (api3.geo.admin.ch)
- Fahrzeiten: OSRM (router.project-osrm.org), eine einzige Abfrage für alle Loipen,
  Fahrzeit ohne Verkehr.
- Neu berechnet wird nur, wenn sich die Gebietsliste geändert hat.
"""
import hashlib, json, os, sys, urllib.parse, urllib.request
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
AREAS = json.loads((ROOT / "data/areas.json").read_text(encoding="utf-8"))
OUT = ROOT / "data/routes.json"
UA = "Langlauf-Bern-Privatapp/1.0 (private Nutzung; github.com/Schmoeff)"

def get_json(url):
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.loads(r.read().decode("utf-8"))

def main():
    addr = os.environ.get("HOME_ADDRESS", "").strip()
    if not addr:
        print("Kein Geheimnis HOME_ADDRESS hinterlegt – Fahrzeiten werden übersprungen.")
        return
    # Fingerabdruck aus Adresse + Gebieten (Adresse nur gehasht, nicht lesbar)
    key = hashlib.sha256((addr + json.dumps([(a["id"], a["lat"], a["lon"]) for a in AREAS])).encode()).hexdigest()[:16]
    if OUT.exists():
        old = json.loads(OUT.read_text(encoding="utf-8"))
        if old.get("key") == key and len(old.get("areas", {})) >= len(AREAS) * 0.8:
            print("Fahrzeiten unverändert – nichts zu tun.")
            return

    q = urllib.parse.urlencode({"searchText": addr, "type": "locations", "sr": "4326", "limit": "1"})
    res = get_json("https://api3.geo.admin.ch/rest/services/api/SearchServer?" + q).get("results", [])
    if not res:
        sys.exit("Adresse nicht gefunden – bitte HOME_ADDRESS prüfen (z. B. 'Musterstrasse 1, 3123 Belp').")
    lat, lon = res[0]["attrs"]["lat"], res[0]["attrs"]["lon"]
    print("Adresse gefunden.")  # Koordinaten bewusst nicht ausgeben (Protokoll ist öffentlich)

    coords = [f"{lon:.5f},{lat:.5f}"] + [f"{a['lon']},{a['lat']}" for a in AREAS]
    url = ("https://router.project-osrm.org/table/v1/driving/" + ";".join(coords)
           + "?sources=0&annotations=duration,distance")
    t = get_json(url)
    if t.get("code") != "Ok":
        sys.exit("Routendienst meldet: " + str(t.get("code")))
    dur, dist = t["durations"][0][1:], t["distances"][0][1:]
    out = {}
    for a, d, k in zip(AREAS, dur, dist):
        if d is None or k is None: continue
        out[a["id"]] = {"min": round(d / 60), "km": round(k / 1000)}
    OUT.write_text(json.dumps({"key": key, "updated": datetime.now().strftime("%Y-%m-%d"),
                               "source": "OSRM / OpenStreetMap, Fahrzeit ohne Verkehr",
                               "areas": out}, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"Fahrzeiten für {len(out)} Gebiete gespeichert.")

if __name__ == "__main__":
    main()
