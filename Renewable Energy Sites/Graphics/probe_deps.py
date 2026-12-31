"""One-off dependency probe: prints which geo packages the venv can import."""
import importlib.util

MODS = ["numpy", "scipy", "shapely", "plotly", "pyproj"]

for m in MODS:
    print(f"{m}: {'yes' if importlib.util.find_spec(m) else 'no'}")
