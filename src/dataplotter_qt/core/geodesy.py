"""Pure-Python geodesy helpers built on pyproj (UTM projection & meridian convergence)."""

from __future__ import annotations

import numpy as np
from pyproj import Proj, Transformer


def utm_epsg_from_lat_lon(lat: float, lon: float) -> tuple[int, int, bool]:
    """Return `(epsg_code, utm_zone, is_northern)` for WGS84 coordinates."""
    zone = int((lon + 180.0) // 6.0) + 1
    zone = max(1, min(60, zone))
    is_north = lat >= 0.0
    epsg = (32600 if is_north else 32700) + zone
    return epsg, zone, is_north


def dms_to_decimal_degrees(
    degrees: np.ndarray,
    minutes: np.ndarray,
    seconds: np.ndarray,
) -> np.ndarray:
    """Convert Degrees/Minutes/Seconds arrays to signed decimal degrees."""
    deg_arr = np.asarray(degrees, dtype=float)
    min_arr = np.asarray(minutes, dtype=float)
    sec_arr = np.asarray(seconds, dtype=float)
    sign = np.where(np.signbit(deg_arr), -1.0, 1.0)
    return sign * (np.abs(deg_arr) + np.abs(min_arr) / 60.0 + np.abs(sec_arr) / 3600.0)


def wgs84_to_utm(
    lat: np.ndarray,
    lon: np.ndarray,
    *,
    epsg: int | None = None,
) -> tuple[np.ndarray, np.ndarray, int]:
    """Project WGS84 latitude/longitude arrays (degrees) into UTM Easting/Northing (m)."""
    lat_arr = np.asarray(lat, dtype=float)
    lon_arr = np.asarray(lon, dtype=float)
    if epsg is None:
        mean_lat = float(np.nanmean(lat_arr))
        mean_lon = float(np.nanmean(lon_arr))
        epsg, _, _ = utm_epsg_from_lat_lon(mean_lat, mean_lon)

    transformer = Transformer.from_crs("EPSG:4326", f"EPSG:{epsg}", always_xy=True)
    easting, northing = transformer.transform(lon_arr, lat_arr)
    return np.asarray(easting, dtype=float), np.asarray(northing, dtype=float), epsg


def meridian_convergence_deg(
    lat: float,
    lon: float,
    *,
    epsg: int | None = None,
) -> tuple[float, int]:
    """Compute grid meridian convergence in degrees at `(lat, lon)` for WGS84 / UTM."""
    if epsg is None:
        epsg, _, _ = utm_epsg_from_lat_lon(lat, lon)
    proj = Proj(f"EPSG:{epsg}")
    factors = proj.get_factors(lon, lat, False, True)
    return float(factors.meridian_convergence), epsg


def meridian_convergence_array(
    lat: np.ndarray,
    lon: np.ndarray,
    *,
    utm_zone: int | None = None,
    epsg: int | None = None,
) -> tuple[np.ndarray, int, int]:
    """Compute vectorized grid meridian convergence (deg) for arrays of WGS84 lat/lon."""
    lat_arr = np.asarray(lat, dtype=float)
    lon_arr = np.asarray(lon, dtype=float)
    mean_lat = float(np.nanmean(lat_arr))
    mean_lon = float(np.nanmean(lon_arr))

    if epsg is not None:
        resolved_epsg = epsg
        resolved_zone = epsg % 100
    elif utm_zone is not None:
        if not 1 <= utm_zone <= 60:
            raise ValueError(f"Invalid UTM zone: {utm_zone}. Expected 1..60.")
        resolved_zone = int(utm_zone)
        resolved_epsg = (32700 if mean_lat < 0.0 else 32600) + resolved_zone
    else:
        resolved_epsg, resolved_zone, _ = utm_epsg_from_lat_lon(mean_lat, mean_lon)

    proj = Proj(f"EPSG:{resolved_epsg}")
    factors = proj.get_factors(lon_arr, lat_arr, False, True)
    return (
        np.asarray(factors.meridian_convergence, dtype=float),
        resolved_epsg,
        resolved_zone,
    )
