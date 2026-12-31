"""Derive offshore-wind export-cable spine links (landfall -> offshore wind site).

Inputs (downloaded into Raw Data on first run, then cached):
  - The Crown Estate offshore wind cable agreement corridors, served as a
    public ArcGIS Feature Service layer: "Offshore wind cable agreements"
    inside UK_Offshore_Renewables_and_Aggregates_(view_layer).
    Crown Estate open data licence. Note: covers England/Wales/NI waters;
    Crown Estate Scotland corridors are not in this layer.
  - Natural Earth 50m admin-0 countries, used as the GB landmass for coast
    detection.
  - The cleaned REPD CSV, used to snap offshore spine ends to real wind-farm
    project markers.

Output (Raw Data):
  - cable_links.json  per corridor: landfall point, offshore end, and the
    nearest REPD offshore-wind project (within 40 km) when one exists.
"""
import csv
import json
import math
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent          # Renewable Energy Sites
RAW = ROOT / "Raw Data"

SERVICE = (
    "https://services3.arcgis.com/lOZLmThKA4YyIkuP/arcgis/rest/services/"
    "UK_Offshore_Renewables_and_Aggregates_(view_layer)/FeatureServer/5/query"
)
NE_URL = (
    "https://raw.githubusercontent.com/martynafford/natural-earth-geojson/master"
    "/50m/cultural/ne_50m_admin_0_countries.json"
)
REPD_PATH = ROOT / "Cleaned Data" / "Renewable Project Data Cleaned.csv"

MATCH_RADIUS_M = 40_000


def fetch(url: str, dest: Path) -> Path:
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.exists() and dest.stat().st_size > 0:
        print(f"cached → {dest.name}")
        return dest
    req = urllib.request.Request(url, headers={"User-Agent": "enviro-data/1.0"})
    with urllib.request.urlopen(req, timeout=180) as r, open(dest, "wb") as f:
        f.write(r.read())
    print(f"downloaded → {dest.name} ({dest.stat().st_size} bytes)")
    return dest


def fetch_cables(dest: Path) -> None:
    if dest.exists() and dest.stat().st_size > 0:
        print("cached → cable agreements")
        return
    params = {
        "where": "1=1",
        "outFields": "*",
        "returnGeometry": "true",
        "outSR": "4326",
        "resultRecordCount": "1000",
        "f": "json",
    }
    fetch(SERVICE + "?" + urllib.parse.urlencode(params), dest)


def esri_features_to_geojson(raw: dict) -> list[dict]:
    feats = []
    for f in raw.get("features", []):
        attrs = f.get("attributes") or f.get("properties") or {}
        geom = f.get("geometry")
        if geom is None:
            continue
        if "rings" in geom:
            geometry = {"type": "Polygon", "rings": geom["rings"]}
        elif "paths" in geom:
            geometry = {"type": "LineString", "paths": geom["paths"]}
        else:
            geometry = geom
        feats.append({"properties": attrs, "geometry": geometry})
    return feats


def geom_rings(geometry: dict) -> list[list[list[float]]]:
    gtype = geometry.get("type")
    if "rings" in geometry:
        return [r for r in geometry["rings"] if len(r) >= 2]
    if "paths" in geometry:
        return [p for p in geometry["paths"] if len(p) >= 2]
    if gtype == "Polygon":
        return [geometry["coordinates"][0]] if geometry.get("coordinates") else []
    if gtype == "MultiPolygon":
        out = []
        for poly in geometry.get("coordinates", []):
            out.extend(ring for ring in poly if len(ring) >= 2)
        return out
    if gtype in ("LineString", "MultiLineString"):
        coords = geometry.get("coordinates", [])
        if gtype == "LineString":
            return [coords] if len(coords) >= 2 else []
        return [c for c in coords if len(c) >= 2]
    return []


def load_offshore_wind_projects() -> list[dict]:
    from pyproj import Transformer

    fwd = Transformer.from_crs("EPSG:27700", "EPSG:4326", always_xy=True)
    projects = []
    with open(REPD_PATH, encoding="utf-8") as f:
        for row in csv.DictReader(f):
            if row.get("Technology Type", "").strip() != "Wind Offshore":
                continue
            try:
                e = float(row["X-coordinate"])
                n = float(row["Y-coordinate"])
            except (ValueError, KeyError):
                continue
            lon, lat = fwd.transform(e, n)
            projects.append({
                "site": row.get("Site Name", "").strip(),
                "e": e, "n": n, "lat": lat, "lon": lon,
            })
    print(f"REPD offshore wind projects loaded: {len(projects)}")
    return projects


def main() -> None:
    cables_path = RAW / "cable_agreements.json"
    land_path = RAW / "ne_50m_admin_0_countries.json"

    fetch_cables(cables_path)
    fetch(NE_URL, land_path)

    from pyproj import Transformer
    from shapely.geometry import Point, shape
    from shapely.ops import unary_union

    inv = Transformer.from_crs("EPSG:4326", "EPSG:27700", always_xy=True)
    projects = load_offshore_wind_projects()

    raw = json.loads(cables_path.read_text(encoding="utf-8"))
    feats = esri_features_to_geojson(raw)
    print(f"cable features loaded: {len(feats)}")

    world = json.loads(land_path.read_text(encoding="utf-8"))
    uk_polys = []
    for feat in world.get("features", []):
        props = feat.get("properties", {})
        if (props.get("ADMIN") or props.get("NAME")) == "United Kingdom" or \
           props.get("ADM0_A3") == "GBR":
            try:
                geom = shape(feat["geometry"])
            except Exception:
                continue
            if geom.geom_type in ("Polygon", "MultiPolygon"):
                uk_polys.append(geom)
    if not uk_polys:
        raise SystemExit("No UK polygon found in Natural Earth file")
    land = unary_union(uk_polys)

    links = []
    for feat in feats:
        props = feat["properties"] or {}
        rings = geom_rings(feat["geometry"])
        if not rings:
            continue

        pts: list[tuple[float, float]] = []
        for ring in rings:
            pts.extend((p[0], p[1]) for p in ring)

        coast_pt, coast_d = None, math.inf
        sea_pt, sea_d = None, -1.0
        for lon, lat in pts:
            d = Point(lon, lat).distance(land)
            if d < coast_d:
                coast_pt, coast_d = (lon, lat), d
            if d > sea_d:
                sea_pt, sea_d = (lon, lat), d
        if coast_pt is None or coast_d > 2500 or sea_pt is None:
            continue

        label = (
            props.get("Name_Prop") or props.get("name") or props.get("site_name")
            or props.get("project") or props.get("lease")
            or "unnamed cable corridor"
        )

        sea_e, sea_n = inv.transform(sea_pt[0], sea_pt[1])
        match, match_dist = None, None
        best = MATCH_RADIUS_M
        for p in projects:
            d = math.hypot(p["e"] - sea_e, p["n"] - sea_n)
            if d < best:
                best = d
                match, match_dist = p, d

        links.append({
            "label": label,
            "landfall": {"lat": round(coast_pt[1], 5), "lon": round(coast_pt[0], 5)},
            "offshore": {"lat": round(sea_pt[1], 5), "lon": round(sea_pt[0], 5)},
            "match": (
                {"site": match["site"],
                 "lat": round(match["lat"], 5),
                 "lon": round(match["lon"], 5),
                 "dist_m": round(match_dist)}
                if match else None
            ),
        })

    out = RAW / "cable_links.json"
    out.write_text(json.dumps(links, indent=1), encoding="utf-8")
    matched = sum(1 for l in links if l["match"])
    print(f"cable spines derived: {len(links)} → {out.name}")
    print(f"spines snapped to a REPD offshore wind project: {matched}")
    if links:
        s = links[0]
        print("sample:", s["label"], s["landfall"], s["match"] and s["match"]["site"])


if __name__ == "__main__":
    main()
