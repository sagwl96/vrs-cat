"""Rebuild assets/stops.tsv (id<TAB>name, biggest stops first) from the VRS open data GTFS zip.

Get https://download.vrs.de/gtfs/google_transit_goR.zip, then: python3 tools/build_stops.py google_transit_goR.zip
"""
import collections, csv, io, os, sys, zipfile

with zipfile.ZipFile(sys.argv[1]) as z, z.open("stops.txt") as f:
    rows = list(csv.DictReader(io.TextIOWrapper(f, "utf-8-sig")))
size = collections.Counter(r["parent_station"] for r in rows)  # platforms per stop: a good "how important" hint
stops = {}
for r in sorted((r for r in rows if r["location_type"] == "1"), key=lambda r: (-size[r["stop_id"]], r["stop_name"], r["stop_id"])):
    stops.setdefault(" ".join(r["stop_name"].split()), r["stop_id"])  # same name twice: keep the bigger stop
out = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "assets", "stops.tsv")
with open(out, "w", encoding="utf-8", newline="\n") as f:
    f.writelines(f"{sid}\t{name}\n" for name, sid in stops.items())
print(len(stops), "stops")
