import csv
import json
import math
import re
from pathlib import Path

import plotly.graph_objects as go
from pyproj import Transformer
from scipy.spatial import cKDTree

#paths

HERE = Path(__file__).parent.parent
DATA_PATH = HERE / "Cleaned Data" / "Renewable Project Data Cleaned.csv"
BOUNDARIES_PATH = HERE / "Raw Data" / "grid_boundaries.json"
LANDFALLS_PATH = HERE / "Raw Data" / "cable_landfalls.json"
CORRIDORS_PATH = HERE / "Raw Data" / "cable_corridors.json"
OUT_PATH  = HERE.parent / "visualisations" / "renewable_colocation_map.html"



# Coordinate conversion: OS British National Grid to lat/lon - note EPSGs are refs to the respective coordinate systems

_transformer = Transformer.from_crs("EPSG:27700", "EPSG:4326", always_xy=True)
_inverse = Transformer.from_crs("EPSG:4326", "EPSG:27700", always_xy=True)

def bng_to_latlon(easting: float, northing: float) -> tuple[float, float]:
    """
    Args:
        easting:  OS easting in metres (X-coordinate).
        northing: OS northing in metres (Y-coordinate).

    Returns:
        (latitude, longitude) in decimal degrees (WGS84).
    """
    lon, lat = _transformer.transform(easting, northing)
    return lat, lon


# ---------------------------------------------------------------------------
# Colour mapping
# ---------------------------------------------------------------------------
# Storage types take priority over technology type when present — they
# represent a distinct asset class regardless of co-located technology.
COLOUR_MAP = {
    # --- Storage types (shown when Storage Type is populated) ---
    "Stand-alone Storage":              "#e63946",  # red
    "Co-located with RE":               "#f4a261",  # orange
    "Co-located with fossil fuel plant":"#e76f51",  # burnt orange

    # --- Wind ---
    "Wind Onshore":                     "#2a9d8f",  # teal
    "Wind Offshore":                    "#264653",  # dark teal

    # --- Solar ---
    "Solar Photovoltaics":              "#e9c46a",  # yellow

    # --- Hydro / tidal / wave ---
    "Large Hydro":                      "#457b9d",  # steel blue
    "Small Hydro":                      "#a8dadc",  # light blue
    "Pumped Storage Hydroelectricity":  "#1d3557",  # navy
    "Tidal Stream":                     "#48cae4",  # cyan
    "Shoreline Wave":                   "#90e0ef",  # pale cyan

    # --- Bioenergy ---
    "Biomass (dedicated)":              "#606c38",  # dark green
    "Biomass (co-firing)":              "#a7c957",  # lime green
    "Anaerobic Digestion":              "#dda15e",  # tan
    "Landfill Gas":                     "#bc6c25",  # brown
    "Sewage Sludge Digestion":          "#8a5a44",  # dark brown
    "EfW Incineration":                 "#6a4c93",  # purple
    "Advanced Conversion Technologies": "#b5838d",  # mauve

    # --- Other renewables ---
    "Geothermal":                       "#f72585",  # pink
    "Hydrogen":                         "#7209b7",  # violet

    # --- Catch-all ---
    "Other":                            "#adb5bd",  # grey
}

DEFAULT_COLOUR = "#adb5bd"  # grey for anything not in the map

def get_colour(tech: str, storage: str) -> str:
    if storage and storage in COLOUR_MAP:
        return COLOUR_MAP[storage]
    return COLOUR_MAP.get(tech, DEFAULT_COLOUR)


# ---------------------------------------------------------------------------
# Dot size scaling — square root scale to handle the heavily skewed capacity
# distribution (median ~5 MW, max ~1728 MW). Maps sqrt(capacity) linearly
# onto the pixel range [MIN_SIZE, MAX_SIZE].
# ---------------------------------------------------------------------------
_SQRT_MAX = math.sqrt(1728)  # sqrt of dataset maximum
MIN_SIZE  = 4
MAX_SIZE  = 30

def capacity_to_size(capacity_str: str) -> float:
    try:
        cap = float(capacity_str)
        if cap <= 0:
            return MIN_SIZE
        return MIN_SIZE + (math.sqrt(cap) / _SQRT_MAX) * (MAX_SIZE - MIN_SIZE)
    except (ValueError, TypeError):
        return MIN_SIZE  # default for missing capacity


# ---------------------------------------------------------------------------
# Colocation candidate definitions
# ---------------------------------------------------------------------------
# Storage side: storage-class assets from REPD.
STORAGE_TECHS = {
    "Battery",
    "Compressed Air Energy Storage",
    "Flywheels",
    "Liquid Air Energy Storage",
    "Pumped Storage Hydroelectricity",
}
# Generation side: wind and solar projects, per the colocation question.
GENERATION_TECHS = {
    "Wind Onshore",
    "Wind Offshore",
    "Solar Photovoltaics",
}
# Slider distance thresholds in metres (default index → 500 m).
THRESHOLDS = [250, 500, 750, 1000, 1500, 2000, 3000, 5000, 7500, 10000, 15000, 20000]
DEFAULT_THRESHOLD_M = 500
MAX_PAIR_DISTANCE_M = max(THRESHOLDS)


# ---------------------------------------------------------------------------
# Grid boundary cut-lines (B6, B7, ...) — indicative positions only.
# ---------------------------------------------------------------------------
with open(BOUNDARIES_PATH, encoding="utf-8") as f:
    _boundary_data = json.load(f)

boundary_lats: list[float | None] = []
boundary_lons: list[float | None] = []
boundary_texts: list[str | None] = []
boundary_label_lats: list[float] = []
boundary_label_lons: list[float] = []
boundary_label_texts: list[str] = []

for _b in _boundary_data["boundaries"]:
    pts = _b["points"]
    hover = f"{_b['label']} — {_b['note']} (indicative position)"
    for lat, lon in pts:
        boundary_lats.append(lat)
        boundary_lons.append(lon)
        boundary_texts.append(hover)
    boundary_lats.append(None)
    boundary_lons.append(None)
    boundary_texts.append(None)
    mid = pts[len(pts) // 2]
    boundary_label_lats.append(mid[0])
    boundary_label_lons.append(mid[1])
    boundary_label_texts.append(_b["label"])


# ---------------------------------------------------------------------------
# Load data
# ---------------------------------------------------------------------------

# Pass 1 — build a lookup of Ref ID -> (lat, lon) for all valid plotted points
coord_by_ref: dict[str, tuple[float, float]] = {}
all_rows = []
storage_pts: list[dict] = []
generation_pts: list[dict] = []

with open(DATA_PATH, encoding="utf-8") as f:
    for row in csv.DictReader(f):
        try:
            easting  = float(row["X-coordinate"])
            northing = float(row["Y-coordinate"])
        except (ValueError, KeyError):
            continue

        lat, lon = bng_to_latlon(easting, northing)
        if not (49.0 <= lat <= 61.0 and -8.5 <= lon <= 2.0):
            continue

        row["_lat"] = lat
        row["_lon"] = lon
        row["_e"] = easting
        row["_n"] = northing
        all_rows.append(row)

        refid = row.get("Ref ID", "").strip()
        if refid:
            coord_by_ref[refid] = (lat, lon)

        tech = row.get("Technology Type", "").strip()
        storage = row.get("Storage Type", "").strip()
        site = row.get("Site Name", "").strip()
        pt = {
            "site": site,
            "tech": tech,
            "storage": storage,
            "refid": refid,
            "lat": lat,
            "lon": lon,
            "e": easting,
            "n": northing,
        }
        if tech in STORAGE_TECHS or storage:
            storage_pts.append(pt)
        if tech in GENERATION_TECHS:
            generation_pts.append(pt)

# Pass 2 — group points by legend category and collect co-location line segments
groups: dict[str, dict] = {}

line_lats: list[float | None] = []
line_lons: list[float | None] = []
seen_pairs: set[frozenset] = set()  # avoid drawing the same line twice

for row in all_rows:
    lat      = row["_lat"]
    lon      = row["_lon"]

    refid    = row.get("Ref ID", "").strip()
    site     = row.get("Site Name", "").strip()
    tech     = row.get("Technology Type", "").strip()
    storage  = row.get("Storage Type", "").strip()
    colocated= row.get("Storage Co-location REPD Ref ID", "").strip()
    capacity = row.get("Installed Capacity (MWelec)", "").strip()

    # Legend label: storage type if present, otherwise technology type
    legend_label = storage if storage else tech
    colour = get_colour(tech, storage)

    if legend_label not in groups:
        groups[legend_label] = {"lats": [], "lons": [], "labels": [], "sizes": [], "colour": colour}

    hover = f"<b>{site}</b><br>Technology: {tech}"
    if storage:
        hover += f"<br>Storage: {storage}"
    hover += f"<br>Capacity: {capacity} MWe"

    groups[legend_label]["lats"].append(lat)
    groups[legend_label]["lons"].append(lon)
    groups[legend_label]["labels"].append(hover)
    groups[legend_label]["sizes"].append(capacity_to_size(capacity))

    # Co-location lines
    if colocated and colocated.upper() != "NA" and refid:
        target_refs = [r.strip() for r in re.split(r"[,&]", colocated) if r.strip()]
        for target_ref in target_refs:
            pair = frozenset([refid, target_ref])
            if pair in seen_pairs:
                continue
            if target_ref in coord_by_ref:
                seen_pairs.add(pair)
                t_lat, t_lon = coord_by_ref[target_ref]
                line_lats.extend([lat, t_lat, None])
                line_lons.extend([lon, t_lon, None])


# ---------------------------------------------------------------------------
# Proximity pairs — storage ↔ wind/solar, in BNG metres via KD-tree
# ---------------------------------------------------------------------------
gen_tree = cKDTree([(p["e"], p["n"]) for p in generation_pts])

storage_gen_pairs: list[tuple[int, int, float]] = []
for s_idx, s in enumerate(storage_pts):
    for g_idx in gen_tree.query_ball_point([s["e"], s["n"]], r=MAX_PAIR_DISTANCE_M):
        g = generation_pts[g_idx]
        d = math.hypot(g["e"] - s["e"], g["n"] - s["n"])
        storage_gen_pairs.append((s_idx, g_idx, d))

# Cable landfalls — treat as extra generation-side candidates for pairing
landfalls: list[dict] = []
if LANDFALLS_PATH.exists():
    with open(LANDFALLS_PATH, encoding="utf-8") as f:
        for entry in json.load(f):
            easting, northing = _inverse.transform(entry["lon"], entry["lat"])
            landfalls.append({
                "site": f"Cable landfall — {entry['label']}",
                "e": easting,
                "n": northing,
                "lat": entry["lat"],
                "lon": entry["lon"],
            })

landfall_pairs: list[tuple[int, dict, float]] = []
landfall_targets = storage_pts + generation_pts
target_tree = cKDTree([(p["e"], p["n"]) for p in landfall_targets])
for l_idx, lf in enumerate(landfalls):
    for t_idx in target_tree.query_ball_point([lf["e"], lf["n"]], r=MAX_PAIR_DISTANCE_M):
        t = landfall_targets[t_idx]
        d = math.hypot(t["e"] - lf["e"], t["n"] - lf["n"])
        landfall_pairs.append((l_idx, t, d))

# Corridor outlines for optional display
corridor_lats: list[float | None] = []
corridor_lons: list[float | None] = []
if CORRIDORS_PATH.exists():
    with open(CORRIDORS_PATH, encoding="utf-8") as f:
        for corridor in json.load(f):
            for lon, lat in corridor["points"]:
                corridor_lats.append(lat)
                corridor_lons.append(lon)
            corridor_lats.append(None)
            corridor_lons.append(None)


def _fmt_dist(m: int) -> str:
    if m < 1000:
        return f"{m} m"
    return f"{m / 1000:g} km"


# ---------------------------------------------------------------------------
# Build map — boundary lines first, then proximity layers, then markers
# ---------------------------------------------------------------------------
fig = go.Figure()

fig.add_trace(go.Scattermap(
    lat=boundary_lats,
    lon=boundary_lons,
    mode="lines",
    line=dict(width=2, color="#546e7a"),
    text=boundary_texts,
    hoverinfo="text",
    name="Grid boundaries (indicative)",
    opacity=0.85,
))

fig.add_trace(go.Scattermap(
    lat=boundary_label_lats,
    lon=boundary_label_lons,
    mode="text",
    text=boundary_label_texts,
    textfont=dict(size=10, color="#37474f"),
    hoverinfo="skip",
    showlegend=False,
))

# Cable corridors (indicative outlines) and landfall points
if corridor_lats:
    fig.add_trace(go.Scattermap(
        lat=corridor_lats,
        lon=corridor_lons,
        mode="lines",
        line=dict(width=1, color="#9c27b0"),
        hoverinfo="skip",
        name="Wind export cable corridors (TCE)",
        opacity=0.5,
    ))

if landfalls:
    fig.add_trace(go.Scattermap(
        lat=[lf["lat"] for lf in landfalls],
        lon=[lf["lon"] for lf in landfalls],
        mode="markers",
        marker=dict(size=9, color="#6a1b9a"),
        text=[f"<b>{lf['site']}</b>" for lf in landfalls],
        hoverinfo="text",
        name="Cable landfall points (TCE)",
    ))

# Existing REPD co-location links
if line_lats:
    fig.add_trace(go.Scattermap(
        lat=line_lats,
        lon=line_lons,
        mode="lines",
        line=dict(width=1.5, color="black"),
        hoverinfo="skip",
        name="Co-located (linked)",
        opacity=0.6,
    ))

# Proximity-link traces, one per slider threshold. The slider toggles which
# one is visible; each step label carries its live pair count.
threshold_trace_indices: list[int] = []
base_visible_flags: list[bool] = []

def _append_pair(arr_lats, arr_lons, arr_texts, a_lat, a_lon, b_lat, b_lon, text):
    arr_lats.extend([a_lat, b_lat, None])
    arr_lons.extend([a_lon, b_lon, None])
    arr_texts.extend([text, text, None])

for thr in THRESHOLDS:
    thr_lats: list[float | None] = []
    thr_lons: list[float | None] = []
    thr_texts: list[str | None] = []

    for s_idx, g_idx, d in storage_gen_pairs:
        if d > thr:
            continue
        s, g = storage_pts[s_idx], generation_pts[g_idx]
        text = (f"Opportunity link ({d:.0f} m)<br>"
                f"Storage: {s['site']}<br>Generation: {g['site']} ({g['tech']})")
        _append_pair(thr_lats, thr_lons, thr_texts,
                     s["lat"], s["lon"], g["lat"], g["lon"], text)

    for l_idx, target, d in landfall_pairs:
        if d > thr:
            continue
        lf = landfalls[l_idx]
        text = (f"Landfall opportunity link ({d:.0f} m)<br>"
                f"{lf['site']}<br>Nearest: {target['site']}")
        _append_pair(thr_lats, thr_lons, thr_texts,
                     lf["lat"], lf["lon"], target["lat"], target["lon"], text)

    n_links = len(thr_texts) // 3
    is_default = (thr == DEFAULT_THRESHOLD_M)
    fig.add_trace(go.Scattermap(
        lat=thr_lats,
        lon=thr_lons,
        mode="lines",
        line=dict(width=2, color="#7b1fa2"),
        text=thr_texts,
        hoverinfo="text",
        name=f"Proximity links ≤ {_fmt_dist(thr)}",
        visible=is_default,
        opacity=0.75,
    ))
    threshold_trace_indices.append(len(fig.data) - 1)
    base_visible_flags.append(is_default)

for legend_label, data in sorted(groups.items()):
    fig.add_trace(go.Scattermap(
        lat=data["lats"],
        lon=data["lons"],
        mode="markers",
        marker=dict(size=data["sizes"], opacity=0.7, color=data["colour"]),
        text=data["labels"],
        hoverinfo="text",
        name=legend_label,
    ))
    base_visible_flags.append(True)

# Visible flags for every figure trace: static traces all True.
static_visible = [True] * (len(fig.data) - len(threshold_trace_indices) - 0)
# threshold traces are the trailing block inserted before marker traces; build
# the full flag list in figure order instead:
visible_order: list[bool] = []
threshold_set = set(threshold_trace_indices)
default_threshold_trace = threshold_trace_indices[THRESHOLDS.index(DEFAULT_THRESHOLD_M)]
for idx in range(len(fig.data)):
    if idx in threshold_set:
        visible_order.append(idx == default_threshold_trace)
    else:
        visible_order.append(True)

slider_steps = []
for step_i, thr in enumerate(THRESHOLDS):
    flags = list(visible_order)
    for idx in threshold_set:
        flags[idx] = False
    flags[threshold_trace_indices[step_i]] = True
    slider_steps.append(dict(
        method="update",
        args=[{"visible": flags}, {}],
        label=_fmt_dist(thr),
    ))

fig.update_layout(
    title=dict(
        text=(
            "UK Renewable Energy and Storage Projects<br>"
            "<sup>Source: GOV.UK Renewable Energy Planning Database (REPD) - Jul 2026</sup>"
        )  
    ),
    map=dict(
        style="carto-positron",
        center=dict(lat=54.5, lon=-2.5),
        zoom=5,
    ),
    legend=dict(
        title=dict(text="Technology / Storage Type"),
        bgcolor="rgba(255,255,255,0.85)",
        bordercolor="#cccccc",
        borderwidth=1,
    ),
    sliders=[dict(
        active=THRESHOLDS.index(DEFAULT_THRESHOLD_M),
        currentvalue=dict(prefix="Max link distance: "),
        pad=dict(t=40),
        steps=slider_steps,
    )],
    margin=dict(l=0, r=0, t=40, b=70),
)


def write_map_html(fig: go.Figure, out_path: Path) -> None:
    """Write the map wrapped so GitHub Pages keeps the site nav bar."""
    body = fig.to_html(full_html=False, include_plotlyjs="cdn")
    doc = (
        "---\n"
        "layout: none\n"
        "---\n"
        "<html>\n"
        "<head><meta charset=\"utf-8\" />\n"
        "<style>body{margin:0;padding-top:2.8rem;box-sizing:border-box}"
        ".site-nav{box-sizing:border-box}</style></head>\n"
        "<body>\n"
        "{% include nav.html %}\n"
        + body +
        "\n</body>\n</html>\n"
    )
    out_path.write_text(doc, encoding="utf-8")
    print(f"Saved → {out_path}")

write_map_html(fig, OUT_PATH)
print(f"storage candidates: {len(storage_pts)}, generation candidates: {len(generation_pts)}")
print(f"proximity pairs ≤ {MAX_PAIR_DISTANCE_M} m: {len(storage_gen_pairs)} + {len(landfall_pairs)} landfall links")
