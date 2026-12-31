"""Fetch NESO's ETYS GB transmission boundary shapefile and convert it to
the grid_boundaries.json consumed by the map scripts.

Source: NESO data portal dataset "ETYS GB Transmission System Boundaries"
(https://www.neso.energy/data-portal/etys-gb-transmission-system-boundaries),
NESO Open Data Licence. The shapefile carries authoritative boundary names
and geographic paths as published in the ETYS.
"""
import json
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent          # Renewable Energy Sites
RAW = ROOT / "Raw Data"

ZIP_URL = (
    "https://api.neso.energy/dataset/997f4820-1ad4-499b-b1fe-4b8d3d7fbc72"
    "/resource/e914fcec-1dc9-4f1f-97e7-59c0d9521bea/download"
    "/etys-boundary-gis-data-mar25.zip"
)
ZIP_PATH = RAW / "etys_boundaries.zip"
EXTRACT_DIR = RAW / "etys_boundary_gis"
OUT_PATH = RAW / "grid_boundaries.json"

LABEL_FIELDS = ["boundary_n", "boundary", "name", "label", "boundary_name", "bound_id", "id"]
NOTE_FIELDS = ["id", "description", "region", "area", "note", "comments"]


def fetch_zip() -> None:
    if ZIP_PATH.exists() and ZIP_PATH.stat().st_size > 0:
        print("cached → boundary zip")
        return
    req = urllib.request.Request(ZIP_URL, headers={"User-Agent": "enviro-data/1.0"})
    with urllib.request.urlopen(req, timeout=180) as r, open(ZIP_PATH, "wb") as f:
        f.write(r.read())
    print(f"downloaded → {ZIP_PATH.name} ({ZIP_PATH.stat().st_size} bytes)")


def extract_zip() -> None:
    if EXTRACT_DIR.exists() and any(EXTRACT_DIR.glob("**/*.shp")):
        print("cached → extracted shapefiles")
        return
    EXTRACT_DIR.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(ZIP_PATH) as z:
        z.extractall(EXTRACT_DIR)
    print(f"extracted → {EXTRACT_DIR.name}")


def pick_transform(pts: list[tuple[float, float]]):
    """Identify the shapefile CRS empirically and return a lon/lat converter.

    Candidates are tried against a UK bounding box; the first whose converted
    sample spans the UK wins. Returns (crs_name, converter) or None.
    """
    from pyproj import Transformer

    sample = pts[:: max(1, len(pts) // 25)][:25]

    def bbox_ok(converter) -> bool:
        lats, lons = [], []
        for x, y in sample:
            try:
                lon, lat = converter(x, y)
            except Exception:
                return False
            lats.append(lat)
            lons.append(lon)
        return (
            49.0 <= min(lats) and max(lats) <= 62.0
            and -9.5 <= min(lons) and max(lons) <= 3.5
        )

    candidates = [
        ("EPSG:4326 (lon/lat order)", lambda x, y: (x, y)),
        ("EPSG:4326 (lat/lon order)", lambda x, y: (y, x)),
        ("EPSG:27700 (OS BNG)", Transformer.from_crs(
            "EPSG:27700", "EPSG:4326", always_xy=True).transform),
        ("EPSG:3857 (Web Mercator)", Transformer.from_crs(
            "EPSG:3857", "EPSG:4326", always_xy=True).transform),
    ]
    for name, conv in candidates:
        if bbox_ok(conv):
            return name, conv
    return None


def main() -> None:
    fetch_zip()
    extract_zip()

    import shapefile

    shp_paths = sorted(EXTRACT_DIR.glob("**/*.shp"))
    if not shp_paths:
        raise SystemExit("No shapefile found in the extracted data")

    prj = next(EXTRACT_DIR.glob("**/*.prj"), None)
    if prj:
        print("prj (first 160 chars):", prj.read_text(errors="replace")[:160])

    boundaries = []
    crs_name = None
    converter = None
    for shp_path in shp_paths:
        sf = shapefile.Reader(str(shp_path))
        fields = [f[0] for f in sf.fields[1:]]  # drop DeletionFlag
        label_key = next((k for k in LABEL_FIELDS if k.lower() in
                          [f.lower() for f in fields]), None)
        note_key = next((k for k in NOTE_FIELDS if k.lower() in
                         [f.lower() for f in fields]), None)

        for sr in sf.shapeRecords():
            rec = sr.record.as_dict() if hasattr(sr.record, "as_dict") else {}
            def field(key):
                if key is None:
                    return ""
                for k, v in rec.items():
                    if k.lower() == key.lower():
                        return str(v)
                return ""

            label = field(label_key) or "boundary"
            note = field(note_key)

            pts = [(p[0], p[1]) for p in sr.shape.points]
            if not pts:
                continue

            if converter is None:
                picked = pick_transform(pts)
                if picked is None:
                    raise SystemExit(
                        "Could not identify shapefile CRS (no candidate landed "
                        "inside the UK bounding box)")
                crs_name, converter = picked
                print("detected shapefile CRS:", crs_name)

            coords = []
            for x, y in pts:
                lon, lat = converter(x, y)
                coords.append([round(lat, 5), round(lon, 5)])

            boundaries.append({
                "label": label,
                "note": note,
                "points": coords,
            })

    out = {
        "source": (
            "NESO ETYS GB Transmission System Boundaries shapefile "
            "(data portal dataset etys-gb-transmission-system-boundaries, "
            "NESO Open Data Licence), converted to lat/lon polylines "
            f"from {crs_name}."
        ),
        "crs": "EPSG:4326 (latitude, longitude pairs)",
        "boundaries": boundaries,
    }
    OUT_PATH.write_text(json.dumps(out, indent=1), encoding="utf-8")
    labels = sorted({b["label"] for b in boundaries})
    all_pts = [p for b in boundaries for p in b["points"]]
    print(f"boundaries written: {len(boundaries)} → {OUT_PATH.name}")
    print("labels:", ", ".join(labels))
    print(f"converted extent: lat {min(p[0] for p in all_pts):.3f}.."
          f"{max(p[0] for p in all_pts):.3f}, lon {min(p[1] for p in all_pts):.3f}.."
          f"{max(p[1] for p in all_pts):.3f}")


if __name__ == "__main__":
    main()
