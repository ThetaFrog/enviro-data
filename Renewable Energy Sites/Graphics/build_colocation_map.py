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
CABLE_LINKS_PATH = HERE / "Raw Data" / "cable_links.json"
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
STORAGE_TECHS = {
    "Battery",
    "Compressed Air Energy Storage",
    "Flywheels",
    "Liquid Air Energy Storage",
    "Pumped Storage Hydroelectricity",
}
GENERATION_TECHS = {
    "Wind Onshore",
    "Wind Offshore",
    "Solar Photovoltaics",
}
# Slider distance thresholds in metres (default index → 500 m).
THRESHOLDS = [250, 500, 750, 1000, 1500, 2000, 3000, 5000, 7500, 10000, 15000, 20000]
DEFAULT_THRESHOLD_M = 500
MAX_PAIR_DISTANCE_M = max(THRESHOLDS)
DETAIL_ZOOM = 10  # swap clusters for full detail once links are legible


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
    hover = f"{_b['label']} — {_b['note']} (NESO ETYS boundary)"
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
        pt = {
            "site": row.get("Site Name", "").strip(),
            "tech": tech,
            "storage": storage,
            "refid": refid,
            "lat": lat, "lon": lon,
            "e": easting, "n": northing,
        }
        if tech in STORAGE_TECHS or storage:
            storage_pts.append(pt)
        if tech in GENERATION_TECHS:
            generation_pts.append(pt)

# Pass 2 — group points by legend category and collect co-location line segments
groups: dict[str, dict] = {}

line_lats: list[float | None] = []
line_lons: list[float | None] = []
seen_pairs: set[frozenset] = set()

for row in all_rows:
    lat      = row["_lat"]
    lon      = row["_lon"]

    refid    = row.get("Ref ID", "").strip()
    site     = row.get("Site Name", "").strip()
    tech     = row.get("Technology Type", "").strip()
    storage  = row.get("Storage Type", "").strip()
    colocated= row.get("Storage Co-location REPD Ref ID", "").strip()
    capacity = row.get("Installed Capacity (MWelec)", "").strip()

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
# Cable spine links (landfall → offshore wind), from Crown Estate corridors
# ---------------------------------------------------------------------------
cable_links: list[dict] = []
if CABLE_LINKS_PATH.exists():
    with open(CABLE_LINKS_PATH, encoding="utf-8") as f:
        cable_links = json.load(f)

spine_lats: list[float | None] = []
spine_lons: list[float | None] = []
landfall_marker_lats: list[float] = []
landfall_marker_lons: list[float] = []
landfall_marker_texts: list[str] = []
unmatched_end_lats: list[float] = []
unmatched_end_lons: list[float] = []
unmatched_end_texts: list[str] = []
landfalls: list[dict] = []

for link in cable_links:
    lf, off = link["landfall"], link["offshore"]
    end = link["match"] or off
    spine_lats.extend([lf["lat"], end["lat"], None])
    spine_lons.extend([lf["lon"], end["lon"], None])
    landfall_marker_lats.append(lf["lat"])
    landfall_marker_lons.append(lf["lon"])
    landfall_marker_texts.append(f"<b>Landfall — {link['label']}</b>")
    if link["match"] is None:
        unmatched_end_lats.append(off["lat"])
        unmatched_end_lons.append(off["lon"])
        unmatched_end_texts.append(f"<b>Corridor offshore end — {link['label']}</b><br>(no REPD offshore wind match)")
    e, n = _inverse.transform(lf["lon"], lf["lat"])
    landfalls.append({"site": f"Cable landfall — {link['label']}", "lat": lf["lat"], "lon": lf["lon"], "e": e, "n": n})


# ---------------------------------------------------------------------------
# Proximity pairs — storage ↔ wind/solar and landfall ↔ sites, in BNG metres
# ---------------------------------------------------------------------------
gen_tree = cKDTree([(p["e"], p["n"]) for p in generation_pts])

storage_gen_pairs: list[tuple[int, int, float]] = []
for s_idx, s in enumerate(storage_pts):
    for g_idx in gen_tree.query_ball_point([s["e"], s["n"]], r=MAX_PAIR_DISTANCE_M):
        g = generation_pts[g_idx]
        d = math.hypot(g["e"] - s["e"], g["n"] - s["n"])
        storage_gen_pairs.append((s_idx, g_idx, d))

landfall_pairs: list[tuple[int, dict, float]] = []
landfall_targets = storage_pts + generation_pts
target_tree = cKDTree([(p["e"], p["n"]) for p in landfall_targets])
for l_idx, lf in enumerate(landfalls):
    for t_idx in target_tree.query_ball_point([lf["e"], lf["n"]], r=MAX_PAIR_DISTANCE_M):
        t = landfall_targets[t_idx]
        d = math.hypot(t["e"] - lf["e"], t["n"] - lf["n"])
        landfall_pairs.append((l_idx, t, d))


def _fmt_dist(m: int) -> str:
    if m < 1000:
        return f"{m} m"
    return f"{m / 1000:g} km"


# ---------------------------------------------------------------------------
# Build map — boundaries, spines, landfalls, threshold layers, then detail
# ---------------------------------------------------------------------------
fig = go.Figure()

fig.add_trace(go.Scattermap(
    lat=boundary_lats,
    lon=boundary_lons,
    mode="lines",
    line=dict(width=2, color="#546e7a"),
    text=boundary_texts,
    hoverinfo="text",
    name="Grid boundaries (NESO ETYS)",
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

if spine_lats:
    fig.add_trace(go.Scattermap(
        lat=spine_lats,
        lon=spine_lons,
        mode="lines",
        line=dict(width=1.5, color="#9c27b0"),
        hoverinfo="skip",
        name="Export cable spines (TCE)",
        opacity=0.6,
    ))

if landfall_marker_lats:
    fig.add_trace(go.Scattermap(
        lat=landfall_marker_lats,
        lon=landfall_marker_lons,
        mode="markers",
        marker=dict(size=9, color="#6a1b9a"),
        text=landfall_marker_texts,
        hoverinfo="text",
        name="Cable landfall points (TCE)",
    ))

if unmatched_end_lats:
    fig.add_trace(go.Scattermap(
        lat=unmatched_end_lats,
        lon=unmatched_end_lons,
        mode="markers",
        marker=dict(size=8, color="#9c27b0"),
        text=unmatched_end_texts,
        hoverinfo="text",
        name="Corridor offshore ends (no REPD match)",
        opacity=0.7,
    ))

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

# Per-threshold layers: violet link lines, clustered opportunity circles
# (numbered when zoomed out), and the sieved partner-generation markers.
threshold_trace_indices: dict[int, dict[str, int]] = {}
zoom_groups: list[list[int]] = []
link_groups: list[int] = []
detail_trace_indices: list[int] = []
visible_order: list[bool] = []
threshold_traces: set[int] = set()
default_group_traces: set[int] = set()

for thr in THRESHOLDS:
    thr_lats: list[float | None] = []
    thr_lons: list[float | None] = []
    thr_texts: list[str | None] = []

    active_storage: dict[int, bool] = {}
    active_gen: dict[int, dict] = {}
    active_landfalls: dict[int, dict] = {}

    for s_idx, g_idx, d in storage_gen_pairs:
        if d > thr:
            continue
        s, g = storage_pts[s_idx], generation_pts[g_idx]
        # Same-site twin rows (battery + solar/wind entries at identical
        # coordinates) are already-realised co-locations, not opportunities:
        # skip degenerate pairs and identical site names.
        if d < 30 or s["site"].casefold() == g["site"].casefold():
            continue
        active_storage[s_idx] = True
        active_gen[g_idx] = g
        text = (f"Opportunity link ({d:.0f} m)<br>"
                f"Storage: {s['site']}<br>Generation: {g['site']} ({g['tech']})")
        thr_lats.extend([s["lat"], g["lat"], None])
        thr_lons.extend([s["lon"], g["lon"], None])
        thr_texts.extend([text, text, None])

    for l_idx, target, d in landfall_pairs:
        if d > thr:
            continue
        lf = landfalls[l_idx]
        active_landfalls[l_idx] = lf
        text = (f"Landfall opportunity link ({d:.0f} m)<br>"
                f"{lf['site']}<br>Nearest: {target['site']}")
        thr_lats.extend([lf["lat"], target["lat"], None])
        thr_lons.extend([lf["lon"], target["lon"], None])
        thr_texts.extend([text, text, None])

    cluster_pts = [storage_pts[i] for i in active_storage] + list(active_landfalls.values())
    # Static cluster circles: bin opportunity points on a coarse grid so the
    # overview shows numbered violet circles instead of overlapping markers.
    bins: dict[tuple[int, int], dict] = {}
    for p in cluster_pts:
        key = (round(p["lat"] / 0.20), round(p["lon"] / 0.32))
        b = bins.setdefault(key, {"lat": 0.0, "lon": 0.0, "n": 0})
        b["lat"] += p["lat"]
        b["lon"] += p["lon"]
        b["n"] += 1
    cluster_circle_lats = [b["lat"] / b["n"] for b in bins.values()]
    cluster_circle_lons = [b["lon"] / b["n"] for b in bins.values()]
    cluster_circle_texts = [str(b["n"]) for b in bins.values()]
    cluster_circle_sizes = [min(34, 16 + 4 * math.sqrt(b["n"])) for b in bins.values()]

    sieve_pts = list(active_gen.values())
    sieve_texts = [f"<b>{p['site']}</b><br>partner generation at ≤ {_fmt_dist(thr)} ({p['tech']})" for p in sieve_pts]

    is_default = (thr == DEFAULT_THRESHOLD_M)

    fig.add_trace(go.Scattermap(
        lat=thr_lats, lon=thr_lons,
        mode="lines",
        line=dict(width=2, color="#7b1fa2"),
        text=thr_texts, hoverinfo="text",
        name=f"Proximity links ≤ {_fmt_dist(thr)}",
        visible=is_default, opacity=0.75,
    ))
    link_idx = len(fig.data) - 1

    fig.add_trace(go.Scattermap(
        lat=cluster_circle_lats,
        lon=cluster_circle_lons,
        mode="markers+text",
        marker=dict(size=cluster_circle_sizes, color="#7b1fa2", opacity=0.85),
        text=cluster_circle_texts,
        textposition="middle center",
        textfont=dict(size=11, color="white"),
        hoverinfo="skip",
        name=f"Opportunity clusters ≤ {_fmt_dist(thr)}",
        visible=is_default,
        showlegend=False,
    ))
    cluster_idx = len(fig.data) - 1

    fig.add_trace(go.Scattermap(
        lat=[p["lat"] for p in sieve_pts],
        lon=[p["lon"] for p in sieve_pts],
        mode="markers",
        marker=dict(size=7, color="#2a9d8f", opacity=0.9),
        text=sieve_texts, hoverinfo="text",
        name=f"Partner generation sites ≤ {_fmt_dist(thr)}",
        visible=is_default,
        showlegend=False,
    ))
    sieve_idx = len(fig.data) - 1

    # Exact-location purple markers for the contributing storage sites and
    # landfalls, shown beside the numbered circles at overview zoom.
    fig.add_trace(go.Scattermap(
        lat=[p["lat"] for p in cluster_pts],
        lon=[p["lon"] for p in cluster_pts],
        mode="markers",
        marker=dict(size=6, color="#7b1fa2", opacity=0.9),
        text=[f"<b>{p['site']}</b><br>storage-side opportunity at ≤ {_fmt_dist(thr)}" for p in cluster_pts],
        hoverinfo="text",
        name=f"Opportunity sites ≤ {_fmt_dist(thr)}",
        visible=is_default,
        showlegend=False,
    ))
    site_idx = len(fig.data) - 1

    threshold_trace_indices[thr] = {
        "link": link_idx, "cluster": cluster_idx,
        "sieve": sieve_idx, "site": site_idx,
    }
    threshold_traces.update({link_idx, cluster_idx, sieve_idx, site_idx})
    zoom_groups.append([cluster_idx, site_idx])
    link_groups.append(link_idx)
    if is_default:
        default_group_traces = {link_idx, cluster_idx, sieve_idx, site_idx}
    for _ in range(4):
        visible_order.append(is_default)

# Full site detail — hidden by default, revealed by zooming past DETAIL_ZOOM.
for legend_label, data in sorted(groups.items()):
    fig.add_trace(go.Scattermap(
        lat=data["lats"],
        lon=data["lons"],
        mode="markers",
        marker=dict(size=data["sizes"], opacity=0.7, color=data["colour"]),
        text=data["labels"],
        hoverinfo="text",
        name=legend_label,
        visible=False,
    ))
    detail_trace_indices.append(len(fig.data) - 1)
    visible_order.append(False)

for idx in range(len(fig.data)):
    if idx >= len(visible_order):
        visible_order.append(True)

slider_steps = []
for step_i, thr in enumerate(THRESHOLDS):
    group = threshold_trace_indices[thr]
    flags = []
    for idx in range(len(fig.data)):
        if idx in detail_trace_indices:
            flags.append(False)
        elif idx == group["link"] or idx == group["sieve"] or idx == group["cluster"] or idx == group["site"]:
            flags.append(True)
        elif idx in threshold_traces:
            # Other thresholds' layers stay hidden; the zoom controller
            # suppresses this step's circle/marker pair when zoomed in.
            flags.append(False)
        else:
            flags.append(True)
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


def write_map_html(fig: go.Figure, out_path: Path, detail_indices=None,
                   zoom_groups=None, link_groups=None, default_active=None) -> None:
    """Write the map wrapped so GitHub Pages keeps the site nav bar."""
    body = fig.to_html(full_html=False, include_plotlyjs="cdn")
    zoom_script = ""
    if detail_indices or zoom_groups:
        zoom_script = (
            "\n<script>\n"
            "(function () {\n"
            "  var detail = " + json.dumps(detail_indices or []) + ";\n"
            "  var groups = " + json.dumps(zoom_groups or []) + ";\n"
            "  var links = " + json.dumps(link_groups or []) + ";\n"
            "  var defActive = " + json.dumps(default_active if default_active is not None else 0) + ";\n"
            "  var zoomLimit = " + str(DETAIL_ZOOM) + ";\n"
            "  function gd() { return document.querySelector('.plotly-graph-div'); }\n"
            "  var shown = null;\n"
            "  function activeIdx(el) {\n"
            "    // Active threshold = whichever violet link trace the slider\n"
            "    // left visible; link visibility is slider-owned only, so the\n"
            "    // read is immune to zoom toggling and slider internals.\n"
            "    for (var i = 0; i < links.length; i++) {\n"
            "      var tr = el.data[links[i]];\n"
            "      if (tr && (tr.visible === undefined || tr.visible === true)) {\n"
            "        return i;\n"
            "      }\n"
            "    }\n"
            "    return defActive;\n"
            "  }\n"
            "  function apply(zoom) {\n"
            "    var want = zoom >= zoomLimit;\n"
            "    shown = want;\n"
            "    var el = gd();\n"
            "    Plotly.restyle(el, {visible: want}, detail);\n"
            "    // Every threshold's cluster/site layers off, then only the\n"
            "    // slider-active threshold's pair back on when zoomed out.\n"
            "    var flat = [];\n"
            "    groups.forEach(function (g) { flat = flat.concat(g); });\n"
            "    Plotly.restyle(el, {visible: false}, flat);\n"
            "    if (!want) {\n"
            "      var g = groups[activeIdx(el)] || [];\n"
            "      if (g.length) Plotly.restyle(el, {visible: true}, g);\n"
            "    }\n"
            "  }\n"
            "  function resync(el) {\n"
            "    var zoom = (el._fullLayout && el._fullLayout.map)\n"
            "               ? el._fullLayout.map.zoom : 5;\n"
            "    shown = null;\n"
            "    apply(zoom);\n"
            "  }\n"
            "  function bind() {\n"
            "    var el = gd();\n"
            "    if (!el || !el.on) { setTimeout(bind, 300); return; }\n"
            "    el.on('plotly_relayout', function (e) {\n"
            "      var z = (e['map.zoom'] !== undefined) ? e['map.zoom'] : el._fullLayout.map.zoom;\n"
            "      apply(z);\n"
            "    });\n"
            "    // Slider 'update' steps emit restyle/relayout events without\n"
            "    // a zoom key; run the same sync so the overview pair follows\n"
            "    // the newly active threshold and stays hidden when zoomed in.\n"
            "    el.on('plotly_restyle', function () { setTimeout(function () { resync(el); }, 0); });\n"
            "    // Slider changes flip cluster layers on via its own update\n"
            "    // args; re-apply the zoom-dependent state afterwards so only\n"
            "    the active threshold stays visible when zoomed in.\n"
            "    el.on('plotly_sliderchange', function () { setTimeout(function () { resync(el); }, 0); });\n"
            "    el.on('plotly_sliderend', function () { setTimeout(function () { resync(el); }, 0); });\n"
            "    resync(el);\n"
            "  }\n"
            "  bind();\n"
            "})();\n"
            "</script>\n"
        )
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
        zoom_script +
        "\n</body>\n</html>\n"
    )
    out_path.write_text(doc, encoding="utf-8")
    print(f"Saved → {out_path}")

write_map_html(fig, OUT_PATH,
                detail_indices=detail_trace_indices,
                zoom_groups=zoom_groups,
                link_groups=link_groups,
                default_active=THRESHOLDS.index(DEFAULT_THRESHOLD_M))
print(f"storage candidates: {len(storage_pts)}, generation candidates: {len(generation_pts)}")
print(f"proximity pairs ≤ {MAX_PAIR_DISTANCE_M} m: {len(storage_gen_pairs)} + {len(landfall_pairs)} landfall links")
print(f"cable spines: {len(cable_links)} (unmatched offshore ends: {len(unmatched_end_lats)})")
