import json, time, urllib.parse, urllib.request
B = "http://localhost:80"
import os, sys
D = os.path.join(sys.argv[1] if len(sys.argv) > 1 else "../datasets/new", "floorplans") + "/"
def get(path):
    t = time.time()
    with urllib.request.urlopen(B + path, timeout=120) as r:
        return json.loads(r.read() or b"null"), time.time() - t
fp = json.load(open(D + "floorplans.json"))
def room(code, lv, name):
    return next(r["id"] for r in fp[code][lv].values() if r["name"] == name)

b, dt = get("/buildings"); print("buildings:", len(b), f"{dt:.2f}s")
for code in ("GHC", "ECG", "PTC", "SH", "GQ5"):
    fl, _ = get(f"/buildings/{code}/floors"); df, _ = get(f"/buildings/{code}/default-floor")
    print(f"  {code}: floors {fl} default {df}")
for fc in ("GHC-4", "CUC-1", "ROS1-1", "NR-1"):
    rooms, dt = get(f"/floors/{fc}/rooms"); pl, _ = get(f"/floors/{fc}/placement")
    print(f"  floor {fc}: {len(rooms)} rooms ({dt:.2f}s), placement angle {pl.get('angle') if isinstance(pl, dict) else pl}")
for q in ("GHC 4401", "McConomy", "Gates", "restroom", "Hamerschlag House", "Bakery Square"):
    res, dt = get("/search?" + urllib.parse.urlencode({"query": q, "n": 3}))
    top = [(x.get("title") or x.get("name") or x.get("fullNameWithSpace") or str(x)[:60]) for x in (res if isinstance(res, list) else res.get("results", res) if isinstance(res, dict) else [])][:3]
    print(f"  search {q!r}: {top} ({dt:.2f}s)")
tests = [("same floor", room("GHC", "4", "4401"), room("GHC", "4", "4215")),
         ("cross floor", room("WEH", "5", "5403"), room("WEH", "7", "7500")),
         ("building to building", room("GHC", "6", "6115"), room("CUC", "1", "141")),
         ("cross campus", room("HH", "1", "1107"), room("TEP", "2", "2612")),
         ("residence to academic", room("DON", "1", "107"), room("DH", "2", "2315")),
         ("new building (Scaife)", room("CUC", "1", "141"), next(r["id"] for r in fp["SH"]["1"].values() if r["name"])),
         ("building codes", "GHC", "MM"),
         ("coordinate to room", "40.4433,-79.9436", room("WEH", "5", "5403"))]
for label, s, e in tests:
    try:
        res, dt = get("/path?" + urllib.parse.urlencode({"start": s, "end": e}))
        summ = {k: (f"{v['path']['distance']:.0f} m", len(v["path"]["path"]), len(v["instructions"]), sorted({f"{n['floor']['buildingCode']}-{n['floor']['level']}" for n in v["path"]["path"]})) for k, v in res.items()}
        print(f"  route {label}: {summ} ({dt:.2f}s)")
    except Exception as ex:
        print(f"  route {label}: FAILED {ex}")
