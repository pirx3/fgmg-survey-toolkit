"""Kongsberg legacy `.all` binary reader (EM Datagram Formats 850-160692/W).

Implements fast, seek-based binary datagram parsing for Kongsberg EM series `.all` files
(EM 122, EM 302, EM 710, EM 712, EM 2040, EM 2040C, EM 3002, EM 3000, EM 1002, EM 300,
EM 120) using Python stdlib ``struct`` + vectorized NumPy views, with zero extra
third-party dependencies.

Design references:
- Kongsberg Maritime EM Datagram Formats (850-160692 Rev. W, Jan 2018)
- MB-System `mbsys_simrad3.c` / `mbr_em710raw.c` (https://github.com/dwcaress/MB-System)
- pyall (https://github.com/reachsubseaau/pyall)
- NOAA Kluster / HSTB-drivers `par3` (https://github.com/noaa-ocs-hydrography/kluster)

Supported output datagrams:
- ``I`` (0x49) / ``i`` (0x69): Installation parameters (model, STC, RX serials, sensors)
- ``R`` (0x52): Runtime parameters decoded into human-readable ``Section / Key`` dicts
- ``U`` (0x55): Sound Velocity Profile (SVP)
- ``P`` (0x50) + ``h`` (0x68): Position (Systems 1–3, active/passive) + Height
- ``A`` (0x41), ``n`` (0x6E), ``H`` (0x48): Attitude (Roll/Pitch/Heave/Heading) & Heading
- ``X`` (0x58, XYZ88) + ``D`` (0x44, legacy Depth fallback): MBES Swath Coverage
"""

from __future__ import annotations

import struct
import threading
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import BinaryIO, NamedTuple

import numpy as np
import pandas as pd

from fgmg_survey_toolkit.core.geodesy import wgs84_to_utm
from fgmg_survey_toolkit.core.models import (
    LogCallback,
    ProgressCallback,
    check_cancelled,
    emit_log,
)
from fgmg_survey_toolkit.core.readers.kmall import (
    KmallCoverageSeries,
    KmallExtractionBundle,
    KmallInstallationInfo,
    KmallSensorMeta,
    KmallSensorSeries,
    KmallSvpCast,
    _build_runtime_summary,
    _consolidate_coverage_cycles,
    _discover_files_by_ext,
    _label_rx_transducer,
    _RawRuntimeSegment,
    _record_runtime_ping,
    _record_runtime_state,
    _select_outer_swath_indices,
    resample_heading_1hz,
    resample_position_1hz,
)

_STX = 0x02
_INVALID_INT32 = 0x7FFFFFFF
_NULL_COORD_EPS = 1e-9
_MAX_ACROSS_M = 100_000.0
_MAX_DEPTH_M = 20_000.0

# Kongsberg .all datagram type IDs
_DGM_INSTALL_START = 0x49  # 'I'
_DGM_INSTALL_STOP = 0x69  # 'i'
_DGM_RUNTIME = 0x52  # 'R'
_DGM_SVP = 0x55  # 'U'
_DGM_POSITION = 0x50  # 'P'
_DGM_HEIGHT = 0x68  # 'h'
_DGM_ATTITUDE = 0x41  # 'A'
_DGM_NET_ATTITUDE = 0x6E  # 'n'
_DGM_HEADING = 0x48  # 'H'
_DGM_XYZ88 = 0x58  # 'X'
_DGM_DEPTH_D = 0x44  # 'D'

# Datagram field scaling & validation constants
_ALL_LAT_SCALE = 20_000_000.0
_ALL_LON_SCALE = 10_000_000.0
_MAX_VALID_HDG_CDEG = 36_000
_DEPTH_D_OFFSET_STEP = 65536.0
_MIN_VALID_BEAM_RATIO = 0.05

# WGS84 ellipsoid constants for local (East, North) meter -> (dLat, dLon) projection
_WGS84_A = 6_378_137.0
_WGS84_E2 = 0.0066943799901413165

# Common 20-byte header: len(4U), STX(1U), type(1U), model(2U), date(4U), time_ms(4U), cnt(2U), ser(2U)
_HDR_LE = struct.Struct("<IBBHIIHH")
_HDR_BE = struct.Struct(">IBBHIIHH")

_EM_MODEL_NAMES: dict[int, str] = {
    120: "EM 120",
    122: "EM 122",
    300: "EM 300",
    302: "EM 302",
    710: "EM 710",
    712: "EM 712",
    1002: "EM 1002",
    2000: "EM 2000",
    2040: "EM 2040",
    2045: "EM 2040C",
    3000: "EM 3000",
    3002: "EM 3000D",
    3020: "EM 3002",
    70: "ME70BO",
}

_STC_LABELS: dict[int, str] = {
    0: "Single TX single RX",
    1: "Single head",
    2: "Dual head",
    3: "Single Tx dual Rx",
    4: "Dual Tx dual Rx",
    5: "Portable single head",
    6: "Modular",
}

_SPIKE_FILTER_LABELS: tuple[str, ...] = ("Off", "Weak", "Medium", "Strong")
_PENETRATION_FILTER_LABELS: tuple[str, ...] = ("Off", "Weak", "Medium", "Strong")
_DETECT_MODE_LABELS: tuple[str, ...] = (
    "Normal",
    "Waterway",
    "Tracking",
    "Minimum depth",
)
_PHASE_RAMP_LABELS: tuple[str, ...] = ("Short", "Normal", "Long", "Unknown")
_BEAM_SPACING_LABELS: tuple[str, ...] = (
    "Determined by beamwidth",
    "Equidistant",
    "Equiangle",
    "High density equidistant",
)
_SV_SOURCE_LABELS: tuple[str, ...] = (
    "Real-time sensor",
    "Manual entry",
    "Interpolated from SVP",
    "Calculated by TRU",
)
_YAW_STAB_LABELS: tuple[str, ...] = (
    "Off",
    "Survey line heading",
    "Mean vessel heading",
    "Manual heading",
)
_HDG_FILTER_LABELS: tuple[str, ...] = ("Hard", "Medium", "Weak", "Unknown")
_DEPTH_MODE_STD: tuple[str, ...] = (
    "Very Shallow",
    "Shallow",
    "Medium",
    "Deep",
    "Very Deep",
    "Extra Deep",
)
_EM2040_FREQ_LABELS: tuple[str, ...] = ("200 kHz", "300 kHz", "400 kHz")
_TX_PULSE_FORM_LABELS: tuple[str, ...] = ("CW", "Mixed", "FM", "Unknown")
_DUAL_SWATH_LABELS: tuple[str, ...] = ("Off", "Fixed", "Dynamic", "Unknown")
_EM2040_RX_USE_LABELS: tuple[str, ...] = (
    "Off",
    "RX 1 (Port)",
    "RX 2 (Starboard)",
    "Both RX in use",
)
_EM2040C_SH_USE_LABELS: tuple[str, ...] = (
    "Off",
    "SH 1 (Port)",
    "SH 2 (Starboard)",
    "Both heads in use",
)
_EM2040_PULSE_LABELS: tuple[str, ...] = ("Short CW", "Medium CW", "Long CW", "FM")
_EM2040C_PULSE_LABELS: tuple[str, ...] = (
    "Very Short CW",
    "Short CW",
    "Medium CW",
    "Long CW",
    "Very Long CW",
    "Extra Long CW",
    "Short FM",
    "Long FM",
)


class _AllRawCoverageRow(NamedTuple):
    """Raw vessel-frame outer swath coverage row from `X` (XYZ88) or `D` (Depth)."""

    epoch_sec: float
    ping_cnt: int
    heading_deg: float
    port_x: float
    port_y: float
    stbd_x: float
    stbd_y: float
    mean_depth_m: float
    valid_count: int


class _AllDatagramHeader(NamedTuple):
    """Unpacked 20-byte Kongsberg `.all` datagram header."""

    dgm_len: int
    dgm_type: int
    em_model: int
    date_val: int
    time_ms: int
    cnt: int
    sys_ser: int
    endian: str


def discover_all_files(input_path: Path) -> list[Path]:
    """Return sorted list of `.all` files from a single file or recursive folder."""
    return _discover_files_by_ext(
        input_path,
        (".all",),
        expected_desc=".all",
        missing_prefix="Kongsberg .all",
    )


def _date_to_midnight_epoch(yyyymmdd: int, cache: dict[int, float]) -> float | None:
    """Convert Kongsberg integer YYYYMMDD date to UTC midnight Unix epoch (cached)."""
    cached = cache.get(yyyymmdd)
    if cached is not None:
        return cached
    year = yyyymmdd // 10_000
    rem = yyyymmdd % 10_000
    month = rem // 100
    day = rem % 100
    if not (1970 <= year <= 2150 and 1 <= month <= 12 and 1 <= day <= 31):
        return None
    try:
        ts = datetime(year, month, day, tzinfo=UTC).timestamp()
    except ValueError:
        return None
    cache[yyyymmdd] = ts
    return ts


def _format_em_model(em_model: int, stc: int | None = None) -> str:
    base = _EM_MODEL_NAMES.get(em_model, f"EM {em_model}")
    if stc is not None and stc in _STC_LABELS and stc != 0:
        return f"{base} - {_STC_LABELS[stc]}"
    return base


def _parse_all_install_kv(text: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for token in text.split(","):
        if "=" in token:
            k, v = token.split("=", 1)
            k_clean = k.strip()
            if k_clean:
                out[k_clean] = v.strip()
    return out


def _detect_nmea_format(raw_str: str) -> str:
    """Extract compact sensor sentence format (e.g. GGA, GGK, S90) from Position P input string."""
    cleaned = raw_str.strip().lstrip("$")
    if not cleaned:
        return ""
    head = cleaned.split(",", 2)
    if not head:
        return ""
    first = head[0].upper()
    if first == "PTNL" and len(head) >= 2:
        return head[1].upper()[:12]
    if len(first) == 5 and first.isalpha():
        return first[2:]  # GPGGA / INGGA -> GGA
    return first[:12]


def _on_off(cond: object) -> str:
    return "On" if cond else "Off"


def _decode_mode_params(
    em_model: int,
    mode: int,
    mode2: int,
    min_depth: int,
    max_depth: int,
    params: dict[str, str],
) -> None:
    """Decode depth/ping mode, frequency, pulse form, dual swath, and depth bounds."""
    if em_model == 2040:
        freq_idx = mode & 0x0F
        params["Depth settings / Frequency"] = (
            _EM2040_FREQ_LABELS[freq_idx]
            if freq_idx < len(_EM2040_FREQ_LABELS)
            else f"Mode {freq_idx}"
        )
        params["Depth settings / TX pulse form"] = _TX_PULSE_FORM_LABELS[
            (mode >> 4) & 0x03
        ]
        params["Depth settings / Dual swath"] = _DUAL_SWATH_LABELS[(mode >> 6) & 0x03]
        params["Sector coverage / RX in use"] = _EM2040_RX_USE_LABELS[mode2 & 0x03]
        params["Transmit Control / Pulse length mode"] = _EM2040_PULSE_LABELS[
            (mode2 >> 2) & 0x03
        ]
    elif em_model == 2045:
        freq_khz = 180 + 10 * (mode & 0x1F)
        params["Depth settings / Frequency"] = f"{freq_khz} kHz"
        params["Depth settings / TX pulse form"] = "FM" if (mode & 0x20) else "CW"
        params["Depth settings / Dual swath"] = _DUAL_SWATH_LABELS[(mode >> 6) & 0x03]
        params["Sector coverage / Sonar heads"] = _EM2040C_SH_USE_LABELS[mode2 & 0x03]
        pulse_idx = (mode2 >> 4) & 0x07
        params["Transmit Control / Pulse length mode"] = _EM2040C_PULSE_LABELS[
            pulse_idx
        ]
    elif em_model in (3000, 3002, 3020):
        pm = mode & 0x0F
        params["Depth settings / Ping mode"] = (
            "Wide (4°)" if pm == 0 else ("Normal (1.5°)" if pm == 1 else f"Mode {pm}")
        )
        params["Transmit Control / RX fixed gain (dB)"] = str(mode2)
    else:
        dm = mode & 0x0F
        params["Depth settings / Depth mode"] = (
            _DEPTH_MODE_STD[dm] if dm < len(_DEPTH_MODE_STD) else f"Mode {dm}"
        )
        if em_model in (122, 302, 710, 712):
            params["Depth settings / TX pulse form"] = _TX_PULSE_FORM_LABELS[
                (mode >> 4) & 0x03
            ]
            params["Depth settings / Dual swath"] = _DUAL_SWATH_LABELS[
                (mode >> 6) & 0x03
            ]
        else:
            params["Transmit Control / RX fixed gain (dB)"] = str(mode2)

    params["Depth settings / Min. depth (m)"] = str(min_depth)
    params["Depth settings / Max. depth (m)"] = str(max_depth)


def _decode_tx_rx_params(
    em_model: int,
    *,
    max_port_ang: int,
    max_stbd_ang: int,
    max_port_w: int,
    max_stbd_w: int,
    beam_spacing_raw: int,
    tx_pulse_us: int,
    tx_bw_ddeg: int,
    rx_bw_ddeg: int,
    tx_pwr_db: int,
    rx_bwidth_raw: int,
    abs_coeff: int,
    tvg_cross: int,
    tx_tilt_raw: int,
    params: dict[str, str],
) -> None:
    """Decode sector coverage and transmit/receive control runtime parameters."""
    params["Sector coverage / Max angle Port (deg)"] = str(max_port_ang)
    params["Sector coverage / Max angle Starboard (deg)"] = str(max_stbd_ang)
    params["Sector coverage / Max coverage Port (m)"] = str(max_port_w)
    params["Sector coverage / Max coverage Starboard (m)"] = str(max_stbd_w)
    params["Sector coverage / Beam spacing"] = _BEAM_SPACING_LABELS[
        beam_spacing_raw & 0x03
    ]

    params["Transmit Control / TX pulse length (us)"] = str(tx_pulse_us)
    params["Transmit Control / TX beamwidth (deg)"] = f"{tx_bw_ddeg * 0.1:.1f}"
    params["Transmit Control / RX beamwidth (deg)"] = f"{rx_bw_ddeg * 0.1:.1f}"
    params["Transmit Control / TX power re max (dB)"] = str(tx_pwr_db)
    params["Transmit Control / RX bandwidth"] = (
        "> 12.7 kHz" if rx_bwidth_raw >= 255 else f"{rx_bwidth_raw * 50} Hz"
    )
    params["Transmit Control / Absorption coeff (dB/km)"] = f"{abs_coeff * 0.01:.2f}"
    params["Transmit Control / TVG crossover angle (deg)"] = str(tvg_cross)
    if em_model != 1002:
        params["Transmit Control / TX along tilt (deg)"] = f"{tx_tilt_raw * 0.1:.1f}"


def _decode_filter_params(
    em_model: int,
    sv_src_byte: int,
    yp_stab: int,
    filter1: int,
    filter2: int,
    params: dict[str, str],
) -> None:
    """Decode sound speed source, special modes, stabilization, and filter settings."""
    params["Sound velocity at Transducer / Source"] = _SV_SOURCE_LABELS[
        sv_src_byte & 0x03
    ]
    params["Special Mode / Extra detections"] = _on_off(sv_src_byte & 0x10)
    params["Special Mode / Sonar mode"] = _on_off(sv_src_byte & 0x20)
    params["Special Mode / Passive mode"] = _on_off(sv_src_byte & 0x40)
    params["Special Mode / 3D scanning"] = _on_off(sv_src_byte & 0x80)

    params["Stabilization / Yaw stabilization"] = _YAW_STAB_LABELS[yp_stab & 0x03]
    params["Stabilization / Heading filter"] = _HDG_FILTER_LABELS[(yp_stab >> 2) & 0x03]
    params["Stabilization / Pitch stabilization"] = _on_off(yp_stab & 0x80)

    params["Filtering / Spike filter"] = _SPIKE_FILTER_LABELS[filter1 & 0x03]
    params["Filtering / Slope filter"] = _on_off(filter1 & 0x04)
    params["Filtering / Sector tracking"] = _on_off(filter1 & 0x08)
    rg_bits = ((filter1 & 0x80) >> 6) | ((filter1 & 0x10) >> 4)
    params["Filtering / Range gate size"] = {0: "Normal", 1: "Large", 2: "Small"}.get(
        rg_bits, "Normal"
    )
    params["Filtering / Aeration filter"] = _on_off(filter1 & 0x20)
    params["Filtering / Interference filter"] = _on_off(filter1 & 0x40)

    if em_model != 1002:
        params["Filtering / Penetration filter"] = _PENETRATION_FILTER_LABELS[
            filter2 & 0x03
        ]
        if em_model in (2040, 2045, 3002, 3020):
            params["Filtering / Detect mode"] = _DETECT_MODE_LABELS[
                (filter2 >> 2) & 0x03
            ]
            params["Filtering / Special TVG"] = _on_off(filter2 & 0x40)
        params["Filtering / Phase ramp"] = _PHASE_RAMP_LABELS[(filter2 >> 4) & 0x03]
        params["Filtering / Special amp detect"] = _on_off(filter2 & 0x80)


def _decode_runtime_params(
    em_model: int,
    payload: bytes,
    endian: str,
) -> dict[str, str]:
    """Decode Kongsberg `.all` Runtime Parameters (`0x52`) into human-readable Section / Key pairs."""
    if len(payload) < 33:
        return {}
    (
        _os_st,
        _cpu_st,
        _bsp_st,
        _sh_st,
        mode,
        filter1,
        min_depth,
        max_depth,
        abs_coeff,
        tx_pulse_us,
        tx_bw_ddeg,
        tx_pwr_db,
        rx_bw_ddeg,
        rx_bwidth_raw,
        mode2,
        tvg_cross,
        sv_src_byte,
        max_port_w,
        beam_spacing_raw,
        max_port_ang,
        yp_stab,
        max_stbd_ang,
        max_stbd_w,
        tx_tilt_raw,
        filter2,
    ) = struct.unpack_from(endian + "BBBBBBHHHHHbBBBBBHBBBBHhB", payload, 0)

    params: dict[str, str] = {}
    _decode_mode_params(em_model, mode, mode2, min_depth, max_depth, params)
    _decode_tx_rx_params(
        em_model,
        max_port_ang=max_port_ang,
        max_stbd_ang=max_stbd_ang,
        max_port_w=max_port_w,
        max_stbd_w=max_stbd_w,
        beam_spacing_raw=beam_spacing_raw,
        tx_pulse_us=tx_pulse_us,
        tx_bw_ddeg=tx_bw_ddeg,
        rx_bw_ddeg=rx_bw_ddeg,
        tx_pwr_db=tx_pwr_db,
        rx_bwidth_raw=rx_bwidth_raw,
        abs_coeff=abs_coeff,
        tvg_cross=tvg_cross,
        tx_tilt_raw=tx_tilt_raw,
        params=params,
    )
    _decode_filter_params(em_model, sv_src_byte, yp_stab, filter1, filter2, params)
    return params


def _make_xyz88_dtype(endian: str) -> np.dtype:
    return np.dtype(
        [
            ("z", f"{endian}f4"),
            ("y", f"{endian}f4"),
            ("x", f"{endian}f4"),
            ("det_win", f"{endian}u2"),
            ("qf", "u1"),
            ("iba", "i1"),
            ("det_info", "u1"),
            ("rt_clean", "i1"),
            ("bs", f"{endian}i2"),
        ]
    )


def _make_depth_d_dtype(endian: str, *, unsigned_z: bool) -> np.dtype:
    z_fmt = f"{endian}u2" if unsigned_z else f"{endian}i2"
    return np.dtype(
        {
            "names": ["z", "y", "x"],
            "formats": [z_fmt, f"{endian}i2", f"{endian}i2"],
            "offsets": [0, 2, 4],
            "itemsize": 16,
        }
    )


def _make_att_dtype(endian: str) -> np.dtype:
    return np.dtype(
        [
            ("dt_ms", f"{endian}u2"),
            ("status", f"{endian}u2"),
            ("roll", f"{endian}i2"),
            ("pitch", f"{endian}i2"),
            ("heave", f"{endian}i2"),
            ("heading", f"{endian}u2"),
        ]
    )


def _make_hdg_dtype(endian: str) -> np.dtype:
    return np.dtype([("dt_ms", f"{endian}u2"), ("heading", f"{endian}u2")])


def _make_svp_u_dtype(endian: str) -> np.dtype:
    return np.dtype([("depth", f"{endian}u4"), ("sv", f"{endian}u4")])


_ALL_DTYPE_BUILDERS: dict[str, Callable[[str], np.dtype]] = {
    "X": _make_xyz88_dtype,
    "Du": lambda endian: _make_depth_d_dtype(endian, unsigned_z=True),
    "Ds": lambda endian: _make_depth_d_dtype(endian, unsigned_z=False),
    "A": _make_att_dtype,
    "H": _make_hdg_dtype,
    "U": _make_svp_u_dtype,
}


def _get_all_dtype(
    dtype_cache: dict[tuple[str, str], np.dtype], kind: str, endian: str
) -> np.dtype:
    key = (kind, endian)
    dt = dtype_cache.get(key)
    if dt is None:
        builder = _ALL_DTYPE_BUILDERS.get(kind, _make_svp_u_dtype)
        dt = builder(endian)
        dtype_cache[key] = dt
    return dt


def _decode_att_sensor_flags(s_desc: int) -> tuple[bool, bool]:
    """Return `(is_active, heading_active)` from a Kongsberg attitude sensor descriptor byte."""
    hdg_act = bool(s_desc & 0x01)
    roll_act = not bool(s_desc & 0x02)
    pitch_act = not bool(s_desc & 0x04)
    heave_act = not bool(s_desc & 0x08)
    is_act = roll_act or pitch_act or heave_act or hdg_act
    return is_act, hdg_act


def _georeference_local_offsets(
    vessel_lat: np.ndarray,
    vessel_lon: np.ndarray,
    heading_deg: np.ndarray,
    x_along_m: np.ndarray,
    y_across_m: np.ndarray,
) -> tuple[np.ndarray, np.ndarray]:
    """Rotate vessel-frame (x forward, y starboard) offsets by heading into WGS84 (Lat, Lon)."""
    hdg_rad = np.deg2rad(heading_deg)
    sin_h = np.sin(hdg_rad)
    cos_h = np.cos(hdg_rad)

    d_north = x_along_m * cos_h - y_across_m * sin_h
    d_east = x_along_m * sin_h + y_across_m * cos_h

    lat_rad = np.deg2rad(vessel_lat)
    sin_lat = np.sin(lat_rad)
    cos_lat = np.clip(np.cos(lat_rad), 1e-6, 1.0)
    denom = np.sqrt(1.0 - _WGS84_E2 * sin_lat * sin_lat)
    r_n = _WGS84_A / denom
    r_m = _WGS84_A * (1.0 - _WGS84_E2) / (denom * denom * denom)

    lat_out = vessel_lat + np.rad2deg(d_north / r_m)
    lon_out = vessel_lon + np.rad2deg(d_east / (r_n * cos_lat))
    return lat_out, lon_out


def _interp_with_gap_guard(
    target_t: np.ndarray,
    src_t: np.ndarray,
    src_v: np.ndarray,
    *,
    max_gap_sec: float = 5.0,
    circular_deg: bool = False,
) -> tuple[np.ndarray, np.ndarray]:
    """Interpolate `src_v(src_t)` onto `target_t`, returning `(values, valid_mask)`."""
    if src_t.size == 0 or target_t.size == 0:
        return np.full(target_t.size, np.nan, dtype=np.float64), np.zeros(
            target_t.size, dtype=bool
        )
    if src_t.size == 1:
        ok = np.abs(target_t - src_t[0]) <= max_gap_sec
        out = np.where(ok, float(src_v[0]), np.nan)
        return out, ok

    right = np.searchsorted(src_t, target_t, side="left")
    safe_right = np.minimum(right, src_t.size - 1)
    exact_hit = (right < src_t.size) & (src_t[safe_right] == target_t)
    in_bounds = (target_t >= src_t[0] - max_gap_sec) & (
        target_t <= src_t[-1] + max_gap_sec
    )
    right_c = np.clip(right, 1, src_t.size - 1)
    left_c = right_c - 1
    dt_span = src_t[right_c] - src_t[left_c]
    # Allow edge extrapolation only within max_gap_sec, and always keep exact hits
    inside_span = (target_t >= src_t[0]) & (target_t <= src_t[-1])
    valid = in_bounds & (~inside_span | exact_hit | (dt_span <= max_gap_sec))

    if circular_deg:
        rad = np.unwrap(np.deg2rad(src_v))
        interp_vals = np.rad2deg(np.interp(target_t, src_t, rad)) % 360.0
    else:
        interp_vals = np.interp(target_t, src_t, src_v)
    return np.where(valid, interp_vals, np.nan), valid


def _try_unpack_all_header(
    hdr: bytes,
    hdr_struct: struct.Struct,
    pos: int,
    file_size: int,
    date_cache: dict[int, float],
) -> tuple[int, int, int, int, int, int, int] | None:
    dgm_len, stx, dgm_type, em_model, date_val, time_ms, cnt, sys_ser = (
        hdr_struct.unpack(hdr)
    )
    if (
        stx == _STX
        and 16 <= dgm_len <= file_size - pos - 4
        and _date_to_midnight_epoch(date_val, date_cache) is not None
    ):
        return dgm_len, dgm_type, em_model, date_val, time_ms, cnt, sys_ser
    return None


def _read_all_header(
    fh: BinaryIO,
    pos: int,
    file_size: int,
    endian: str,
    endian_detected: bool,
    date_cache: dict[int, float],
    file_name: str,
    log: LogCallback | None,
) -> _AllDatagramHeader | None:
    """Read and validate the next 20-byte `.all` header, auto-detecting endianness on first packet."""
    fh.seek(pos)
    hdr = fh.read(20)
    if len(hdr) < 20:
        return None

    if not endian_detected:
        for candidate_endian, candidate_struct in (("<", _HDR_LE), (">", _HDR_BE)):
            unpacked = _try_unpack_all_header(
                hdr, candidate_struct, pos, file_size, date_cache
            )
            if unpacked is not None:
                return _AllDatagramHeader(*unpacked, endian=candidate_endian)
        emit_log(
            log,
            "warning",
            f"Stopping at invalid .all header in {file_name} (offset {pos}).",
        )
        return None

    hdr_struct = _HDR_LE if endian == "<" else _HDR_BE
    dgm_len, stx, dgm_type, em_model, date_val, time_ms, cnt, sys_ser = (
        hdr_struct.unpack(hdr)
    )
    if stx != _STX or dgm_len < 16 or pos + 4 + dgm_len > file_size:
        emit_log(
            log,
            "warning",
            f"Stopping at truncated datagram in {file_name} (offset {pos}).",
        )
        return None
    return _AllDatagramHeader(
        dgm_len, dgm_type, em_model, date_val, time_ms, cnt, sys_ser, endian
    )


def _parse_all_install(
    body: bytes,
    endian: str,
    em_model: int,
    sys_ser: int,
    installation: KmallInstallationInfo,
    rx_serial_to_id: dict[int, int],
) -> None:
    """Parse Installation (`I`/`i`) datagram body into `installation` and `rx_serial_to_id`."""
    if len(body) < 5:
        return
    sec_ser = int(struct.unpack_from(endian + "H", body, 0)[0])
    txt_raw = body[2:-3].split(b"\x00", 1)[0]
    kv = _parse_all_install_kv(txt_raw.decode("latin1", errors="replace"))
    stc_val = int(kv["STC"]) if kv.get("STC", "").isdigit() else None
    installation.system_model = _format_em_model(em_model, stc_val)
    if sys_ser > 0:
        rx_serial_to_id.setdefault(int(sys_ser), 0)
        r1s = kv.get("R1S", str(sys_ser))
        installation.rx_transducers[0] = f"RX1 (S/N {r1s})"
    if sec_ser > 0 and sec_ser != sys_ser:
        rx_serial_to_id.setdefault(int(sec_ser), 1)
        r2s = kv.get("R2S", str(sec_ser))
        installation.rx_transducers[1] = f"RX2 (S/N {r2s})"


def _parse_all_svp(
    body: bytes,
    endian: str,
    all_path: Path,
    epoch_sec: float | None,
    date_cache: dict[int, float],
    dtype_cache: dict[tuple[str, str], np.dtype],
    file_first_pos: tuple[float, float] | None,
    seen_svp_keys: set[tuple[object, ...]],
    svp_casts: list[KmallSvpCast],
    file_pending_svps: list[KmallSvpCast],
) -> None:
    """Parse SVP (`U`, `0x55`) datagram body and append deduplicated cast."""
    if len(body) < 15:
        return
    p_date, p_time, n_ent, depth_res_cm = struct.unpack_from(endian + "IIHH", body, 0)
    if p_time > 86_400:
        p_time = p_time // 1000
    pts_bytes = int(n_ent) * 8
    if n_ent <= 0 or depth_res_cm <= 0 or 12 + pts_bytes > len(body):
        return

    pts = np.frombuffer(
        body,
        dtype=_get_all_dtype(dtype_cache, "U", endian),
        count=int(n_ent),
        offset=12,
    )
    depths = pts["depth"].astype(np.float64) * (float(depth_res_cm) / 100.0)
    svs = pts["sv"].astype(np.float64) * 0.1
    valid_pts = np.isfinite(depths) & np.isfinite(svs) & (svs > 0.0)
    if not np.any(valid_pts):
        return

    n_valid = int(np.count_nonzero(valid_pts))
    df_svp = pd.DataFrame(
        {
            "Depth": depths[valid_pts],
            "SV": svs[valid_pts],
            "Temp": np.zeros(n_valid, dtype=np.float64),
            "Salinity": np.zeros(n_valid, dtype=np.float64),
        }
    )
    p_day = _date_to_midnight_epoch(int(p_date), date_cache)
    ts_utc = (
        datetime.fromtimestamp(p_day + float(p_time), tz=UTC).replace(tzinfo=None)
        if p_day is not None
        else (
            datetime.fromtimestamp(epoch_sec, tz=UTC).replace(tzinfo=None)
            if epoch_sec is not None
            else None
        )
    )
    cast = KmallSvpCast(
        source_path=all_path,
        timestamp_utc=ts_utc,
        sensor_format="ALL",
        lat=file_first_pos[0] if file_first_pos else None,
        lon=file_first_pos[1] if file_first_pos else None,
        data=df_svp,
    )
    key = cast.dedup_key()
    if key in seen_svp_keys:
        return
    seen_svp_keys.add(key)
    svp_casts.append(cast)
    if cast.lat is None:
        file_pending_svps.append(cast)


def _parse_all_pos(
    body: bytes,
    endian: str,
    epoch_sec: float,
    *,
    store_positions: bool,
    file_first_pos: tuple[float, float] | None,
    file_pending_svps: list[KmallSvpCast],
    pos_chunks: dict[int, list[tuple[float, float, float, float, float, float]]],
    pos_active_flags: dict[int, bool],
    pos_formats: dict[int, str],
    pos_null_skipped: dict[int, int],
) -> tuple[float, float] | None:
    """Parse Position (`P`, `0x50`) datagram body and return updated `file_first_pos`."""
    if len(body) < 18:
        return file_first_pos
    lat_raw, lon_raw, fix_q_cm, sog_cms, cog_cdeg, _hdg_cdeg, pos_desc, n_in = (
        struct.unpack_from(endian + "iiHHHHBB", body, 0)
    )
    if lat_raw == _INVALID_INT32 or lon_raw == _INVALID_INT32:
        return file_first_pos

    lat = float(lat_raw) / _ALL_LAT_SCALE
    lon = float(lon_raw) / _ALL_LON_SCALE
    sys_num = int(pos_desc & 0x03)
    s_id = max(0, sys_num - 1)
    is_active = bool(pos_desc & 0x80)

    if abs(lat) < _NULL_COORD_EPS and abs(lon) < _NULL_COORD_EPS:
        if store_positions:
            pos_null_skipped[s_id] = pos_null_skipped.get(s_id, 0) + 1
        return file_first_pos
    if not (
        np.isfinite(lat) and np.isfinite(lon) and abs(lat) <= 90.0 and abs(lon) <= 180.0
    ):
        return file_first_pos

    if file_first_pos is None and (is_active or not pos_active_flags):
        file_first_pos = (lat, lon)
        for pending_cast in file_pending_svps:
            pending_cast.lat = lat
            pending_cast.lon = lon
        file_pending_svps.clear()

    if not store_positions:
        return file_first_pos

    sog = float(sog_cms) * 0.01 if sog_cms < 0xFFFF else 0.0
    cog = float(cog_cdeg) * 0.01 if cog_cdeg < 0xFFFF else 0.0
    fq = float(fix_q_cm) * 0.01 if fix_q_cm < 0xFFFF else 0.0
    pos_chunks.setdefault(s_id, []).append((epoch_sec, lat, lon, sog, cog, fq))
    pos_active_flags[s_id] = is_active
    if s_id not in pos_formats and n_in > 0:
        raw_in = body[18 : 18 + int(n_in)].decode("latin1", errors="replace")
        fmt = _detect_nmea_format(raw_in)
        if fmt:
            pos_formats[s_id] = fmt
    return file_first_pos


def _parse_all_att_a(
    body: bytes,
    endian: str,
    epoch_sec: float,
    dtype_cache: dict[tuple[str, str], np.dtype],
    att_chunks: dict[
        int, list[tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray]]
    ],
    att_active_flags: dict[int, bool],
    att_hdg_active_flags: dict[int, bool],
    att_source_kind: dict[int, str],
) -> None:
    """Parse Attitude (`A`, `0x41`) datagram body into `att_chunks`."""
    if len(body) < 6:
        return
    n_ent = int(struct.unpack_from(endian + "H", body, 0)[0])
    data_end = 2 + n_ent * 12
    if n_ent <= 0 or data_end + 1 > len(body):
        return

    s_desc = int(body[data_end])
    s_id = (s_desc >> 4) & 0x03
    is_act, hdg_act = _decode_att_sensor_flags(s_desc)

    recs = np.frombuffer(
        body,
        dtype=_get_all_dtype(dtype_cache, "A", endian),
        count=n_ent,
        offset=2,
    )
    epochs = epoch_sec + recs["dt_ms"].astype(np.float64) * 1e-3
    roll = recs["roll"].astype(np.float64) * 0.01
    pitch = recs["pitch"].astype(np.float64) * 0.01
    heave = recs["heave"].astype(np.float64) * 0.01
    hdg_raw = recs["heading"]
    hdg = np.where(
        hdg_raw < _MAX_VALID_HDG_CDEG,
        (hdg_raw.astype(np.float64) * 0.01) % 360.0,
        np.nan,
    )
    att_chunks.setdefault(s_id, []).append((epochs, hdg, roll, pitch, heave))
    att_active_flags[s_id] = is_act
    att_hdg_active_flags[s_id] = hdg_act
    att_source_kind[s_id] = "A"


def _parse_all_net_att(
    body: bytes,
    endian: str,
    epoch_sec: float,
    att_chunks: dict[
        int, list[tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray]]
    ],
    att_active_flags: dict[int, bool],
    att_hdg_active_flags: dict[int, bool],
    att_source_kind: dict[int, str],
) -> None:
    """Parse Network Attitude Velocity (`n`, `0x6E`) datagram body into `att_chunks`."""
    if len(body) < 8:
        return
    n_ent, s_desc_s, _spare = struct.unpack_from(endian + "HbB", body, 0)
    if n_ent <= 0 or s_desc_s == -1:
        return

    s_desc = s_desc_s & 0xFF
    is_act, hdg_act = _decode_att_sensor_flags(s_desc)
    # Only record Network Attitude if it actually supplies active motion/heading
    # channels (velocity-only 0x6e is skipped)
    if not is_act:
        return

    s_id = 2 + ((s_desc >> 4) & 0x01)
    off = 4
    ep_list: list[float] = []
    h_list: list[float] = []
    r_list: list[float] = []
    p_list: list[float] = []
    hv_list: list[float] = []
    entry_fmt = endian + "HhhhHB"
    for _ in range(int(n_ent)):
        if off + 11 > len(body):
            break
        dt_ms, r_i, p_i, hv_i, h_u, nx = struct.unpack_from(entry_fmt, body, off)
        off += 11 + int(nx)
        ep_list.append(epoch_sec + float(dt_ms) * 1e-3)
        r_list.append(float(r_i) * 0.01)
        p_list.append(float(p_i) * 0.01)
        hv_list.append(float(hv_i) * 0.01)
        h_list.append(
            (float(h_u) * 0.01) % 360.0 if h_u < _MAX_VALID_HDG_CDEG else float("nan")
        )
    if not ep_list:
        return

    att_chunks.setdefault(s_id, []).append(
        (
            np.asarray(ep_list, dtype=np.float64),
            np.asarray(h_list, dtype=np.float64),
            np.asarray(r_list, dtype=np.float64),
            np.asarray(p_list, dtype=np.float64),
            np.asarray(hv_list, dtype=np.float64),
        )
    )
    att_active_flags[s_id] = True
    att_hdg_active_flags[s_id] = hdg_act
    att_source_kind[s_id] = "n"


def _parse_all_hdg_h(
    body: bytes,
    endian: str,
    epoch_sec: float,
    dtype_cache: dict[tuple[str, str], np.dtype],
    hdg_h_chunks: list[tuple[np.ndarray, np.ndarray]],
) -> bool:
    """Parse dedicated Heading (`H`, `0x48`) datagram body; return True if active."""
    if len(body) < 6:
        return False
    n_ent = int(struct.unpack_from(endian + "H", body, 0)[0])
    data_end = 2 + n_ent * 4
    if n_ent <= 0 or data_end + 1 > len(body):
        return False

    h_active = int(body[data_end]) != 0
    recs = np.frombuffer(
        body,
        dtype=_get_all_dtype(dtype_cache, "H", endian),
        count=n_ent,
        offset=2,
    )
    epochs = epoch_sec + recs["dt_ms"].astype(np.float64) * 1e-3
    hdg_raw = recs["heading"]
    valid_h = hdg_raw < _MAX_VALID_HDG_CDEG
    if np.any(valid_h):
        hdg_h_chunks.append(
            (
                epochs[valid_h],
                (hdg_raw[valid_h].astype(np.float64) * 0.01) % 360.0,
            )
        )
    return h_active


def _parse_all_xyz88(
    body: bytes,
    endian: str,
    epoch_sec: float,
    cnt: int,
    sys_ser: int,
    dtype_cache: dict[tuple[str, str], np.dtype],
    cov_raw_by_serial: dict[int, list[_AllRawCoverageRow]],
) -> None:
    """Parse XYZ88 (`X`, `0x58`) bathymetry datagram body into raw outer coverage rows."""
    if len(body) < 20:
        return
    hdg_cdeg, _sv_dms, tx_depth_m, n_beams, _n_valid, _fs_hz, _scan_info = (
        struct.unpack_from(endian + "HHfHHfB", body, 0)
    )
    if (
        n_beams < 2
        or hdg_cdeg >= _MAX_VALID_HDG_CDEG
        or 20 + int(n_beams) * 20 > len(body)
    ):
        return

    recs = np.frombuffer(
        body,
        dtype=_get_all_dtype(dtype_cache, "X", endian),
        count=int(n_beams),
        offset=20,
    )
    z = recs["z"].astype(np.float64)
    y = recs["y"].astype(np.float64)
    x = recs["x"].astype(np.float64)
    valid = (
        ((recs["det_info"] & 0x80) == 0)
        & (recs["rt_clean"] >= 0)
        & np.isfinite(x)
        & np.isfinite(y)
        & np.isfinite(z)
        & (np.abs(y) < _MAX_ACROSS_M)
        & (np.abs(z) < _MAX_DEPTH_M)
    )
    min_beams = max(2, int(int(n_beams) * _MIN_VALID_BEAM_RATIO))
    valid_count = int(np.count_nonzero(valid))
    if valid_count < min_beams:
        return

    y_v = y[valid]
    x_v = x[valid]
    z_v = z[valid]
    p_idx, s_idx = _select_outer_swath_indices(y_v)
    tx_d = (
        float(tx_depth_m)
        if np.isfinite(tx_depth_m) and abs(tx_depth_m) < 500.0
        else 0.0
    )
    mean_depth = float(np.mean(z_v + tx_d))
    cov_raw_by_serial.setdefault(int(sys_ser), []).append(
        _AllRawCoverageRow(
            epoch_sec=epoch_sec,
            ping_cnt=int(cnt),
            heading_deg=float(hdg_cdeg) * 0.01,
            port_x=float(x_v[p_idx]),
            port_y=float(y_v[p_idx]),
            stbd_x=float(x_v[s_idx]),
            stbd_y=float(y_v[s_idx]),
            mean_depth_m=mean_depth,
            valid_count=valid_count,
        )
    )


def _parse_all_depth_d(
    body: bytes,
    endian: str,
    em_model: int,
    epoch_sec: float,
    cnt: int,
    sys_ser: int,
    dtype_cache: dict[tuple[str, str], np.dtype],
    cov_raw_by_serial: dict[int, list[_AllRawCoverageRow]],
) -> None:
    """Parse legacy Depth (`D`, `0x44`) datagram body into raw outer coverage rows."""
    if len(body) < 16:
        return
    (
        hdg_cdeg,
        _sv_dms,
        tx_depth_cm,
        max_beams,
        n_valid_b,
        z_res_cm,
        xy_res_cm,
        _fs_or_diff,
    ) = struct.unpack_from(endian + "HHHBBBBH", body, 0)
    data_end = 12 + int(n_valid_b) * 16
    if (
        n_valid_b < 2
        or z_res_cm <= 0
        or xy_res_cm <= 0
        or hdg_cdeg >= _MAX_VALID_HDG_CDEG
        or data_end + 1 > len(body)
    ):
        return

    offset_mult = int(struct.unpack_from("b", body, data_end)[0])
    unsigned_z = em_model in (120, 300)
    recs = np.frombuffer(
        body,
        dtype=_get_all_dtype(dtype_cache, "Du" if unsigned_z else "Ds", endian),
        count=int(n_valid_b),
        offset=12,
    )
    z = recs["z"].astype(np.float64) * (float(z_res_cm) / 100.0)
    y = recs["y"].astype(np.float64) * (float(xy_res_cm) / 100.0)
    x = recs["x"].astype(np.float64) * (float(xy_res_cm) / 100.0)
    valid = (
        np.isfinite(x)
        & np.isfinite(y)
        & np.isfinite(z)
        & (np.abs(y) < _MAX_ACROSS_M)
        & (np.abs(z) < _MAX_DEPTH_M)
    )
    min_beams = max(
        2,
        int(max(int(max_beams), int(n_valid_b)) * _MIN_VALID_BEAM_RATIO),
    )
    valid_count = int(np.count_nonzero(valid))
    if valid_count < min_beams:
        return

    y_v = y[valid]
    x_v = x[valid]
    z_v = z[valid]
    p_idx, s_idx = _select_outer_swath_indices(y_v)
    tx_d = (float(tx_depth_cm) + float(offset_mult) * _DEPTH_D_OFFSET_STEP) / 100.0
    mean_depth = float(np.mean(z_v + tx_d))
    cov_raw_by_serial.setdefault(int(sys_ser), []).append(
        _AllRawCoverageRow(
            epoch_sec=epoch_sec,
            ping_cnt=int(cnt),
            heading_deg=float(hdg_cdeg) * 0.01,
            port_x=float(x_v[p_idx]),
            port_y=float(y_v[p_idx]),
            stbd_x=float(x_v[s_idx]),
            stbd_y=float(y_v[s_idx]),
            mean_depth_m=mean_depth,
            valid_count=valid_count,
        )
    )


def _assemble_all_positions(
    pos_chunks: dict[int, list[tuple[float, float, float, float, float, float]]],
    pos_active_flags: dict[int, bool],
    pos_formats: dict[int, str],
    height_chunks: list[tuple[float, float]],
    installation: KmallInstallationInfo,
    *,
    extract_position: bool,
    resample_1hz: bool,
) -> tuple[dict[int, KmallSensorSeries], np.ndarray, np.ndarray, np.ndarray]:
    """Assemble `.all` position series and return raw active position arrays for coverage."""
    h_t = np.array([], dtype=np.float64)
    h_v = np.array([], dtype=np.float64)
    if height_chunks:
        h_arr = np.asarray(height_chunks, dtype=np.float64)
        h_ord = np.argsort(h_arr[:, 0], kind="mergesort")
        h_arr = h_arr[h_ord]
        keep_h = np.concatenate(([True], np.diff(h_arr[:, 0]) > 0.0))
        h_t = h_arr[keep_h, 0]
        h_v = h_arr[keep_h, 1]

    position_series: dict[int, KmallSensorSeries] = {}
    active_pos_t = np.array([], dtype=np.float64)
    active_pos_lat = np.array([], dtype=np.float64)
    active_pos_lon = np.array([], dtype=np.float64)

    for s_id in sorted(pos_chunks.keys()):
        arr = np.asarray(pos_chunks[s_id], dtype=np.float64)
        is_active = pos_active_flags.get(s_id, s_id == 0)
        fmt = pos_formats.get(s_id, "")
        label = f"POSI_{s_id + 1}" + (f" ({fmt})" if fmt else "")
        installation.position_sensors[s_id] = KmallSensorMeta(
            sensor_id=s_id,
            label=label,
            sensor_format=fmt,
            usage="ACTIVE" if is_active else "PASSIVE",
            is_active=is_active,
        )

        df_raw = (
            pd.DataFrame(
                {
                    "EpochSec": arr[:, 0],
                    "Lat": arr[:, 1],
                    "Lon": arr[:, 2],
                    "SOG": arr[:, 3],
                    "COG": arr[:, 4],
                    "FixQuality": arr[:, 5],
                }
            )
            .sort_values("EpochSec", kind="mergesort")
            .drop_duplicates(subset=["EpochSec"])
            .reset_index(drop=True)
        )

        if is_active or active_pos_t.size == 0:
            active_pos_t = df_raw["EpochSec"].to_numpy(dtype=np.float64)
            active_pos_lat = df_raw["Lat"].to_numpy(dtype=np.float64)
            active_pos_lon = df_raw["Lon"].to_numpy(dtype=np.float64)

        if not extract_position:
            continue

        if is_active and h_t.size > 0:
            h_interp, h_ok = _interp_with_gap_guard(
                df_raw["EpochSec"].to_numpy(dtype=np.float64),
                h_t,
                h_v,
                max_gap_sec=2.0,
            )
            heights = np.where(h_ok, h_interp, 0.0)
        else:
            heights = np.zeros(len(df_raw), dtype=np.float64)
        df_raw.insert(0, "Datetime", pd.to_datetime(df_raw["EpochSec"], unit="s"))
        df_raw["Height"] = heights
        easting, northing, _ = wgs84_to_utm(
            df_raw["Lat"].to_numpy(dtype=float),
            df_raw["Lon"].to_numpy(dtype=float),
        )
        df_raw["Easting"] = easting
        df_raw["Northing"] = northing
        if resample_1hz:
            df_raw = resample_position_1hz(df_raw)

        position_series[s_id] = KmallSensorSeries(
            sensor_id=s_id,
            role="primary" if is_active else "secondary",
            is_active=is_active,
            label=label,
            data=df_raw,
        )

    return position_series, active_pos_t, active_pos_lat, active_pos_lon


def _assemble_all_headings(
    att_chunks: dict[
        int, list[tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray]]
    ],
    att_active_flags: dict[int, bool],
    att_hdg_active_flags: dict[int, bool],
    att_source_kind: dict[int, str],
    hdg_h_chunks: list[tuple[np.ndarray, np.ndarray]],
    hdg_h_active: bool,
    installation: KmallInstallationInfo,
    *,
    resample_1hz: bool,
) -> dict[int, KmallSensorSeries]:
    """Assemble Attitude (`A`/`n`) and dedicated Heading (`H`) series."""
    h_src_t = np.array([], dtype=np.float64)
    h_src_deg = np.array([], dtype=np.float64)
    if hdg_h_chunks:
        ep_h = np.concatenate([c[0] for c in hdg_h_chunks])
        deg_h = np.concatenate([c[1] for c in hdg_h_chunks])
        ord_h = np.argsort(ep_h, kind="mergesort")
        ep_h = ep_h[ord_h]
        deg_h = deg_h[ord_h]
        keep_hh = np.concatenate(([True], np.diff(ep_h) > 0.0))
        h_src_t = ep_h[keep_hh]
        h_src_deg = deg_h[keep_hh]

    heading_series: dict[int, KmallSensorSeries] = {}
    has_active_a = any(
        att_active_flags.get(sid, False) and att_source_kind.get(sid) == "A"
        for sid in att_chunks
    )
    h_merged_into_att = False

    for s_id in sorted(att_chunks.keys()):
        if att_source_kind.get(s_id) == "n" and has_active_a:
            continue
        chunks = att_chunks[s_id]
        epochs = np.concatenate([c[0] for c in chunks])
        hdg = np.concatenate([c[1] for c in chunks])
        roll = np.concatenate([c[2] for c in chunks])
        pitch = np.concatenate([c[3] for c in chunks])
        heave = np.concatenate([c[4] for c in chunks])

        is_active = att_active_flags.get(s_id, s_id == 0)
        hdg_from_att = att_hdg_active_flags.get(s_id, False)
        finite_hdg = np.isfinite(hdg)
        all_zero_hdg = bool(
            np.any(finite_hdg) and np.all(np.abs(hdg[finite_hdg]) < 1e-6)
        )

        # Merge dedicated H (0x48) heading when H is active or A's heading is missing/zero
        merged_h_here = False
        if (
            h_src_t.size > 0
            and is_active
            and (
                not np.any(finite_hdg)
                or all_zero_hdg
                or (hdg_h_active and not hdg_from_att)
            )
        ):
            h_interp, h_ok = _interp_with_gap_guard(
                epochs, h_src_t, h_src_deg, max_gap_sec=2.0, circular_deg=True
            )
            if np.any(h_ok):
                hdg = np.where(h_ok, h_interp, hdg)
                merged_h_here = True
                h_merged_into_att = True

        # Replace remaining NaN headings with 0.0 only if motion channels are valid
        if not np.any(np.isfinite(hdg)):
            hdg = np.zeros_like(epochs)

        df_hdg = (
            pd.DataFrame(
                {
                    "Datetime": pd.to_datetime(epochs, unit="s"),
                    "EpochSec": epochs,
                    "Heading": np.where(np.isfinite(hdg), hdg % 360.0, np.nan),
                    "Roll": roll,
                    "Pitch": pitch,
                    "Heave": heave,
                }
            )
            .sort_values("EpochSec", kind="mergesort")
            .drop_duplicates(subset=["EpochSec"])
            .reset_index(drop=True)
        )
        if resample_1hz:
            df_hdg = resample_heading_1hz(df_hdg)

        src_lbl = "NetAtt" if att_source_kind.get(s_id) == "n" else "ATTI"
        display_idx = (s_id - 1) if src_lbl == "NetAtt" else (s_id + 1)
        label = f"{src_lbl}_{display_idx}" + (" + HDG(H)" if merged_h_here else "")
        installation.attitude_sensors[s_id] = KmallSensorMeta(
            sensor_id=s_id,
            label=label,
            sensor_format=src_lbl,
            usage="ACTIVE" if is_active else "PASSIVE",
            is_active=is_active,
        )
        heading_series[s_id] = KmallSensorSeries(
            sensor_id=s_id,
            role="primary" if is_active else "secondary",
            is_active=is_active,
            label=label,
            data=df_hdg,
        )

    # Expose standalone Heading (H) series when present and not merged (or when no Attitude exists)
    if h_src_t.size > 0 and (not heading_series or not h_merged_into_att):
        h_sid = max(heading_series.keys(), default=-1) + 1
        df_h = pd.DataFrame(
            {
                "Datetime": pd.to_datetime(h_src_t, unit="s"),
                "EpochSec": h_src_t,
                "Heading": h_src_deg % 360.0,
                "Roll": np.zeros_like(h_src_t),
                "Pitch": np.zeros_like(h_src_t),
                "Heave": np.zeros_like(h_src_t),
            }
        )
        if resample_1hz:
            df_h = resample_heading_1hz(df_h)
        is_h_primary = hdg_h_active and not any(
            s.is_active for s in heading_series.values()
        )
        label = "HDG_H (Gyro)"
        installation.attitude_sensors[h_sid] = KmallSensorMeta(
            sensor_id=h_sid,
            label=label,
            sensor_format="H",
            usage="ACTIVE" if is_h_primary else "PASSIVE",
            is_active=is_h_primary,
        )
        heading_series[h_sid] = KmallSensorSeries(
            sensor_id=h_sid,
            role="primary" if is_h_primary else "secondary",
            is_active=is_h_primary,
            label=label,
            data=df_h,
        )

    return heading_series


def _split_sis5_dual_rx(
    cov_raw_by_serial: dict[int, list[_AllRawCoverageRow]],
    rx_serial_to_id: dict[int, int],
) -> dict[int, list[_AllRawCoverageRow]]:
    """Split SIS 5.0 `.kmall -> .all` dual-RX rows sharing a single `sys_serial`."""
    if len(cov_raw_by_serial) != 1:
        return cov_raw_by_serial
    only_ser, only_rows = next(iter(cov_raw_by_serial.items()))
    if len(only_rows) < 4:
        return cov_raw_by_serial

    seen_pairs: dict[tuple[float, int], int] = {}
    dup_pairs = 0
    for row in only_rows:
        pk = (row.epoch_sec, row.ping_cnt)
        c = seen_pairs.get(pk, 0) + 1
        seen_pairs[pk] = c
        if c == 2:
            dup_pairs += 1
    if dup_pairs < max(2, len(only_rows) // 6):
        return cov_raw_by_serial

    port_rows: list[_AllRawCoverageRow] = []
    stbd_rows: list[_AllRawCoverageRow] = []
    for row in only_rows:
        if 0.5 * (row.port_y + row.stbd_y) < 0.0:
            port_rows.append(row)
        else:
            stbd_rows.append(row)
    if not (port_rows and stbd_rows):
        return cov_raw_by_serial

    sec_ser = next(
        (s for s, rid in rx_serial_to_id.items() if rid == 1),
        only_ser + 1000,
    )
    rx_serial_to_id[only_ser] = 0
    rx_serial_to_id[sec_ser] = 1
    return {only_ser: port_rows, sec_ser: stbd_rows}


def _consolidate_all_dual_swath(df_cov: pd.DataFrame) -> pd.DataFrame:
    """Consolidate closely spaced Fore/Aft dual-swath sub-ping pairs when present."""
    if len(df_cov) < 2:
        return df_cov
    dt_arr = np.diff(df_cov["EpochSec"].to_numpy(dtype=np.float64))
    nonneg_dt = dt_arr[dt_arr >= 0.0]
    if nonneg_dt.size < 4:
        return df_cov
    q25 = float(np.quantile(nonneg_dt, 0.25))
    q75 = float(np.quantile(nonneg_dt, 0.75))
    if not (q25 <= 0.12 and q75 > max(0.15, q25 * 2.5)):
        return df_cov

    pair_thresh = min(0.15, max(0.03, q25 * 1.5))
    new_cycle = np.concatenate(([True], dt_arr > pair_thresh))
    orig_ping_cnts = df_cov["PingCnt"].to_numpy(dtype=np.int64)
    cycle_ids = np.cumsum(new_cycle)
    first_pos = np.flatnonzero(new_cycle)
    cycle_ping_map = orig_ping_cnts[first_pos]
    df_out = df_cov.copy()
    df_out["PingCnt"] = cycle_ping_map[cycle_ids - 1]
    return _consolidate_coverage_cycles(
        df_out,
        max_cycle_dt_sec=1.0,
        sum_valid_soundings=False,
    )


def _assemble_all_coverage(
    cov_raw_by_serial: dict[int, list[_AllRawCoverageRow]],
    rx_serial_to_id: dict[int, int],
    active_pos_t: np.ndarray,
    active_pos_lat: np.ndarray,
    active_pos_lon: np.ndarray,
    *,
    log: LogCallback | None,
) -> dict[int, KmallCoverageSeries]:
    """Georeference and consolidate `.all` `X`/`D` coverage series per RX transducer."""
    if not cov_raw_by_serial:
        return {}
    if active_pos_t.size == 0:
        emit_log(
            log,
            "warning",
            "Kongsberg .all coverage: no valid Position (P) datagrams found to georeference XYZ88/Depth swaths.",
        )
        return {}

    cov_raw_by_serial = _split_sis5_dual_rx(cov_raw_by_serial, rx_serial_to_id)

    # Assign deterministic rx_id for any serial not seen in Installation (I)
    next_rx_id = max(rx_serial_to_id.values(), default=-1) + 1
    for ser in sorted(cov_raw_by_serial.keys()):
        if ser not in rx_serial_to_id:
            rx_serial_to_id[ser] = next_rx_id
            next_rx_id += 1

    by_rx: dict[int, tuple[int, list[_AllRawCoverageRow]]] = {}
    for ser, rows in cov_raw_by_serial.items():
        rid = rx_serial_to_id[ser]
        if rid not in by_rx:
            by_rx[rid] = (ser, list(rows))
        else:
            by_rx[rid][1].extend(rows)

    coverage_series: dict[int, KmallCoverageSeries] = {}
    num_rx_found = len(by_rx)
    for rx_id in sorted(by_rx.keys()):
        ser, rows = by_rx[rx_id]
        arr = np.asarray(rows, dtype=np.float64)
        epochs = arr[:, 0]
        ping_cnts = arr[:, 1].astype(np.int64)
        hdgs = arr[:, 2]
        px = arr[:, 3]
        py = arr[:, 4]
        sx = arr[:, 5]
        sy = arr[:, 6]
        depths = arr[:, 7]
        valid_cnts = arr[:, 8].astype(np.int64)

        v_lat, ok_lat = _interp_with_gap_guard(
            epochs, active_pos_t, active_pos_lat, max_gap_sec=5.0
        )
        v_lon, ok_lon = _interp_with_gap_guard(
            epochs, active_pos_t, active_pos_lon, max_gap_sec=5.0
        )
        ok = ok_lat & ok_lon
        if not np.any(ok):
            continue

        p_lat, p_lon = _georeference_local_offsets(
            v_lat[ok], v_lon[ok], hdgs[ok], px[ok], py[ok]
        )
        s_lat, s_lon = _georeference_local_offsets(
            v_lat[ok], v_lon[ok], hdgs[ok], sx[ok], sy[ok]
        )
        py_ok = py[ok]
        sy_ok = sy[ok]

        df_cov = pd.DataFrame(
            {
                "Datetime": pd.to_datetime(epochs[ok], unit="s"),
                "EpochSec": epochs[ok],
                "PingCnt": ping_cnts[ok],
                "SwathPos": np.zeros(int(np.count_nonzero(ok)), dtype=np.int64),
                "PortLat": p_lat,
                "PortLon": p_lon,
                "StbdLat": s_lat,
                "StbdLon": s_lon,
                "PortY_m": py_ok,
                "StbdY_m": sy_ok,
                "PortReachM": np.maximum(0.0, -py_ok),
                "StbdReachM": np.maximum(0.0, sy_ok),
                "SwathWidthM": np.maximum(0.0, sy_ok - py_ok),
                "MeanDepthM": depths[ok],
                "ValidSoundings": valid_cnts[ok],
            }
        )
        df_cov = (
            df_cov.sort_values(["EpochSec", "PingCnt", "SwathPos"], kind="mergesort")
            .drop_duplicates(subset=["EpochSec", "PingCnt"])
            .reset_index(drop=True)
        )
        df_cov = _consolidate_all_dual_swath(df_cov)

        rx_label = _label_rx_transducer(rx_id, num_rx_found, df_cov)
        coverage_series[rx_id] = KmallCoverageSeries(
            rx_id=rx_id,
            label=rx_label,
            data=df_cov,
            serial_number=str(ser) if ser > 0 else "",
        )
        if not df_cov.empty:
            emit_log(
                log,
                "info",
                f"Kongsberg .all coverage [{rx_label}]: {len(df_cov):,} pings, "
                f"median width {float(df_cov['SwathWidthM'].median()):.1f} m, "
                f"median depth {float(df_cov['MeanDepthM'].median()):.1f} m.",
            )
    return coverage_series


def read_all_bundle(
    input_path: Path | list[Path],
    *,
    extract_svp: bool = True,
    extract_position: bool = True,
    extract_heading: bool = True,
    extract_runtime: bool = False,
    extract_coverage: bool = False,
    resample_1hz: bool = True,
    log: LogCallback | None = None,
    progress: ProgressCallback | None = None,
    cancel_event: threading.Event | None = None,
) -> KmallExtractionBundle:
    """Scan one or more Kongsberg `.all` files into a unified ``KmallExtractionBundle``."""
    if isinstance(input_path, list):
        files = sorted(Path(p) for p in input_path)
    else:
        files = discover_all_files(Path(input_path))

    if not files:
        raise FileNotFoundError(f"No .all files found in: {input_path}")

    installation = KmallInstallationInfo()
    svp_casts: list[KmallSvpCast] = []
    seen_svp_keys: set[tuple[object, ...]] = set()

    pos_chunks: dict[int, list[tuple[float, float, float, float, float, float]]] = {}
    pos_active_flags: dict[int, bool] = {}
    pos_formats: dict[int, str] = {}
    pos_null_skipped: dict[int, int] = {}
    height_chunks: list[tuple[float, float]] = []

    att_chunks: dict[
        int, list[tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray]]
    ] = {}
    att_active_flags: dict[int, bool] = {}
    att_hdg_active_flags: dict[int, bool] = {}
    att_source_kind: dict[int, str] = {}

    hdg_h_chunks: list[tuple[np.ndarray, np.ndarray]] = []
    hdg_h_active = False

    cov_raw_by_serial: dict[int, list[_AllRawCoverageRow]] = {}
    rx_serial_to_id: dict[int, int] = {}

    raw_runtime_segments: list[_RawRuntimeSegment] = []
    total_r_packets = 0
    last_global_ping_key: tuple[str, int] | None = None

    date_cache: dict[int, float] = {}
    dtype_cache: dict[tuple[str, str], np.dtype] = {}

    # Coverage georeferencing requires active Position P even if extract_position=False
    need_pos_scan = extract_position or extract_coverage or extract_svp
    store_positions = extract_position or extract_coverage

    total_files = len(files)
    for file_idx, all_path in enumerate(files, start=1):
        check_cancelled(cancel_event)
        file_size = all_path.stat().st_size
        emit_log(
            log,
            "info",
            f"[{file_idx}/{total_files}] Scanning {all_path.name} ({file_size / 1e6:.1f} MB)",
        )
        file_pending_svps: list[KmallSvpCast] = []
        file_first_pos: tuple[float, float] | None = None

        with all_path.open("rb") as fh:
            pos = 0
            endian = "<"
            endian_detected = False
            while pos + 20 <= file_size:
                hdr_info = _read_all_header(
                    fh,
                    pos,
                    file_size,
                    endian,
                    endian_detected,
                    date_cache,
                    all_path.name,
                    log,
                )
                if hdr_info is None:
                    break
                endian = hdr_info.endian
                endian_detected = True

                body_len = hdr_info.dgm_len - 16
                day_epoch = _date_to_midnight_epoch(hdr_info.date_val, date_cache)
                epoch_sec = (
                    day_epoch + float(hdr_info.time_ms) * 1e-3
                    if day_epoch is not None
                    else None
                )
                dgm_type = hdr_info.dgm_type

                if (
                    dgm_type in (_DGM_INSTALL_START, _DGM_INSTALL_STOP)
                    and not installation.system_model
                ):
                    _parse_all_install(
                        fh.read(body_len),
                        endian,
                        hdr_info.em_model,
                        hdr_info.sys_ser,
                        installation,
                        rx_serial_to_id,
                    )

                elif (
                    dgm_type == _DGM_RUNTIME
                    and extract_runtime
                    and epoch_sec is not None
                ):
                    params = _decode_runtime_params(
                        hdr_info.em_model, fh.read(body_len), endian
                    )
                    if params:
                        total_r_packets += 1
                        _record_runtime_state(
                            raw_runtime_segments, params, epoch_sec, all_path.name
                        )

                elif dgm_type == _DGM_SVP and extract_svp:
                    _parse_all_svp(
                        fh.read(body_len),
                        endian,
                        all_path,
                        epoch_sec,
                        date_cache,
                        dtype_cache,
                        file_first_pos,
                        seen_svp_keys,
                        svp_casts,
                        file_pending_svps,
                    )

                elif (
                    dgm_type == _DGM_POSITION
                    and need_pos_scan
                    and epoch_sec is not None
                ):
                    if store_positions or file_first_pos is None:
                        file_first_pos = _parse_all_pos(
                            fh.read(body_len),
                            endian,
                            epoch_sec,
                            store_positions=store_positions,
                            file_first_pos=file_first_pos,
                            file_pending_svps=file_pending_svps,
                            pos_chunks=pos_chunks,
                            pos_active_flags=pos_active_flags,
                            pos_formats=pos_formats,
                            pos_null_skipped=pos_null_skipped,
                        )

                elif (
                    dgm_type == _DGM_HEIGHT
                    and extract_position
                    and epoch_sec is not None
                ):
                    body = fh.read(body_len)
                    if len(body) >= 5:
                        h_cm, _h_type = struct.unpack_from(endian + "iB", body, 0)
                        if abs(h_cm) < 10_000_000:
                            height_chunks.append((epoch_sec, float(h_cm) * 0.01))

                elif (
                    dgm_type == _DGM_ATTITUDE
                    and extract_heading
                    and epoch_sec is not None
                ):
                    _parse_all_att_a(
                        fh.read(body_len),
                        endian,
                        epoch_sec,
                        dtype_cache,
                        att_chunks,
                        att_active_flags,
                        att_hdg_active_flags,
                        att_source_kind,
                    )

                elif (
                    dgm_type == _DGM_NET_ATTITUDE
                    and extract_heading
                    and epoch_sec is not None
                ):
                    _parse_all_net_att(
                        fh.read(body_len),
                        endian,
                        epoch_sec,
                        att_chunks,
                        att_active_flags,
                        att_hdg_active_flags,
                        att_source_kind,
                    )

                elif (
                    dgm_type == _DGM_HEADING
                    and extract_heading
                    and epoch_sec is not None
                ):
                    if _parse_all_hdg_h(
                        fh.read(body_len), endian, epoch_sec, dtype_cache, hdg_h_chunks
                    ):
                        hdg_h_active = True

                elif dgm_type == _DGM_XYZ88 and epoch_sec is not None:
                    if extract_runtime and raw_runtime_segments:
                        last_global_ping_key = _record_runtime_ping(
                            raw_runtime_segments,
                            last_global_ping_key,
                            all_path.name,
                            int(hdr_info.cnt),
                            epoch_sec,
                        )
                    if extract_coverage:
                        _parse_all_xyz88(
                            fh.read(body_len),
                            endian,
                            epoch_sec,
                            hdr_info.cnt,
                            hdr_info.sys_ser,
                            dtype_cache,
                            cov_raw_by_serial,
                        )

                elif dgm_type == _DGM_DEPTH_D and epoch_sec is not None:
                    if extract_runtime and raw_runtime_segments:
                        last_global_ping_key = _record_runtime_ping(
                            raw_runtime_segments,
                            last_global_ping_key,
                            all_path.name,
                            int(hdr_info.cnt),
                            epoch_sec,
                        )
                    if extract_coverage:
                        _parse_all_depth_d(
                            fh.read(body_len),
                            endian,
                            hdr_info.em_model,
                            epoch_sec,
                            hdr_info.cnt,
                            hdr_info.sys_ser,
                            dtype_cache,
                            cov_raw_by_serial,
                        )

                pos += 4 + hdr_info.dgm_len

        if progress:
            progress(int((file_idx / total_files) * 75))

    check_cancelled(cancel_event)

    for s_id, skipped_n in sorted(pos_null_skipped.items()):
        emit_log(
            log,
            "warning",
            f"Kongsberg .all Position sensor ID {s_id}: skipped {skipped_n} null (0.0, 0.0) epoch(s).",
        )

    position_series, active_pos_t, active_pos_lat, active_pos_lon = (
        _assemble_all_positions(
            pos_chunks,
            pos_active_flags,
            pos_formats,
            height_chunks,
            installation,
            extract_position=extract_position,
            resample_1hz=resample_1hz,
        )
    )
    check_cancelled(cancel_event)

    heading_series = _assemble_all_headings(
        att_chunks,
        att_active_flags,
        att_hdg_active_flags,
        att_source_kind,
        hdg_h_chunks,
        hdg_h_active,
        installation,
        resample_1hz=resample_1hz,
    )
    check_cancelled(cancel_event)

    coverage_series = (
        _assemble_all_coverage(
            cov_raw_by_serial,
            rx_serial_to_id,
            active_pos_t,
            active_pos_lat,
            active_pos_lon,
            log=log,
        )
        if extract_coverage
        else {}
    )

    runtime_summary = (
        _build_runtime_summary(raw_runtime_segments, total_iop_packets=total_r_packets)
        if extract_runtime
        else None
    )

    if progress:
        progress(100)

    return KmallExtractionBundle(
        source_files=files,
        installation=installation,
        svp_casts=svp_casts,
        position_series=position_series,
        heading_series=heading_series,
        coverage_series=coverage_series,
        runtime_summary=runtime_summary,
    )
