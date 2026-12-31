"""One-off inspection of the extracted NESO boundary shapefile."""
import shapefile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
GIS = ROOT / "Raw Data" / "etys_boundary_gis"

print("files:")
for p in sorted(GIS.glob("**/*")):
    print(" ", p.relative_to(GIS))

for shp_path in sorted(GIS.glob("**/*.shp")):
    sf = shapefile.Reader(str(shp_path))
    print("\nshapefile:", shp_path.name)
    print("fields:", [(f[0], f[1]) for f in sf.fields])
    for sr in list(sf.shapeRecords())[:3]:
        rec = sr.record.as_dict() if hasattr(sr.record, "as_dict") else dict(sr.record)
        print("record sample:", rec)
