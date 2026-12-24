"""Pure-Python interactive Leaflet + OpenSeaMap HTML map generator for SVP casts."""

from __future__ import annotations

import html
import json
import math
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import quote

import numpy as np
import pandas as pd

from fgmg_survey_toolkit.core.models import (
    LogCallback,
    SvpProfile,
    SvpStats,
    emit_log,
)
from fgmg_survey_toolkit.core.readers.svp import (
    compute_svp_stats,
    decimal_degrees_to_ddm,
)
from fgmg_survey_toolkit.core.reporting import COLOR_SV, format_duration_seconds

if TYPE_CHECKING:
    from fgmg_survey_toolkit.core.readers.kmall import (
        KmallCoverageSeries,
        KmallSensorSeries,
        KmallSvpCast,
    )

LEAFLET_CSS_URL = "https://unpkg.com/leaflet@1.9.4/dist/leaflet.css"
LEAFLET_CSS_INTEGRITY = "sha256-p4NxAoJBhIIN+hmNHrzRCf9tD/miZyoHS5obTRR9BMY="
LEAFLET_JS_URL = "https://unpkg.com/leaflet@1.9.4/dist/leaflet.js"
LEAFLET_JS_INTEGRITY = "sha256-20nQCchB9co0qIjJZRGuk2/Z9VM+kNiyxNV1lvTlZBo="
OPENSEAMAP_TILE_URL = "https://tiles.openseamap.org/seamark/{z}/{x}/{y}.png"
ESRI_OCEAN_TILE_URL = (
    "https://server.arcgisonline.com/ArcGIS/rest/services/Ocean/"
    "World_Ocean_Base/MapServer/tile/{z}/{y}/{x}"
)
ESRI_OCEAN_REF_TILE_URL = (
    "https://server.arcgisonline.com/ArcGIS/rest/services/Ocean/"
    "World_Ocean_Reference/MapServer/tile/{z}/{y}/{x}"
)
ESRI_STREET_TILE_URL = (
    "https://server.arcgisonline.com/ArcGIS/rest/services/"
    "World_Street_Map/MapServer/tile/{z}/{y}/{x}"
)
ESRI_IMAGERY_TILE_URL = (
    "https://server.arcgisonline.com/ArcGIS/rest/services/"
    "World_Imagery/MapServer/tile/{z}/{y}/{x}"
)
EMODNET_WMS_URL = "https://ows.emodnet-bathymetry.eu/wms"
GEBCO_WMS_URL = "https://wms.gebco.net/mapserv?"

_ZERO_COORD_EPS = 1e-9
_MAX_SPARKLINE_POINTS = 150
_DEFAULT_MAX_TRACK_POINTS = 10_000
_DEFAULT_MAX_COVERAGE_POINTS = 5_000
_DEFAULT_COVERAGE_SMOOTH_WINDOW = 7
_DEFAULT_COVERAGE_MAX_JUMP_M = 5_000.0
_DEFAULT_GAP_BREAK_SEC = 60.0
_EARTH_RADIUS_KM = 6371.0088
_MPS_TO_KNOTS = 1.9438444924406
_KM_PER_NM = 1.852
_METERS_PER_DEG_LAT = 111_320.0
_TRACK_COLORS: tuple[str, ...] = (
    COLOR_SV,
    "#d97706",
    "#0f766e",
    "#7c3aed",
    "#dc2626",
)
_COVERAGE_COLORS: tuple[str, ...] = (
    "#0284c7",
    "#ea580c",
    "#16a34a",
    "#9333ea",
    "#e11d48",
)


def _safe_json_for_script(payload: Any) -> str:
    """Serialize JSON safely for inline <script> blocks without raw HTML tags."""
    return (
        json.dumps(payload, ensure_ascii=False)
        .replace("&", "\\u0026")
        .replace("<", "\\u003c")
        .replace(">", "\\u003e")
        .replace("\u2028", "\\u2028")
        .replace("\u2029", "\\u2029")
    )


def _base_map_css() -> str:
    return f"""    html, body {{
      margin: 0;
      padding: 0;
      height: 100%;
      width: 100%;
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Helvetica, Arial, sans-serif;
      color: #0f172a;
      background: #e2e8f0;
    }}
    #map {{
      position: absolute;
      inset: 0;
      width: 100%;
      height: 100%;
    }}
    .map-banner {{
      position: absolute;
      top: 12px;
      left: 54px;
      z-index: 1000;
      background: rgba(255, 255, 255, 0.94);
      border-left: 4px solid {COLOR_SV};
      border-radius: 6px;
      box-shadow: 0 2px 10px rgba(15, 23, 42, 0.18);
      padding: 8px 14px;
      max-width: min(580px, calc(100vw - 140px));
    }}
    .map-banner h1 {{
      margin: 0;
      font-size: 15px;
      font-weight: 700;
      color: {COLOR_SV};
      line-height: 1.25;
    }}
    .map-banner p {{
      margin: 3px 0 0;
      font-size: 12px;
      color: #475569;
    }}
    .map-toolbar {{
      margin-top: 6px;
      display: flex;
      gap: 6px;
      align-items: center;
      flex-wrap: wrap;
    }}
    .map-btn {{
      border: 1px solid #cbd5e1;
      background: #ffffff;
      color: #1e293b;
      border-radius: 4px;
      padding: 3px 8px;
      font-size: 11px;
      font-weight: 600;
      cursor: pointer;
    }}
    .map-btn:hover {{
      background: #f1f5f9;
      border-color: {COLOR_SV};
      color: {COLOR_SV};
    }}
    .cast-select {{
      border: 1px solid #cbd5e1;
      border-radius: 4px;
      padding: 3px 6px;
      font-size: 11px;
      color: #1e293b;
      background: #ffffff;
      max-width: 260px;
    }}
    .svp-marker-icon {{
      background: transparent;
      border: none;
    }}
    .svp-marker-badge {{
      display: flex;
      align-items: center;
      justify-content: center;
      min-width: 24px;
      height: 24px;
      padding: 0 5px;
      border-radius: 999px;
      background: {COLOR_SV};
      color: #ffffff;
      font-size: 11px;
      font-weight: 700;
      border: 2px solid #ffffff;
      box-shadow: 0 2px 6px rgba(15, 23, 42, 0.45);
      box-sizing: border-box;
      white-space: nowrap;
      transition: transform 0.12s ease;
    }}
    .svp-marker-badge:hover {{
      transform: scale(1.14);
      background: #0b4a99;
    }}
    .track-endpoint-badge {{
      display: flex;
      align-items: center;
      justify-content: center;
      width: 24px;
      height: 24px;
      border-radius: 999px;
      color: #ffffff;
      font-size: 11px;
      font-weight: 700;
      border: 2px solid #ffffff;
      box-shadow: 0 2px 6px rgba(15, 23, 42, 0.45);
      box-sizing: border-box;
    }}
    .track-start-badge {{
      background: #15803d;
    }}
    .track-end-badge {{
      background: #b91c1c;
    }}
    .svp-popup {{
      min-width: 268px;
      max-width: 320px;
      font-size: 12px;
      line-height: 1.35;
    }}
    .svp-popup-header {{
      margin-bottom: 6px;
      padding-bottom: 5px;
      border-bottom: 1px solid #e2e8f0;
      color: {COLOR_SV};
      word-break: break-word;
    }}
    .svp-badge {{
      display: inline-block;
      background: {COLOR_SV};
      color: #ffffff;
      border-radius: 4px;
      padding: 1px 5px;
      font-size: 11px;
      font-weight: 700;
      margin-right: 4px;
    }}
    .cov-swatch {{
      display: inline-block;
      width: 10px;
      height: 10px;
      border-radius: 2px;
      margin-right: 6px;
      vertical-align: middle;
    }}
    .svp-popup-table {{
      width: 100%;
      border-collapse: collapse;
      margin-bottom: 6px;
    }}
    .svp-popup-table th {{
      text-align: left;
      font-weight: 600;
      color: #475569;
      padding: 2px 8px 2px 0;
      vertical-align: top;
      white-space: nowrap;
    }}
    .svp-popup-table td {{
      color: #0f172a;
      padding: 2px 0;
      word-break: break-word;
    }}
    .svp-popup-chart {{
      margin: 6px 0 4px;
      text-align: center;
    }}
    .svp-sparkline {{
      display: block;
      margin: 0 auto;
      max-width: 100%;
      height: auto;
    }}
    .svp-popup-links {{
      margin-top: 6px;
      padding-top: 6px;
      border-top: 1px solid #e2e8f0;
      display: flex;
      gap: 6px;
      flex-wrap: wrap;
    }}
    .svp-popup-link {{
      display: inline-block;
      padding: 3px 8px;
      border-radius: 4px;
      background: #eff6ff;
      color: {COLOR_SV};
      text-decoration: none;
      font-weight: 600;
      font-size: 11px;
      border: 1px solid #bfdbfe;
    }}
    .svp-popup-link:hover {{
      background: #dbeafe;
    }}
    .coord-box {{
      background: rgba(255, 255, 255, 0.92);
      padding: 4px 8px;
      border-radius: 4px;
      box-shadow: 0 1px 5px rgba(15, 23, 42, 0.2);
      font-size: 11px;
      font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
      color: #1e293b;
    }}
    .offline-warning {{
      margin: 80px auto;
      max-width: 520px;
      background: #ffffff;
      border-left: 4px solid #dc2626;
      border-radius: 6px;
      padding: 18px 20px;
      box-shadow: 0 2px 12px rgba(15, 23, 42, 0.15);
    }}"""


def _base_map_layers_js() -> str:
    return f"""      function toDdm(value, isLat) {{
        const hemi = isLat ? (value >= 0 ? "N" : "S") : (value >= 0 ? "E" : "W");
        const absVal = Math.abs(value);
        let deg = Math.floor(absVal);
        let min = (absVal - deg) * 60.0;
        if (min >= 59.9995) {{
          deg += 1;
          min = 0.0;
        }}
        return deg + "\\u00b0 " + min.toFixed(3).padStart(6, "0") + "' " + hemi;
      }}

      const esriOceanLayer = L.layerGroup([
        L.tileLayer("{ESRI_OCEAN_TILE_URL}", {{
          maxNativeZoom: 13,
          maxZoom: 18,
          attribution: 'Tiles &copy; Esri &mdash; Sources: GEBCO, NOAA, CHS, OSU, UNH, CSUMB, National Geographic, DeLorme, NAVTEQ, and Esri'
        }}),
        L.tileLayer("{ESRI_OCEAN_REF_TILE_URL}", {{
          maxNativeZoom: 13,
          maxZoom: 18,
          zIndex: 150,
          attribution: 'Tiles &copy; Esri'
        }})
      ]);

      const esriStreetLayer = L.tileLayer("{ESRI_STREET_TILE_URL}", {{
        maxZoom: 18,
        attribution: 'Tiles &copy; Esri &mdash; Source: Esri, DeLorme, NAVTEQ, USGS, Intermap, iPC, NRCAN, Esri Japan, METI, Esri China (Hong Kong), Esri Thailand, TomTom'
      }});

      const esriImageryLayer = L.tileLayer("{ESRI_IMAGERY_TILE_URL}", {{
        maxZoom: 18,
        attribution: 'Tiles &copy; Esri'
      }});

      const emodnetLayer = L.tileLayer.wms("{EMODNET_WMS_URL}", {{
        layers: "mean_atlas_land",
        format: "image/png",
        transparent: false,
        version: "1.3.0",
        maxZoom: 18,
        attribution: 'Bathymetry: <a href="https://emodnet.ec.europa.eu/en/bathymetry">EMODnet Bathymetry</a>'
      }});

      const gebcoLayer = L.tileLayer.wms("{GEBCO_WMS_URL}", {{
        layers: "GEBCO_LATEST",
        format: "image/png",
        transparent: false,
        version: "1.3.0",
        maxZoom: 18,
        attribution: 'Bathymetry: &copy; <a href="https://www.gebco.net/">GEBCO</a>'
      }});

      const openseamapLayer = L.tileLayer("{OPENSEAMAP_TILE_URL}", {{
        maxZoom: 18,
        opacity: 0.9,
        zIndex: 250,
        attribution: 'Map data: &copy; <a href="https://www.openseamap.org/">OpenSeaMap</a> contributors'
      }});

      const BASE_LAYERS = {{
        "Esri World Imagery": esriImageryLayer,
        "Esri Ocean Basemap": esriOceanLayer,
        "EMODnet Bathymetry": emodnetLayer,
        "GEBCO Bathymetry": gebcoLayer,
        "Esri World Street Map": esriStreetLayer
      }};

      function addScaleAndCoords(targetMap) {{
        L.control.scale({{ metric: true, imperial: false }}).addTo(targetMap);

        const CoordControl = L.Control.extend({{
          options: {{ position: "bottomleft" }},
          onAdd: function () {{
            const div = L.DomUtil.create("div", "coord-box");
            div.textContent = "Move cursor over map for coordinates";
            this._div = div;
            return div;
          }},
          update: function (latlng) {{
            if (!this._div) return;
            this._div.textContent =
              toDdm(latlng.lat, true) + " , " + toDdm(latlng.lng, false) +
              "  (" + latlng.lat.toFixed(5) + ", " + latlng.lng.toFixed(5) + ")";
          }}
        }});
        const coordControl = new CoordControl().addTo(targetMap);
        targetMap.on("mousemove", function (e) {{
          coordControl.update(e.latlng);
        }});
      }}

      function addBadgeMarker(latlng, group, badgeClass, labelText, width) {{
        const badgeWidth = width || Math.max(24, 12 + String(labelText).length * 7);
        const selector = "." + badgeClass.split(" ")[0];
        const icon = L.divIcon({{
          className: "svp-marker-icon",
          html: '<div class="' + badgeClass + '"></div>',
          iconSize: [badgeWidth, 24],
          iconAnchor: [badgeWidth / 2, 12],
          popupAnchor: [0, -12]
        }});
        const marker = L.marker(latlng, {{ icon: icon }}).addTo(group);
        function applyLabel() {{
          const el = marker.getElement();
          if (el) {{
            const badge = el.querySelector(selector);
            if (badge) badge.textContent = labelText;
          }}
        }}
        marker.on("add", applyLabel);
        applyLabel();
        return marker;
      }}"""


def _render_leaflet_map_shell(
    *,
    title: str,
    subtitle: str,
    toolbar_html: str,
    data_const_name: str,
    data_json: str,
    map_script_body: str,
) -> str:
    """Render the shared Leaflet HTML document shell with banner, offline guard, and base layers."""
    safe_title = _escape(title)
    safe_subtitle = _escape(subtitle)
    base_css = _base_map_css()
    base_layers_js = _base_map_layers_js()
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>{safe_title}</title>
  <link rel="stylesheet" href="{LEAFLET_CSS_URL}" integrity="{LEAFLET_CSS_INTEGRITY}" crossorigin="" />
  <style>
{base_css}
  </style>
</head>
<body>
  <div id="map"></div>
  <div class="map-banner" id="map-banner">
    <h1>{safe_title}</h1>
    <p>{safe_subtitle}</p>
    <div class="map-toolbar">
{toolbar_html}
    </div>
  </div>

  <script src="{LEAFLET_JS_URL}" integrity="{LEAFLET_JS_INTEGRITY}" crossorigin=""></script>
  <script>
    (function () {{
      const {data_const_name} = {data_json};

      if (typeof L === "undefined") {{
        document.getElementById("map").innerHTML =
          '<div class="offline-warning"><strong>Leaflet could not be loaded.</strong>' +
          '<p>Internet access is required to load Leaflet and map tiles from CDN.</p></div>';
        return;
      }}

{base_layers_js}

{map_script_body}
    }})();
  </script>
</body>
</html>
"""


def validate_map_coordinate(lat: float | None, lon: float | None) -> tuple[bool, str]:
    """Validate geographic coordinates for map plotting, rejecting null/invalid positions."""
    if lat is None or lon is None:
        return False, "missing coordinates"
    try:
        lat_f = float(lat)
        lon_f = float(lon)
    except (TypeError, ValueError):
        return False, "non-numeric coordinates"
    if not (math.isfinite(lat_f) and math.isfinite(lon_f)):
        return False, "non-finite coordinates"
    if abs(lat_f) > 90.0 or abs(lon_f) > 180.0:
        return False, f"out-of-range coordinates ({lat_f:.6f}, {lon_f:.6f})"
    if abs(lat_f) < _ZERO_COORD_EPS and abs(lon_f) < _ZERO_COORD_EPS:
        return False, "null (0.0, 0.0) position"
    return True, ""


def _parse_sort_key(profile: SvpProfile, index: int) -> tuple[int, str, int, str]:
    """Sort key ordering casts chronologically when timestamps exist, else by profile number/name."""
    stats = profile.stats
    svp_key = stats.svp_number if stats.svp_number is not None else index
    if stats.date:
        dt_text = f"{stats.date} {stats.time or '00:00'}"
        for fmt in (
            "%d/%m/%Y %H:%M",
            "%d/%m/%Y %H:%M:%S",
            "%Y-%m-%d %H:%M",
            "%Y-%m-%d %H:%M:%S",
        ):
            try:
                dt = datetime.strptime(dt_text, fmt)
                return (0, dt.isoformat(), svp_key, stats.filename)
            except ValueError:
                continue
    return (1, "", svp_key, stats.filename)


def _extract_sparkline_series(
    df: pd.DataFrame,
) -> tuple[np.ndarray, np.ndarray] | None:
    """Extract sorted, finite, decimated (depths, svs) arrays for the SVG sparkline."""
    if df.empty or "Depth" not in df.columns or "SV" not in df.columns:
        return None

    valid = df[["Depth", "SV"]].dropna()
    if valid.empty:
        return None

    # Sort by Depth ascending so upcasts render cleanly from surface to seabed
    valid = valid.sort_values("Depth", kind="mergesort")
    depths = valid["Depth"].to_numpy(dtype=float)
    svs = valid["SV"].to_numpy(dtype=float)

    finite_mask = np.isfinite(depths) & np.isfinite(svs)
    depths = depths[finite_mask]
    svs = svs[finite_mask]
    if len(depths) == 0:
        return None

    if len(depths) > _MAX_SPARKLINE_POINTS:
        idx = np.linspace(0, len(depths) - 1, _MAX_SPARKLINE_POINTS, dtype=int)
        depths = depths[idx]
        svs = svs[idx]

    return depths, svs


def _compute_sparkline_bounds(
    depths: np.ndarray,
    svs: np.ndarray,
) -> tuple[float, float, float, float]:
    """Compute (d_top, d_bot, sv_lo, sv_hi) plotting bounds for the SVG sparkline."""
    min_d = float(np.min(depths))
    max_d = float(np.max(depths))
    d_top = 0.0 if min_d >= 0.0 else min_d
    d_bot = max_d if max_d > d_top else d_top + 1.0

    min_sv = float(np.min(svs))
    max_sv = float(np.max(svs))
    if max_sv - min_sv < 0.2:
        sv_lo = min_sv - 0.5
        sv_hi = max_sv + 0.5
    else:
        margin = (max_sv - min_sv) * 0.08
        sv_lo = min_sv - margin
        sv_hi = max_sv + margin

    return d_top, d_bot, sv_lo, sv_hi


def build_svp_sparkline_svg(
    profile: SvpProfile,
    *,
    width: int = 276,
    height: int = 128,
) -> str:
    """Build a compact inline SVG mini-profile of Sound Velocity (m/s) vs Depth (m)."""
    series = _extract_sparkline_series(profile.data)
    if series is None:
        return ""
    depths, svs = series

    pad_l = 42.0
    pad_r = 12.0
    pad_t = 14.0
    pad_b = 26.0
    plot_w = max(10.0, width - pad_l - pad_r)
    plot_h = max(10.0, height - pad_t - pad_b)

    d_top, d_bot, sv_lo, sv_hi = _compute_sparkline_bounds(depths, svs)

    def _x(val: float) -> float:
        return pad_l + ((val - sv_lo) / (sv_hi - sv_lo)) * plot_w

    def _y(val: float) -> float:
        return pad_t + ((val - d_top) / (d_bot - d_top)) * plot_h

    coords = [
        f"{_x(float(s)):.1f},{_y(float(d)):.1f}"
        for s, d in zip(svs, depths, strict=True)
    ]
    mid_d = (d_top + d_bot) / 2.0
    mid_sv = (sv_lo + sv_hi) / 2.0

    if len(coords) == 1:
        cx, cy = coords[0].split(",")
        geom = f'<circle cx="{cx}" cy="{cy}" r="3" fill="{COLOR_SV}" />'
    else:
        geom = (
            f'<polyline fill="none" stroke="{COLOR_SV}" stroke-width="1.8" '
            f'stroke-linejoin="round" stroke-linecap="round" points="{" ".join(coords)}" />'
        )

    y_mid = _y(mid_d)
    x_mid = _x(mid_sv)
    return (
        f'<svg class="svp-sparkline" viewBox="0 0 {width} {height}" '
        f'width="{width}" height="{height}" role="img" '
        f'aria-label="Sound Velocity vs Depth mini profile">'
        f'<rect x="{pad_l:.1f}" y="{pad_t:.1f}" width="{plot_w:.1f}" height="{plot_h:.1f}" '
        f'fill="#f8fafc" stroke="#cbd5e1" stroke-width="0.8" />'
        f'<line x1="{pad_l:.1f}" y1="{y_mid:.1f}" x2="{pad_l + plot_w:.1f}" y2="{y_mid:.1f}" '
        f'stroke="#e2e8f0" stroke-width="0.8" stroke-dasharray="3,2" />'
        f'<line x1="{x_mid:.1f}" y1="{pad_t:.1f}" x2="{x_mid:.1f}" y2="{pad_t + plot_h:.1f}" '
        f'stroke="#e2e8f0" stroke-width="0.8" stroke-dasharray="3,2" />'
        f"{geom}"
        f'<text x="{pad_l - 4:.1f}" y="{pad_t + 3:.1f}" text-anchor="end" '
        f'font-size="9" fill="#475569">{d_top:.0f}m</text>'
        f'<text x="{pad_l - 4:.1f}" y="{y_mid + 3:.1f}" text-anchor="end" '
        f'font-size="9" fill="#475569">{mid_d:.0f}m</text>'
        f'<text x="{pad_l - 4:.1f}" y="{pad_t + plot_h + 3:.1f}" text-anchor="end" '
        f'font-size="9" fill="#475569">{d_bot:.0f}m</text>'
        f'<text x="{pad_l:.1f}" y="{height - 12:.1f}" text-anchor="start" '
        f'font-size="9" fill="#475569">{sv_lo:.1f}</text>'
        f'<text x="{pad_l + plot_w:.1f}" y="{height - 12:.1f}" text-anchor="end" '
        f'font-size="9" fill="#475569">{sv_hi:.1f}</text>'
        f'<text x="{pad_l + plot_w / 2:.1f}" y="{height - 2:.1f}" text-anchor="middle" '
        f'font-size="9" font-weight="600" fill="{COLOR_SV}">Sound Velocity (m/s)</text>'
        f"</svg>"
    )


def _escape(value: Any) -> str:
    return html.escape(str(value), quote=True)


def _format_nonzero_range(
    vmin: float | None,
    vmax: float | None,
    vmean: float | None,
    unit: str,
) -> str | None:
    if vmin is None or vmax is None or vmean is None:
        return None
    if not any(v != 0 for v in (vmin, vmax, vmean)):
        return None
    return f"{vmin:.2f} – {vmax:.2f} {unit} (mean {vmean:.2f})"


def _build_popup_rows(stats: SvpStats) -> list[tuple[str, str]]:
    rows: list[tuple[str, str]] = []
    if stats.date:
        dt_str = f"{stats.date} {stats.time} UTC" if stats.time else stats.date
        rows.append(("Date / Time", dt_str))
    if stats.lat is not None:
        rows.append(
            (
                "Latitude",
                f"{decimal_degrees_to_ddm(stats.lat, is_lat=True)} ({stats.lat:.6f}°)",
            )
        )
    if stats.lon is not None:
        rows.append(
            (
                "Longitude",
                f"{decimal_degrees_to_ddm(stats.lon, is_lat=False)} ({stats.lon:.6f}°)",
            )
        )
    if stats.vessel_name:
        rows.append(("Vessel", stats.vessel_name))
    if stats.project_name:
        rows.append(("Project", stats.project_name))
    if stats.client_name:
        rows.append(("Client", stats.client_name))
    if stats.probe_type:
        rows.append(("Probe", stats.probe_type))

    if stats.min_depth is not None and stats.max_depth is not None:
        rows.append(
            (
                "Depth",
                f"{stats.min_depth:.1f} – {stats.max_depth:.1f} m ({stats.count_samples} pts)",
            )
        )
    else:
        rows.append(("Samples", str(stats.count_samples)))

    if stats.mean_sv is not None:
        sv_parts = [f"mean {stats.mean_sv:.2f} m/s"]
        if stats.surface_sv is not None and stats.bottom_sv is not None:
            sv_parts.append(f"surf {stats.surface_sv:.1f} / bot {stats.bottom_sv:.1f}")
        rows.append(("Sound Vel.", " · ".join(sv_parts)))

    temp_str = _format_nonzero_range(
        stats.min_temp, stats.max_temp, stats.mean_temp, "°C"
    )
    if temp_str:
        rows.append(("Temperature", temp_str))

    sal_str = _format_nonzero_range(stats.min_sal, stats.max_sal, stats.mean_sal, "psu")
    if sal_str:
        rows.append(("Salinity", sal_str))

    return rows


def _render_popup_card(
    header_html: str,
    rows: list[tuple[str, str]],
    extra_html: str = "",
) -> str:
    """Render a Leaflet popup card with header HTML, key-value table, and optional footer."""
    row_html = "".join(
        f"<tr><th>{_escape(label)}</th><td>{_escape(val)}</td></tr>"
        for label, val in rows
    )
    return (
        f'<div class="svp-popup">'
        f'<div class="svp-popup-header">{header_html}</div>'
        f'<table class="svp-popup-table">{row_html}</table>'
        f"{extra_html}"
        f"</div>"
    )


def build_svp_marker_popup_html(
    profile: SvpProfile,
    *,
    individual_html: Path | None = None,
    individual_pdf: Path | None = None,
    individual_png: Path | None = None,
) -> str:
    """Build an HTML-escaped Leaflet popup card with metadata, mini SV chart, and cast links."""
    stats = profile.stats
    badge = (
        f'<span class="svp-badge">#{_escape(stats.svp_number)}</span> '
        if stats.svp_number is not None
        else ""
    )
    header_html = f"{badge}<strong>{_escape(stats.filename)}</strong>"

    sparkline = build_svp_sparkline_svg(profile)
    sparkline_block = (
        f'<div class="svp-popup-chart">{sparkline}</div>' if sparkline else ""
    )

    links: list[str] = []
    for label, path in (
        ("Interactive Plot", individual_html),
        ("Cast PDF", individual_pdf),
        ("Cast PNG", individual_png),
    ):
        if path is not None:
            href = _escape(quote(path.name))
            links.append(
                f'<a class="svp-popup-link" href="{href}" '
                f'target="_blank" rel="noopener noreferrer">{_escape(label)}</a>'
            )
    links_block = (
        f'<div class="svp-popup-links">{"".join(links)}</div>' if links else ""
    )

    return _render_popup_card(
        header_html,
        _build_popup_rows(stats),
        f"{sparkline_block}{links_block}",
    )


def _build_tooltip_text(stats: SvpStats) -> str:
    if stats.svp_number is not None:
        return f"#{stats.svp_number} — {stats.filename}"
    return stats.filename


def _render_svp_map_document(
    *,
    title: str,
    subtitle: str,
    markers_payload: list[dict[str, Any]],
) -> str:
    """Render the standalone Leaflet HTML document for SVP cast locations."""
    toolbar_html = (
        '      <button type="button" class="map-btn" id="btn-fit-bounds">Fit All Casts</button>\n'
        '      <select class="cast-select" id="cast-jump" aria-label="Jump to SVP cast">\n'
        '        <option value="">Jump to cast…</option>\n'
        "      </select>"
    )
    map_script_body = f"""      const map = L.map("map", {{
        center: [CASTS[0].lat, CASTS[0].lon],
        zoom: 10,
        layers: [esriImageryLayer, openseamapLayer]
      }});

      const markersGroup = L.layerGroup().addTo(map);
      const markerById = new Map();
      const latLngs = [];

      const jumpSelect = document.getElementById("cast-jump");

      CASTS.forEach(function (cast) {{
        const ll = [cast.lat, cast.lon];
        latLngs.push(ll);

        const marker = addBadgeMarker(ll, markersGroup, "svp-marker-badge", cast.label);
        marker.bindTooltip(cast.tooltip, {{
          direction: "top",
          offset: [0, -12]
        }});
        marker.bindPopup(cast.popup_html, {{
          maxWidth: 340,
          minWidth: 270
        }});

        markerById.set(String(cast.id), marker);

        const opt = document.createElement("option");
        opt.value = String(cast.id);
        opt.textContent = "#" + cast.label + " — " + cast.filename;
        jumpSelect.appendChild(opt);
      }});

      const overlays = {{
        "OpenSeaMap Seamarks": openseamapLayer,
        "SVP Cast Locations": markersGroup
      }};

      if (latLngs.length >= 2) {{
        const trackLayer = L.polyline(latLngs, {{
          color: "{COLOR_SV}",
          weight: 2,
          opacity: 0.55,
          dashArray: "6, 6"
        }}).addTo(map);
        overlays["Cast Sequence Track"] = trackLayer;
      }}

      L.control.layers(BASE_LAYERS, overlays, {{ collapsed: false }}).addTo(map);
      addScaleAndCoords(map);

      function fitAllCasts() {{
        if (latLngs.length === 1) {{
          map.setView(latLngs[0], 11);
        }} else {{
          const bounds = L.latLngBounds(latLngs);
          if (bounds.isValid()) {{
            map.fitBounds(bounds, {{ padding: [50, 50], maxZoom: 13 }});
          }}
        }}
      }}

      fitAllCasts();

      document.getElementById("btn-fit-bounds").addEventListener("click", fitAllCasts);
      jumpSelect.addEventListener("change", function () {{
        const marker = markerById.get(jumpSelect.value);
        if (marker) {{
          map.setView(marker.getLatLng(), Math.max(map.getZoom(), 11));
          marker.openPopup();
        }}
      }});"""
    return _render_leaflet_map_shell(
        title=title,
        subtitle=subtitle,
        toolbar_html=toolbar_html,
        data_const_name="CASTS",
        data_json=_safe_json_for_script(markers_payload),
        map_script_body=map_script_body,
    )


def make_svp_map_html(
    profiles: list[SvpProfile],
    *,
    title: str = "SVP Cast Locations",
    vessel: str = "",
    project_name: str = "",
    client_name: str = "",
    individual_html_by_stem: dict[str, Path] | None = None,
    individual_pdf_by_stem: dict[str, Path] | None = None,
    individual_png_by_stem: dict[str, Path] | None = None,
    log: LogCallback | None = None,
) -> tuple[str | None, int, int]:
    """Build a standalone Leaflet + OpenSeaMap HTML document for SVP cast locations.

    Returns:
        Tuple of ``(html_content_or_None, plotted_count, skipped_count)``.
        Returns ``None`` as the first element when no profiles have valid coordinates.
    """
    html_map = individual_html_by_stem or {}
    pdf_map = individual_pdf_by_stem or {}
    png_map = individual_png_by_stem or {}

    valid_entries: list[tuple[int, SvpProfile, float, float]] = []
    skipped_count = 0

    for orig_idx, profile in enumerate(profiles):
        ok, reason = validate_map_coordinate(profile.stats.lat, profile.stats.lon)
        if not ok:
            skipped_count += 1
            emit_log(
                log,
                "warning",
                f"Map: skipping {profile.stats.filename} ({reason}).",
            )
            continue
        assert profile.stats.lat is not None and profile.stats.lon is not None
        valid_entries.append(
            (orig_idx, profile, float(profile.stats.lat), float(profile.stats.lon))
        )

    if not valid_entries:
        emit_log(
            log,
            "warning",
            "Map: no SVP profiles have valid non-null coordinates; skipping map HTML output.",
        )
        return None, 0, skipped_count

    valid_entries.sort(key=lambda item: _parse_sort_key(item[1], item[0]))

    markers_payload: list[dict[str, Any]] = []
    for idx, (_orig_idx, profile, lat, lon) in enumerate(valid_entries, start=1):
        source_key = str(profile.source_path)
        stem = profile.source_path.stem
        stats = profile.stats
        marker_label = (
            str(stats.svp_number) if stats.svp_number is not None else str(idx)
        )
        popup_html = build_svp_marker_popup_html(
            profile,
            individual_html=html_map.get(source_key, html_map.get(stem)),
            individual_pdf=pdf_map.get(source_key, pdf_map.get(stem)),
            individual_png=png_map.get(source_key, png_map.get(stem)),
        )
        markers_payload.append(
            {
                "id": idx,
                "label": marker_label,
                "filename": stats.filename,
                "tooltip": _escape(_build_tooltip_text(stats)),
                "lat": lat,
                "lon": lon,
                "date": stats.date or "",
                "time": stats.time or "",
                "max_depth": round(stats.max_depth, 1)
                if stats.max_depth is not None
                else None,
                "popup_html": popup_html,
            }
        )

    subtitle_parts: list[str] = []
    if vessel:
        subtitle_parts.append(f"Vessel: {vessel}")
    if project_name:
        subtitle_parts.append(f"Project: {project_name}")
    if client_name:
        subtitle_parts.append(f"Client: {client_name}")
    cast_summary = f"{len(markers_payload)} cast(s) plotted"
    if skipped_count:
        cast_summary += f" ({skipped_count} skipped — null/missing coords)"
    subtitle_parts.append(cast_summary)
    subtitle_text = " · ".join(subtitle_parts)

    html_doc = _render_svp_map_document(
        title=title,
        subtitle=subtitle_text,
        markers_payload=markers_payload,
    )
    return html_doc, len(markers_payload), skipped_count


def write_svp_map_html(
    profiles: list[SvpProfile],
    output_path: Path,
    *,
    title: str = "SVP Cast Locations",
    vessel: str = "",
    project_name: str = "",
    client_name: str = "",
    individual_html_by_stem: dict[str, Path] | None = None,
    individual_pdf_by_stem: dict[str, Path] | None = None,
    individual_png_by_stem: dict[str, Path] | None = None,
    log: LogCallback | None = None,
) -> Path | None:
    """Write a Leaflet + OpenSeaMap HTML file for SVP cast locations, or None if no valid coords."""
    html_doc, plotted, _skipped = make_svp_map_html(
        profiles,
        title=title,
        vessel=vessel,
        project_name=project_name,
        client_name=client_name,
        individual_html_by_stem=individual_html_by_stem,
        individual_pdf_by_stem=individual_pdf_by_stem,
        individual_png_by_stem=individual_png_by_stem,
        log=log,
    )
    if html_doc is None or plotted == 0:
        return None

    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(html_doc, encoding="utf-8")
    return output_path


def _haversine_km(lats: np.ndarray, lons: np.ndarray) -> float:
    """Compute cumulative great-circle distance in km along an ordered coordinate sequence."""
    if len(lats) < 2:
        return 0.0
    lat1 = np.deg2rad(lats[:-1])
    lat2 = np.deg2rad(lats[1:])
    dlat = lat2 - lat1
    dlon = np.deg2rad(lons[1:] - lons[:-1])
    a = np.sin(dlat / 2.0) ** 2 + np.cos(lat1) * np.cos(lat2) * np.sin(dlon / 2.0) ** 2
    c = 2.0 * np.arcsin(np.minimum(1.0, np.sqrt(a)))
    return float(np.sum(_EARTH_RADIUS_KM * c))


def _build_track_point_popup_html(
    heading_label: str,
    dt_str: str,
    lat: float,
    lon: float,
    *,
    easting: float | None = None,
    northing: float | None = None,
    sog_mps: float | None = None,
    cog_deg: float | None = None,
) -> str:
    rows: list[tuple[str, str]] = [
        ("Time (UTC)", dt_str),
        ("Latitude", f"{decimal_degrees_to_ddm(lat, is_lat=True)} ({lat:.6f}°)"),
        ("Longitude", f"{decimal_degrees_to_ddm(lon, is_lat=False)} ({lon:.6f}°)"),
    ]
    if easting is not None and northing is not None:
        if math.isfinite(easting) and math.isfinite(northing):
            rows.append(("UTM (E / N)", f"{easting:.2f} m / {northing:.2f} m"))
    if sog_mps is not None and math.isfinite(sog_mps):
        sog_kn = sog_mps * _MPS_TO_KNOTS
        rows.append(("Speed (SOG)", f"{sog_kn:.2f} kn ({sog_mps:.2f} m/s)"))
    if cog_deg is not None and math.isfinite(cog_deg):
        rows.append(("Course (COG)", f"{cog_deg:.1f}°"))

    return _render_popup_card(f"<strong>{_escape(heading_label)}</strong>", rows)


def _valid_coords_mask(lats: np.ndarray, lons: np.ndarray) -> np.ndarray:
    """Return a boolean mask of finite, in-range, non-null geographic coordinates."""
    return np.asarray(
        np.isfinite(lats)
        & np.isfinite(lons)
        & (np.abs(lats) <= 90.0)
        & (np.abs(lons) <= 180.0)
        & ~((np.abs(lats) < _ZERO_COORD_EPS) & (np.abs(lons) < _ZERO_COORD_EPS)),
        dtype=bool,
    )


def _extract_valid_track_df(
    series: KmallSensorSeries,
    *,
    log: LogCallback | None = None,
) -> pd.DataFrame:
    """Filter a KMALL position DataFrame to valid, non-null geographic coordinates."""
    df = series.data
    if df.empty or "Lat" not in df.columns or "Lon" not in df.columns:
        return pd.DataFrame()

    lats = pd.to_numeric(df["Lat"], errors="coerce").to_numpy(dtype=float)
    lons = pd.to_numeric(df["Lon"], errors="coerce").to_numpy(dtype=float)
    valid_mask = _valid_coords_mask(lats, lons)
    dropped = int(len(df) - np.sum(valid_mask))
    if dropped > 0:
        emit_log(
            log,
            "warning",
            f"Track map: skipped {dropped} null/invalid position epoch(s) in {series.label}.",
        )
    if not np.any(valid_mask):
        return pd.DataFrame()

    out = df.loc[valid_mask].copy()
    if "Datetime" in out.columns:
        out["Datetime"] = pd.to_datetime(out["Datetime"], errors="coerce")
        out = out.dropna(subset=["Datetime"]).sort_values("Datetime", kind="mergesort")
    return out.reset_index(drop=True)


def _split_and_decimate_segments(
    df: pd.DataFrame,
    *,
    max_points: int = _DEFAULT_MAX_TRACK_POINTS,
    gap_break_sec: float = _DEFAULT_GAP_BREAK_SEC,
) -> tuple[list[list[list[float]]], float, int]:
    """Split track at time gaps, compute cumulative distance (km), and decimate vertices."""
    lats = df["Lat"].to_numpy(dtype=float)
    lons = df["Lon"].to_numpy(dtype=float)
    n = len(df)
    if n == 0:
        return [], 0.0, 0

    split_indices: list[int] = [0]
    if "Datetime" in df.columns and n > 1:
        dt_sec = df["Datetime"].diff().dt.total_seconds().iloc[1:].to_numpy(dtype=float)
        gap_locs = np.where(dt_sec > gap_break_sec)[0] + 1
        split_indices.extend(int(i) for i in gap_locs)
    split_indices.append(n)

    raw_slices = [
        (split_indices[i], split_indices[i + 1])
        for i in range(len(split_indices) - 1)
        if split_indices[i + 1] > split_indices[i]
    ]

    total_km = 0.0
    for start, end in raw_slices:
        total_km += _haversine_km(lats[start:end], lons[start:end])

    stride = max(1, math.ceil(n / max(100, max_points)))
    segments: list[list[list[float]]] = []
    plotted_vertices = 0
    for start, end in raw_slices:
        idxs = list(range(start, end, stride))
        if idxs[-1] != end - 1:
            idxs.append(end - 1)
        seg_coords = [
            [round(float(lats[i]), 6), round(float(lons[i]), 6)] for i in idxs
        ]
        segments.append(seg_coords)
        plotted_vertices += len(seg_coords)

    return segments, total_km, plotted_vertices


def _extract_valid_coverage_df(
    series: KmallCoverageSeries,
    *,
    log: LogCallback | None = None,
) -> pd.DataFrame:
    """Filter a KMALL `#MRZ` coverage DataFrame to valid, non-null outer beam coordinates."""
    df = series.data
    req_cols = {"PortLat", "PortLon", "StbdLat", "StbdLon"}
    if df.empty or not req_cols.issubset(df.columns):
        return pd.DataFrame()

    p_lat = pd.to_numeric(df["PortLat"], errors="coerce").to_numpy(dtype=float)
    p_lon = pd.to_numeric(df["PortLon"], errors="coerce").to_numpy(dtype=float)
    s_lat = pd.to_numeric(df["StbdLat"], errors="coerce").to_numpy(dtype=float)
    s_lon = pd.to_numeric(df["StbdLon"], errors="coerce").to_numpy(dtype=float)

    valid_mask = _valid_coords_mask(p_lat, p_lon) & _valid_coords_mask(s_lat, s_lon)
    dropped = int(len(df) - np.sum(valid_mask))
    if dropped > 0:
        emit_log(
            log,
            "warning",
            f"Track map: skipped {dropped} null/invalid coverage swath(s) in {series.label}.",
        )
    if not np.any(valid_mask):
        return pd.DataFrame()

    out = df.loc[valid_mask].copy()
    if "Datetime" in out.columns:
        out["Datetime"] = pd.to_datetime(out["Datetime"], errors="coerce")
        sort_cols = [
            col for col in ("Datetime", "PingCnt", "SwathPos") if col in out.columns
        ]
        out = out.dropna(subset=["Datetime"]).sort_values(sort_cols, kind="mergesort")
    return out.reset_index(drop=True)


def _rolling_median_1d(values: np.ndarray, window: int) -> np.ndarray:
    """Apply centered rolling median smoothing to a 1D float array."""
    if window < 3 or len(values) < window:
        return values
    return (
        pd.Series(values)
        .rolling(window=window, center=True, min_periods=1)
        .median()
        .to_numpy(dtype=np.float64)
    )


def _downsample_coverage_slice(
    p_lats: np.ndarray,
    p_lons: np.ndarray,
    s_lats: np.ndarray,
    s_lons: np.ndarray,
    max_pts: int,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Reduce a continuous coverage slice via block medians, preserving exact endpoints."""
    n = len(p_lats)
    if n <= max_pts or max_pts < 3:
        return p_lats, p_lons, s_lats, s_lons

    n_inner = max_pts - 2
    inner_bins = np.array_split(np.arange(1, n - 1), n_inner)
    out_p_lat = np.empty(max_pts, dtype=np.float64)
    out_p_lon = np.empty(max_pts, dtype=np.float64)
    out_s_lat = np.empty(max_pts, dtype=np.float64)
    out_s_lon = np.empty(max_pts, dtype=np.float64)

    out_p_lat[0], out_p_lon[0] = p_lats[0], p_lons[0]
    out_s_lat[0], out_s_lon[0] = s_lats[0], s_lons[0]
    out_p_lat[-1], out_p_lon[-1] = p_lats[-1], p_lons[-1]
    out_s_lat[-1], out_s_lon[-1] = s_lats[-1], s_lons[-1]

    for k, bin_idx in enumerate(inner_bins, start=1):
        out_p_lat[k] = float(np.median(p_lats[bin_idx]))
        out_p_lon[k] = float(np.median(p_lons[bin_idx]))
        out_s_lat[k] = float(np.median(s_lats[bin_idx]))
        out_s_lon[k] = float(np.median(s_lons[bin_idx]))

    return out_p_lat, out_p_lon, out_s_lat, out_s_lon


def _split_and_decimate_coverage_segments(
    df: pd.DataFrame,
    *,
    max_points: int = _DEFAULT_MAX_COVERAGE_POINTS,
    gap_break_sec: float = _DEFAULT_GAP_BREAK_SEC,
    smooth_window: int = _DEFAULT_COVERAGE_SMOOTH_WINDOW,
    max_jump_m: float = _DEFAULT_COVERAGE_MAX_JUMP_M,
) -> tuple[list[dict[str, Any]], int]:
    """Split coverage swaths at time/spatial gaps, smooth outer edges, and decimate cleanly."""
    p_lats = df["PortLat"].to_numpy(dtype=float)
    p_lons = df["PortLon"].to_numpy(dtype=float)
    s_lats = df["StbdLat"].to_numpy(dtype=float)
    s_lons = df["StbdLon"].to_numpy(dtype=float)
    n = len(df)
    if n == 0:
        return [], 0

    split_set: set[int] = {0, n}
    if "Datetime" in df.columns and n > 1:
        dt_sec = df["Datetime"].diff().dt.total_seconds().iloc[1:].to_numpy(dtype=float)
        gap_locs = np.where(dt_sec > gap_break_sec)[0] + 1
        split_set.update(int(i) for i in gap_locs)
    if n > 1 and max_jump_m > 0.0:
        mid_lats = 0.5 * (p_lats + s_lats)
        mid_lons = 0.5 * (p_lons + s_lons)
        dlat_m = np.diff(mid_lats) * _METERS_PER_DEG_LAT
        cos_lat = np.cos(np.deg2rad(0.5 * (mid_lats[:-1] + mid_lats[1:])))
        dlon_m = np.diff(mid_lons) * _METERS_PER_DEG_LAT * cos_lat
        step_m = np.hypot(dlat_m, dlon_m)
        jump_locs = np.where(step_m > max_jump_m)[0] + 1
        split_set.update(int(i) for i in jump_locs)

    split_indices = sorted(split_set)
    raw_slices = [
        (split_indices[i], split_indices[i + 1])
        for i in range(len(split_indices) - 1)
        if split_indices[i + 1] > split_indices[i]
    ]

    budget = max(100, int(max_points))
    segments: list[dict[str, Any]] = []
    plotted_pings = 0
    for start, end in raw_slices:
        seg_len = end - start
        sp_lat = _rolling_median_1d(p_lats[start:end], smooth_window)
        sp_lon = _rolling_median_1d(p_lons[start:end], smooth_window)
        ss_lat = _rolling_median_1d(s_lats[start:end], smooth_window)
        ss_lon = _rolling_median_1d(s_lons[start:end], smooth_window)

        if n > budget and seg_len > 3:
            seg_budget = max(3, int(round(budget * (seg_len / n))))
            sp_lat, sp_lon, ss_lat, ss_lon = _downsample_coverage_slice(
                sp_lat, sp_lon, ss_lat, ss_lon, seg_budget
            )

        port_coords = [
            [round(float(lat), 6), round(float(lon), 6)]
            for lat, lon in zip(sp_lat, sp_lon, strict=True)
        ]
        stbd_coords = [
            [round(float(lat), 6), round(float(lon), 6)]
            for lat, lon in zip(ss_lat, ss_lon, strict=True)
        ]
        polygon = (
            port_coords + list(reversed(stbd_coords)) if len(port_coords) >= 2 else []
        )
        segments.append(
            {
                "port": port_coords,
                "stbd": stbd_coords,
                "polygon": polygon,
            }
        )
        plotted_pings += len(port_coords)

    return segments, plotted_pings


def _row_float(row: pd.Series, col: str) -> float | None:
    """Return a finite float from ``row[col]``, or ``None`` if absent or non-finite."""
    if col not in row.index:
        return None
    val = row[col]
    try:
        fval = float(val)
        return fval if math.isfinite(fval) else None
    except (TypeError, ValueError):
        return None


def _build_primary_track_markers(
    valid_df: pd.DataFrame,
    start_str: str,
    end_str: str,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Build start/end endpoint and intermediate waypoint marker payloads for the primary track."""
    endpoints_payload: list[dict[str, Any]] = []
    waypoints_payload: list[dict[str, Any]] = []

    first_row = valid_df.iloc[0]
    last_row = valid_df.iloc[-1]
    endpoints_payload.append(
        {
            "kind": "start",
            "badge": "S",
            "lat": float(first_row["Lat"]),
            "lon": float(first_row["Lon"]),
            "tooltip": _escape(f"Track Start — {start_str}"),
            "popup_html": _build_track_point_popup_html(
                "Track Start",
                start_str,
                float(first_row["Lat"]),
                float(first_row["Lon"]),
                easting=_row_float(first_row, "Easting"),
                northing=_row_float(first_row, "Northing"),
                sog_mps=_row_float(first_row, "SOG"),
                cog_deg=_row_float(first_row, "COG"),
            ),
        }
    )
    if len(valid_df) > 1:
        endpoints_payload.append(
            {
                "kind": "end",
                "badge": "E",
                "lat": float(last_row["Lat"]),
                "lon": float(last_row["Lon"]),
                "tooltip": _escape(f"Track End — {end_str}"),
                "popup_html": _build_track_point_popup_html(
                    "Track End",
                    end_str,
                    float(last_row["Lat"]),
                    float(last_row["Lon"]),
                    easting=_row_float(last_row, "Easting"),
                    northing=_row_float(last_row, "Northing"),
                    sog_mps=_row_float(last_row, "SOG"),
                    cog_deg=_row_float(last_row, "COG"),
                ),
            }
        )

    # Up to 10 evenly spaced intermediate timestamp markers along the primary track
    if "Datetime" in valid_df.columns and len(valid_df) >= 6:
        n_marks = min(10, max(2, len(valid_df) // 60))
        wp_indices = np.linspace(1, len(valid_df) - 2, n_marks, dtype=int)
        seen_wp: set[int] = set()
        for wi in wp_indices:
            idx_int = int(wi)
            if idx_int in seen_wp:
                continue
            seen_wp.add(idx_int)
            row = valid_df.iloc[idx_int]
            if pd.isna(row["Datetime"]):
                continue
            ts_full = pd.Timestamp(row["Datetime"]).strftime("%Y-%m-%d %H:%M:%S UTC")
            ts_short = pd.Timestamp(row["Datetime"]).strftime("%H:%M:%S UTC")
            waypoints_payload.append(
                {
                    "lat": float(row["Lat"]),
                    "lon": float(row["Lon"]),
                    "tooltip": _escape(ts_short),
                    "popup_html": _build_track_point_popup_html(
                        f"Track Point ({ts_short})",
                        ts_full,
                        float(row["Lat"]),
                        float(row["Lon"]),
                        easting=_row_float(row, "Easting"),
                        northing=_row_float(row, "Northing"),
                        sog_mps=_row_float(row, "SOG"),
                        cog_deg=_row_float(row, "COG"),
                    ),
                }
            )

    return endpoints_payload, waypoints_payload


def _build_kmall_tracks_payload(
    position_series: dict[int, KmallSensorSeries],
    *,
    max_points_per_track: int,
    gap_break_sec: float,
    log: LogCallback | None = None,
) -> tuple[
    list[dict[str, Any]],
    list[dict[str, Any]],
    list[dict[str, Any]],
    float | None,
    int,
]:
    """Build KMALL position track, endpoint, and waypoint JSON payloads."""
    ordered_series = sorted(
        position_series.values(),
        key=lambda s: (0 if s.is_active else 1, s.sensor_id),
    )

    tracks_payload: list[dict[str, Any]] = []
    endpoints_payload: list[dict[str, Any]] = []
    waypoints_payload: list[dict[str, Any]] = []
    primary_summary_dist_km: float | None = None
    primary_summary_epochs = 0

    for track_idx, series in enumerate(ordered_series):
        valid_df = _extract_valid_track_df(series, log=log)
        if valid_df.empty:
            continue

        segments, dist_km, plotted_pts = _split_and_decimate_segments(
            valid_df,
            max_points=max_points_per_track,
            gap_break_sec=gap_break_sec,
        )
        if not segments:
            continue

        role_label = "Primary (Active)" if series.is_active else "Secondary (Passive)"
        layer_name = f"{series.label} — {role_label}"
        color = _TRACK_COLORS[track_idx % len(_TRACK_COLORS)]
        is_primary_track = len(tracks_payload) == 0

        has_dt = "Datetime" in valid_df.columns and bool(
            valid_df["Datetime"].notna().any()
        )
        if has_dt:
            dt_valid = valid_df["Datetime"].dropna()
            start_dt = dt_valid.iloc[0]
            end_dt = dt_valid.iloc[-1]
            start_str = pd.Timestamp(start_dt).strftime("%Y-%m-%d %H:%M:%S UTC")
            end_str = pd.Timestamp(end_dt).strftime("%Y-%m-%d %H:%M:%S UTC")
            duration_sec: float | None = max(
                0.0,
                (pd.Timestamp(end_dt) - pd.Timestamp(start_dt)).total_seconds(),
            )
        else:
            start_str = "N/A"
            end_str = "N/A"
            duration_sec = None
        dist_nm = dist_km / _KM_PER_NM

        sog_str: str | None = None
        if "SOG" in valid_df.columns:
            sog_vals = pd.to_numeric(valid_df["SOG"], errors="coerce").dropna()
            sog_vals = sog_vals[np.isfinite(sog_vals) & (sog_vals >= 0.0)]
            if not sog_vals.empty:
                mean_kn = float(sog_vals.mean()) * _MPS_TO_KNOTS
                max_kn = float(sog_vals.max()) * _MPS_TO_KNOTS
                sog_str = f"mean {mean_kn:.2f} kn / max {max_kn:.2f} kn"

        popup_rows: list[tuple[str, str]] = [
            ("Sensor", f"{series.label} (ID {series.sensor_id})"),
            ("Role", role_label),
        ]
        if duration_sec is not None:
            popup_rows.extend(
                [
                    ("Start", start_str),
                    ("End", end_str),
                    ("Duration", format_duration_seconds(duration_sec)),
                ]
            )
        popup_rows.extend(
            [
                ("Track Length", f"{dist_km:.2f} km ({dist_nm:.2f} NM)"),
                ("Segments", str(len(segments))),
                ("Epochs", f"{len(valid_df):,} ({plotted_pts:,} plotted)"),
            ]
        )
        if sog_str:
            popup_rows.append(("Speed (SOG)", sog_str))

        popup_html = _render_popup_card(
            f"<strong>{_escape(layer_name)}</strong>",
            popup_rows,
        )

        tracks_payload.append(
            {
                "name": _escape(layer_name),
                "color": color,
                "weight": 3.2 if is_primary_track else 2.4,
                "dash_array": None if is_primary_track else "7, 5",
                "visible_by_default": is_primary_track,
                "segments": segments,
                "popup_html": popup_html,
            }
        )

        if is_primary_track:
            primary_summary_dist_km = dist_km
            primary_summary_epochs = len(valid_df)
            endpoints_payload, waypoints_payload = _build_primary_track_markers(
                valid_df, start_str, end_str
            )

    return (
        tracks_payload,
        endpoints_payload,
        waypoints_payload,
        primary_summary_dist_km,
        primary_summary_epochs,
    )


def _build_kmall_coverages_payload(
    coverage_series: dict[int, KmallCoverageSeries] | None,
    *,
    max_points_per_coverage: int,
    gap_break_sec: float,
    log: LogCallback | None = None,
) -> list[dict[str, Any]]:
    """Build KMALL MBES coverage overlay JSON payloads."""
    if not coverage_series:
        return []

    from fgmg_survey_toolkit.core.readers.kmall import (
        KmallCoverageSeries as _KmallCoverageSeries,
    )
    from fgmg_survey_toolkit.core.readers.kmall import (
        build_combined_coverage_series,
        compute_kmall_coverage_stats,
    )

    ordered_cov = sorted(coverage_series.values(), key=lambda c: c.rx_id)
    combined_cov = build_combined_coverage_series(coverage_series)
    cov_entries: list[tuple[KmallCoverageSeries, bool]] = []
    if combined_cov is not None:
        cov_entries.append((combined_cov, True))
        cov_entries.extend((cov, False) for cov in ordered_cov)
    else:
        cov_entries.extend((cov, True) for cov in ordered_cov)

    coverages_payload: list[dict[str, Any]] = []
    for cov_idx, (cov, visible_default) in enumerate(cov_entries):
        valid_cov_df = _extract_valid_coverage_df(cov, log=log)
        if valid_cov_df.empty:
            continue
        cov_segments, cov_plotted_pts = _split_and_decimate_coverage_segments(
            valid_cov_df,
            max_points=max_points_per_coverage,
            gap_break_sec=gap_break_sec,
        )
        if not cov_segments:
            continue
        cov_color = _COVERAGE_COLORS[cov_idx % len(_COVERAGE_COLORS)]
        cov_layer_name = f"MBES Coverage — {cov.label}"
        cov_stats = compute_kmall_coverage_stats(
            _KmallCoverageSeries(
                rx_id=cov.rx_id,
                label=cov.label,
                data=valid_cov_df,
                serial_number=cov.serial_number,
            )
        )
        if cov.rx_id < 0:
            rx_desc = cov.label
        else:
            sn_suffix = f", S/N {cov.serial_number}" if cov.serial_number else ""
            rx_desc = f"{cov.label} (ID {cov.rx_id}{sn_suffix})"
        cov_rows: list[tuple[str, str]] = [
            ("RX Transducer", rx_desc),
            (
                "Ping Cycles",
                f"{len(valid_cov_df):,} ({cov_plotted_pts:,} plotted)",
            ),
            ("Segments", str(len(cov_segments))),
        ]
        if cov_stats is not None:
            cov_rows.extend(
                [
                    (
                        "Swath Width",
                        f"median {cov_stats.median_width_m:.1f} m · "
                        f"mean {cov_stats.mean_width_m:.1f} m "
                        f"(P5–P95: {cov_stats.p05_width_m:.1f} – {cov_stats.p95_width_m:.1f} m)",
                    ),
                    (
                        "Port Extent (re RP)",
                        f"mean {cov_stats.mean_port_reach_m:.1f} m "
                        f"(max {cov_stats.max_port_reach_m:.1f} m)",
                    ),
                    (
                        "Stbd Extent (re RP)",
                        f"mean {cov_stats.mean_stbd_reach_m:.1f} m "
                        f"(max {cov_stats.max_stbd_reach_m:.1f} m)",
                    ),
                    (
                        "Water Depth",
                        f"median {cov_stats.median_depth_m:.1f} m · "
                        f"mean {cov_stats.mean_depth_m:.1f} m "
                        f"({cov_stats.min_depth_m:.1f} – {cov_stats.max_depth_m:.1f} m)",
                    ),
                ]
            )
            if cov_stats.coverage_ratio is not None:
                cov_rows.append(
                    ("Coverage Ratio", f"{cov_stats.coverage_ratio:.2f} × depth")
                )
        if "Datetime" in valid_cov_df.columns and not valid_cov_df.empty:
            c_start = pd.Timestamp(valid_cov_df["Datetime"].iloc[0]).strftime(
                "%Y-%m-%d %H:%M:%S UTC"
            )
            c_end = pd.Timestamp(valid_cov_df["Datetime"].iloc[-1]).strftime(
                "%Y-%m-%d %H:%M:%S UTC"
            )
            cov_rows.append(("Start", c_start))
            cov_rows.append(("End", c_end))

        cov_popup_html = _render_popup_card(
            f'<span class="cov-swatch" style="background:{cov_color};"></span>'
            f"<strong>{_escape(cov_layer_name)}</strong>",
            cov_rows,
        )
        coverages_payload.append(
            {
                "rx_id": cov.rx_id,
                "label": cov.label,
                "name": _escape(cov_layer_name),
                "color": cov_color,
                "visible_by_default": visible_default,
                "port_tooltip": _escape(f"{cov.label} — Port Limit"),
                "stbd_tooltip": _escape(f"{cov.label} — Starboard Limit"),
                "segments": cov_segments,
                "popup_html": cov_popup_html,
            }
        )

    return coverages_payload


def _build_kmall_svp_markers_payload(
    svp_casts: list[KmallSvpCast] | None,
    *,
    log: LogCallback | None = None,
) -> list[dict[str, Any]]:
    """Build KMALL embedded #SVP cast marker JSON payloads."""
    svp_markers_payload: list[dict[str, Any]] = []
    for cast_idx, cast in enumerate(svp_casts or [], start=1):
        ok, reason = validate_map_coordinate(cast.lat, cast.lon)
        if not ok:
            emit_log(
                log,
                "warning",
                f"Track map: skipping KMALL #SVP cast #{cast_idx} ({reason}).",
            )
            continue
        assert cast.lat is not None and cast.lon is not None
        date_str = (
            cast.timestamp_utc.strftime("%d/%m/%Y") if cast.timestamp_utc else None
        )
        time_str = cast.timestamp_utc.strftime("%H:%M") if cast.timestamp_utc else None
        probe_label = f"KMALL ({cast.sensor_format})" if cast.sensor_format else "KMALL"
        stats = compute_svp_stats(
            cast.data,
            filename=f"{cast_idx:03d}_{cast.source_path.stem}.asvp",
            date_str=date_str,
            time_str=time_str,
            lat=cast.lat,
            lon=cast.lon,
            probe_type=probe_label,
        )
        profile = SvpProfile(source_path=cast.source_path, data=cast.data, stats=stats)
        svp_markers_payload.append(
            {
                "label": str(cast_idx),
                "lat": float(cast.lat),
                "lon": float(cast.lon),
                "tooltip": _escape(f"SVP #{cast_idx} — {stats.filename}"),
                "popup_html": build_svp_marker_popup_html(profile),
            }
        )
    return svp_markers_payload


def _render_kmall_track_map_document(
    *,
    title: str,
    subtitle: str,
    tracks_payload: list[dict[str, Any]],
    coverages_payload: list[dict[str, Any]],
    endpoints_payload: list[dict[str, Any]],
    waypoints_payload: list[dict[str, Any]],
    svp_markers_payload: list[dict[str, Any]],
) -> str:
    """Render the standalone Leaflet HTML document for KMALL tracks, coverage, and SVPs."""
    payload_json = _safe_json_for_script(
        {
            "tracks": tracks_payload,
            "coverages": coverages_payload,
            "endpoints": endpoints_payload,
            "waypoints": waypoints_payload,
            "svp_casts": svp_markers_payload,
        }
    )
    fit_btn_label = "Fit Track" if tracks_payload else "Fit Coverage"
    toolbar_html = (
        f'      <button type="button" class="map-btn" id="btn-fit-track">{fit_btn_label}</button>\n'
        '      <button type="button" class="map-btn" id="btn-go-start">Start</button>\n'
        '      <button type="button" class="map-btn" id="btn-go-end">End</button>'
    )
    map_script_body = f"""      const firstPt =
        DATA.tracks.length > 0
          ? DATA.tracks[0].segments[0][0]
          : DATA.coverages[0].segments[0].port[0];
      const canvasRenderer = L.canvas({{ padding: 0.5 }});
      const map = L.map("map", {{
        center: firstPt,
        zoom: 12,
        preferCanvas: true,
        layers: [esriImageryLayer, openseamapLayer]
      }});

      const overlays = {{
        "OpenSeaMap Seamarks": openseamapLayer
      }};
      const allBounds = L.latLngBounds([]);

      (DATA.coverages || []).forEach(function (cov) {{
        const covGroup = L.layerGroup();
        cov.segments.forEach(function (seg) {{
          if (seg.polygon && seg.polygon.length >= 4) {{
            const fillPoly = L.polygon(seg.polygon, {{
              renderer: canvasRenderer,
              color: cov.color,
              fillColor: cov.color,
              fillOpacity: 0.16,
              stroke: false,
              interactive: true
            }});
            fillPoly.bindPopup(cov.popup_html, {{ maxWidth: 350, minWidth: 270 }});
            fillPoly.addTo(covGroup);
          }}
          if (seg.port.length >= 2) {{
            const portLine = L.polyline(seg.port, {{
              renderer: canvasRenderer,
              color: cov.color,
              weight: 2.0,
              opacity: 0.92
            }});
            portLine.bindTooltip(cov.port_tooltip, {{ sticky: true }});
            portLine.bindPopup(cov.popup_html, {{ maxWidth: 350, minWidth: 270 }});
            portLine.addTo(covGroup);

            const stbdLine = L.polyline(seg.stbd, {{
              renderer: canvasRenderer,
              color: cov.color,
              weight: 2.0,
              opacity: 0.92
            }});
            stbdLine.bindTooltip(cov.stbd_tooltip, {{ sticky: true }});
            stbdLine.bindPopup(cov.popup_html, {{ maxWidth: 350, minWidth: 270 }});
            stbdLine.addTo(covGroup);
          }} else if (seg.port.length === 1 && seg.stbd.length === 1) {{
            const swathLine = L.polyline([seg.port[0], seg.stbd[0]], {{
              renderer: canvasRenderer,
              color: cov.color,
              weight: 2.0,
              opacity: 0.92
            }});
            swathLine.bindPopup(cov.popup_html, {{ maxWidth: 350, minWidth: 270 }});
            swathLine.addTo(covGroup);
          }}
          seg.port.forEach(function (pt) {{
            allBounds.extend(pt);
          }});
          seg.stbd.forEach(function (pt) {{
            allBounds.extend(pt);
          }});
        }});
        if (cov.visible_by_default) {{
          covGroup.addTo(map);
        }}
        overlays[cov.name] = covGroup;
      }});

      DATA.tracks.forEach(function (track) {{
        const opts = {{
          color: track.color,
          weight: track.weight,
          opacity: 0.9
        }};
        if (track.dash_array) {{
          opts.dashArray = track.dash_array;
        }}
        const poly = L.polyline(track.segments, opts);
        poly.bindPopup(track.popup_html, {{ maxWidth: 340, minWidth: 260 }});
        if (track.visible_by_default) {{
          poly.addTo(map);
        }}
        overlays[track.name] = poly;
        track.segments.forEach(function (seg) {{
          seg.forEach(function (pt) {{
            allBounds.extend(pt);
          }});
        }});
      }});

      let startMarker = null;
      let endMarker = null;
      if (DATA.endpoints.length > 0) {{
        const endpointsGroup = L.layerGroup().addTo(map);
        DATA.endpoints.forEach(function (ep) {{
          const cls = ep.kind === "start" ? "track-start-badge" : "track-end-badge";
          const marker = addBadgeMarker(
            [ep.lat, ep.lon],
            endpointsGroup,
            "track-endpoint-badge " + cls,
            ep.badge,
            24
          );
          marker.bindTooltip(ep.tooltip, {{ direction: "top", offset: [0, -12] }});
          marker.bindPopup(ep.popup_html, {{ maxWidth: 340, minWidth: 260 }});
          if (ep.kind === "start") startMarker = marker;
          if (ep.kind === "end") endMarker = marker;
        }});
        overlays["Start / End Markers"] = endpointsGroup;
      }}

      if (DATA.waypoints.length > 0) {{
        const wpGroup = L.layerGroup().addTo(map);
        DATA.waypoints.forEach(function (wp) {{
          const dot = L.circleMarker([wp.lat, wp.lon], {{
            radius: 4.5,
            color: "#ffffff",
            weight: 1.5,
            fillColor: "{COLOR_SV}",
            fillOpacity: 0.9
          }}).addTo(wpGroup);
          dot.bindTooltip(wp.tooltip, {{ direction: "top", offset: [0, -6] }});
          dot.bindPopup(wp.popup_html, {{ maxWidth: 340, minWidth: 260 }});
        }});
        overlays["Track Timestamps"] = wpGroup;
      }}

      if (DATA.svp_casts.length > 0) {{
        const svpGroup = L.layerGroup().addTo(map);
        DATA.svp_casts.forEach(function (cast) {{
          const marker = addBadgeMarker(
            [cast.lat, cast.lon],
            svpGroup,
            "svp-marker-badge",
            cast.label
          );
          marker.bindTooltip(cast.tooltip, {{ direction: "top", offset: [0, -12] }});
          marker.bindPopup(cast.popup_html, {{ maxWidth: 340, minWidth: 270 }});
          allBounds.extend([cast.lat, cast.lon]);
        }});
        overlays["SVP Casts"] = svpGroup;
      }}

      L.control.layers(BASE_LAYERS, overlays, {{ collapsed: false }}).addTo(map);
      addScaleAndCoords(map);

      function fitTrack() {{
        if (allBounds.isValid()) {{
          const sw = allBounds.getSouthWest();
          const ne = allBounds.getNorthEast();
          if (sw.equals(ne)) {{
            map.setView(sw, 13);
          }} else {{
            map.fitBounds(allBounds, {{ padding: [50, 50], maxZoom: 16 }});
          }}
        }}
      }}

      fitTrack();

      document.getElementById("btn-fit-track").addEventListener("click", fitTrack);
      const btnStart = document.getElementById("btn-go-start");
      const btnEnd = document.getElementById("btn-go-end");
      if (startMarker) {{
        btnStart.addEventListener("click", function () {{
          map.setView(startMarker.getLatLng(), Math.max(map.getZoom(), 14));
          startMarker.openPopup();
        }});
      }} else {{
        btnStart.style.display = "none";
      }}
      if (endMarker) {{
        btnEnd.addEventListener("click", function () {{
          map.setView(endMarker.getLatLng(), Math.max(map.getZoom(), 14));
          endMarker.openPopup();
        }});
      }} else {{
        btnEnd.style.display = "none";
      }}"""
    return _render_leaflet_map_shell(
        title=title,
        subtitle=subtitle,
        toolbar_html=toolbar_html,
        data_const_name="DATA",
        data_json=payload_json,
        map_script_body=map_script_body,
    )


def make_kmall_track_map_html(
    position_series: dict[int, KmallSensorSeries],
    *,
    svp_casts: list[KmallSvpCast] | None = None,
    coverage_series: dict[int, KmallCoverageSeries] | None = None,
    title: str = "KMALL Vessel Navigation Track",
    system_model: str = "",
    source_name: str = "",
    files_scanned: int = 1,
    max_points_per_track: int = _DEFAULT_MAX_TRACK_POINTS,
    max_points_per_coverage: int = _DEFAULT_MAX_COVERAGE_POINTS,
    gap_break_sec: float = _DEFAULT_GAP_BREAK_SEC,
    log: LogCallback | None = None,
) -> tuple[str | None, int]:
    """Build a standalone Leaflet HTML map of KMALL tracks, optional MBES coverage, and SVPs.

    Returns:
        Tuple of ``(html_content_or_None, plotted_layer_count)`` where
        ``plotted_layer_count`` is the number of plotted position tracks (or plotted
        RX coverage layers when ``position_series`` is empty). Returns ``None`` when
        neither position nor coverage contains valid non-null coordinates.
    """
    (
        tracks_payload,
        endpoints_payload,
        waypoints_payload,
        primary_summary_dist_km,
        primary_summary_epochs,
    ) = _build_kmall_tracks_payload(
        position_series,
        max_points_per_track=max_points_per_track,
        gap_break_sec=gap_break_sec,
        log=log,
    )
    coverages_payload = _build_kmall_coverages_payload(
        coverage_series,
        max_points_per_coverage=max_points_per_coverage,
        gap_break_sec=gap_break_sec,
        log=log,
    )

    if not tracks_payload and not coverages_payload:
        emit_log(
            log,
            "warning",
            "Track map: no KMALL position or coverage data has valid non-null coordinates; skipping map HTML.",
        )
        return None, 0

    svp_markers_payload = _build_kmall_svp_markers_payload(svp_casts, log=log)

    subtitle_parts: list[str] = []
    if system_model:
        subtitle_parts.append(system_model)
    if source_name:
        subtitle_parts.append(f"Source: {source_name}")
    subtitle_parts.append(f"{files_scanned} file(s)")
    if tracks_payload:
        subtitle_parts.append(f"{len(tracks_payload)} position sensor(s)")
    if primary_summary_dist_km is not None:
        subtitle_parts.append(
            f"{primary_summary_dist_km:.2f} km ({primary_summary_dist_km / _KM_PER_NM:.2f} NM, "
            f"{primary_summary_epochs:,} epochs)"
        )
    if coverages_payload:
        rx_cov_count = sum(1 for c in coverages_payload if c["rx_id"] >= 0)
        subtitle_parts.append(f"{rx_cov_count} MBES RX coverage(s)")
    if svp_markers_payload:
        subtitle_parts.append(f"{len(svp_markers_payload)} SVP cast(s)")
    subtitle_text = " · ".join(subtitle_parts)

    html_doc = _render_kmall_track_map_document(
        title=title,
        subtitle=subtitle_text,
        tracks_payload=tracks_payload,
        coverages_payload=coverages_payload,
        endpoints_payload=endpoints_payload,
        waypoints_payload=waypoints_payload,
        svp_markers_payload=svp_markers_payload,
    )
    plotted_count = len(tracks_payload) if tracks_payload else len(coverages_payload)
    return html_doc, plotted_count


def write_kmall_track_map_html(
    position_series: dict[int, KmallSensorSeries],
    output_path: Path,
    *,
    svp_casts: list[KmallSvpCast] | None = None,
    coverage_series: dict[int, KmallCoverageSeries] | None = None,
    title: str = "KMALL Vessel Navigation Track",
    system_model: str = "",
    source_name: str = "",
    files_scanned: int = 1,
    max_points_per_track: int = _DEFAULT_MAX_TRACK_POINTS,
    max_points_per_coverage: int = _DEFAULT_MAX_COVERAGE_POINTS,
    gap_break_sec: float = _DEFAULT_GAP_BREAK_SEC,
    log: LogCallback | None = None,
) -> Path | None:
    """Write a Leaflet HTML track/coverage map for KMALL data, or None if no valid coords."""
    html_doc, plotted_count = make_kmall_track_map_html(
        position_series,
        svp_casts=svp_casts,
        coverage_series=coverage_series,
        title=title,
        system_model=system_model,
        source_name=source_name,
        files_scanned=files_scanned,
        max_points_per_track=max_points_per_track,
        max_points_per_coverage=max_points_per_coverage,
        gap_break_sec=gap_break_sec,
        log=log,
    )
    if html_doc is None or plotted_count == 0:
        return None

    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(html_doc, encoding="utf-8")
    return output_path
