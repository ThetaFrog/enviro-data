"""Derive offshore-wind export-cable landfall points and simplified corridor outlines.

Input (downloaded into Raw Data on first run, then cached):
  - The Crown Estate offshore wind cable agreement corridors, served as a
    public ArcGIS Feature Service layer: "Offshore wind cable agreements
    (England)" inside UK_Offshore_Renewables_and_Aggregates_(view_layer).
    Crown Estate open data licence.
  - Natural Earth 50m admin-0 countries, used as the GB landmass for coast
    detection.

Outputs (Raw Data):
  - cable_landfalls.json   one landfall point per cable corridor
  - cable_corridors.json   simplified corridor outlines for map drawing
"""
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
    url = SERVICE + "?" + urllib.parse.urlencode(params)
    fetch(url, dest)


def esri_features_to_geojson(raw: dict) -> list[dict]:
    """Convert ArcGIS REST JSON features into simple {properties, geometry} dicts.

    Geometry becomes {"rings": [...]} for polygons (esri) or passes through
    GeoJSON-style geometry when the service answers f=geojson.
    """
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
    """Return every coordinate ring/path in the geometry as lists of [lon, lat]."""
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


def main() -> None:
    cables_path = RAW / "cable_agreements.json"
    land_path = RAW / "ne_50m_admin_0_countries.json"

    fetch_cables(cables_path)
    fetch(NE_URL, land_path)

    from shapely.geometry import Point, shape
    from shapely.ops import unary_union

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

    landfalls, corridors = [], []

    for feat in feats:
        props = feat["properties"] or {}
        rings = geom_rings(feat["geometry"])
        if not rings:
            continue

        pts = []
        for ring in rings:
            pts.extend((lon, lat) for lon, lat in [(p[0], p[1]) for p in ring])

        label = (
            props.get("Name_Prop") or props.get("name") or props.get("site_name")
            or props.get("project") or props.get("lease")
            or "unnamed cable corridor"
        )

        best_pt, best_d = None, math.inf
        for lon, lat in pts:
            d = Point(lon, lat).distance(land)
            if d < best_d:
                best_pt, best_d = (lon, lat), d
        if best_pt is None or best_d > 2500:
            continue

        keep = {
            k: v for k, v in props.items()
            if isinstance(v, str) and v and len(v) < 80
        }
        landfalls.append({
            "label": label,
            "lat": round(best_pt[1], 5),
            "lon": round(best_pt[0], 5),
            "properties": keep,
        })

        # one merged, simplified outline across all rings for map drawing
        merged: list[list[float]] = []
        for ring in rings:
            step = max(1, len(ring) // 40)
            merged.extend(
                [[round(p[0], 4), round(p[1], 4)] for p in ring[::step]]
            )
        corridors.append({"label": label, "points": merged})

    (RAW / "cable_landfalls.json").write_text(
        json.dumps(landfalls, indent=1), encoding="utf-8")
    (RAW / "cable_corridors.json").write_text(
        json.dumps(corridors, indent=1), encoding="utf-8")
    print(f"landfalls derived: {len(landfalls)} → cable_landfalls.json")
    print(f"corridors kept:    {len(corridors)} → cable_corridors.json")
    if landfalls:
        s = landfalls[0]
        print("sample landfall:", s["label"], s["lat"], s["lon"])
        print("sample prop keys:", sorted(s["properties"].keys()))


if __name__ == "__main__":
    main()
