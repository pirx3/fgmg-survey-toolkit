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
from datetime import UTC, datetime
from pathlib import Path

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
    _RawRuntimeSegment,
    _select_outer_swath_indices,
    resample_heading_1hz,
    resample_position_1hz,
)

_STX = 0x02
_ETX = 0x03
_INVALID_INT32 = 0x7FFFFFFF
_NULL_COORD_EPS = 1e-9
_MAX_ACROSS_M = 100_000.0
_MAX_DEPTH_M = 20_000.0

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


def discover_all_files(input_path: Path) -> list[Path]:
    """Return sorted list of `.all` files from a single file or recursive folder."""
    path = Path(input_path)
    if path.is_file():
        if path.suffix.lower() != ".all":
            raise ValueError(f"Expected a .all file, got: {path.name}")
        return [path]
    if path.is_dir():
        return sorted(
            p for p in path.rglob("*") if p.is_file() and p.suffix.lower() == ".all"
        )
    raise FileNotFoundError(f"Kongsberg .all path not found: {path}")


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

    # Depth / ping mode, frequency, pulse form, dual swath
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

    # Sector coverage
    params["Sector coverage / Max angle Port (deg)"] = str(max_port_ang)
    params["Sector coverage / Max angle Starboard (deg)"] = str(max_stbd_ang)
    params["Sector coverage / Max coverage Port (m)"] = str(max_port_w)
    params["Sector coverage / Max coverage Starboard (m)"] = str(max_stbd_w)
    bs_idx = beam_spacing_raw & 0x03
    params["Sector coverage / Beam spacing"] = _BEAM_SPACING_LABELS[bs_idx]

    # Transmit & Receive control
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

    # Sound speed source & special modes (sv_src_byte)
    params["Sound velocity at Transducer / Source"] = _SV_SOURCE_LABELS[
        sv_src_byte & 0x03
    ]
    params["Special Mode / Extra detections"] = "On" if (sv_src_byte & 0x10) else "Off"
    params["Special Mode / Sonar mode"] = "On" if (sv_src_byte & 0x20) else "Off"
    params["Special Mode / Passive mode"] = "On" if (sv_src_byte & 0x40) else "Off"
    params["Special Mode / 3D scanning"] = "On" if (sv_src_byte & 0x80) else "Off"

    # Stabilization
    params["Stabilization / Yaw stabilization"] = _YAW_STAB_LABELS[yp_stab & 0x03]
    params["Stabilization / Heading filter"] = _HDG_FILTER_LABELS[(yp_stab >> 2) & 0x03]
    params["Stabilization / Pitch stabilization"] = "On" if (yp_stab & 0x80) else "Off"

    # Filtering (filter1 + filter2)
    params["Filtering / Spike filter"] = _SPIKE_FILTER_LABELS[filter1 & 0x03]
    params["Filtering / Slope filter"] = "On" if (filter1 & 0x04) else "Off"
    params["Filtering / Sector tracking"] = "On" if (filter1 & 0x08) else "Off"
    rg_bits = ((filter1 & 0x80) >> 6) | ((filter1 & 0x10) >> 4)
    rg_label = {0: "Normal", 1: "Large", 2: "Small"}.get(rg_bits, "Normal")
    params["Filtering / Range gate size"] = rg_label
    params["Filtering / Aeration filter"] = "On" if (filter1 & 0x20) else "Off"
    params["Filtering / Interference filter"] = "On" if (filter1 & 0x40) else "Off"

    if em_model != 1002:
        params["Filtering / Penetration filter"] = _PENETRATION_FILTER_LABELS[
            filter2 & 0x03
        ]
        if em_model in (2040, 2045, 3002, 3020):
            params["Filtering / Detect mode"] = _DETECT_MODE_LABELS[
                (filter2 >> 2) & 0x03
            ]
            params["Filtering / Special TVG"] = "On" if (filter2 & 0x40) else "Off"
        params["Filtering / Phase ramp"] = _PHASE_RAMP_LABELS[(filter2 >> 4) & 0x03]
        params["Filtering / Special amp detect"] = "On" if (filter2 & 0x80) else "Off"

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
    in_bounds = (target_t >= src_t[0] - max_gap_sec) & (
        target_t <= src_t[-1] + max_gap_sec
    )
    right_c = np.clip(right, 1, src_t.size - 1)
    left_c = right_c - 1
    dt_span = src_t[right_c] - src_t[left_c]
    # Allow edge extrapolation only within max_gap_sec
    inside_span = (target_t >= src_t[0]) & (target_t <= src_t[-1])
    valid = in_bounds & (~inside_span | (dt_span <= max_gap_sec))

    if circular_deg:
        rad = np.unwrap(np.deg2rad(src_v))
        interp_vals = np.rad2deg(np.interp(target_t, src_t, rad)) % 360.0
    else:
        interp_vals = np.interp(target_t, src_t, src_v)
    return np.where(valid, interp_vals, np.nan), valid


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

    # Position chunks per sensor_id (0=Sys1, 1=Sys2, 2=Sys3)
    pos_chunks: dict[
        int, list[tuple[float, float, float, float, float, float]]
    ] = {}  # (epoch, lat, lon, sog, cog, fix_q)
    pos_active_flags: dict[int, bool] = {}
    pos_formats: dict[int, str] = {}
    pos_null_skipped: dict[int, int] = {}
    height_chunks: list[tuple[float, float]] = []  # (epoch, height_m)

    # Attitude (A / n) chunks per sensor_id
    att_chunks: dict[
        int, list[tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray]]
    ] = {}
    att_active_flags: dict[int, bool] = {}
    att_hdg_active_flags: dict[int, bool] = {}
    att_source_kind: dict[int, str] = {}  # "A" or "n"

    # Dedicated Heading (H) chunks
    hdg_h_chunks: list[tuple[np.ndarray, np.ndarray]] = []
    hdg_h_active = False

    # Raw coverage rows per sys_serial:
    # (epoch, ping_cnt, heading_deg, port_x, port_y, stbd_x, stbd_y, mean_depth_m, valid_count)
    cov_raw_by_serial: dict[
        int, list[tuple[float, int, float, float, float, float, float, float, int]]
    ] = {}
    rx_serial_to_id: dict[int, int] = {}
    rx_serial_names: dict[int, str] = {}

    raw_runtime_segments: list[_RawRuntimeSegment] = []
    total_r_packets = 0
    last_global_ping_key: tuple[str, int] | None = None

    date_cache: dict[int, float] = {}
    dtype_cache: dict[tuple[str, str], np.dtype] = {}

    def _get_dtype(kind: str, endian: str) -> np.dtype:
        key = (kind, endian)
        dt = dtype_cache.get(key)
        if dt is None:
            if kind == "X":
                dt = _make_xyz88_dtype(endian)
            elif kind == "Du":
                dt = _make_depth_d_dtype(endian, unsigned_z=True)
            elif kind == "Ds":
                dt = _make_depth_d_dtype(endian, unsigned_z=False)
            elif kind == "A":
                dt = _make_att_dtype(endian)
            elif kind == "H":
                dt = _make_hdg_dtype(endian)
            else:
                dt = _make_svp_u_dtype(endian)
            dtype_cache[key] = dt
        return dt

    def _record_runtime_ping(fname: str, ping_cnt: int, epoch_sec: float) -> None:
        nonlocal last_global_ping_key
        dt_utc = datetime.fromtimestamp(epoch_sec, tz=UTC).replace(tzinfo=None)
        cur_seg = raw_runtime_segments[-1]
        ping_key = (fname, ping_cnt)
        if ping_key != last_global_ping_key:
            last_global_ping_key = ping_key
            if cur_seg.first_ping is None:
                cur_seg.first_ping = ping_cnt
            cur_seg.last_ping = ping_cnt
            cur_seg.ping_count += 1
        cur_seg.end_utc = max(cur_seg.end_utc, dt_utc)
        if fname not in cur_seg.source_files:
            cur_seg.source_files.append(fname)

    # Coverage georeferencing requires active Position P even if extract_position=False
    need_pos_scan = extract_position or extract_coverage or extract_svp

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
                fh.seek(pos)
                hdr = fh.read(20)
                if len(hdr) < 20:
                    break

                if not endian_detected:
                    (
                        dgm_len,
                        stx,
                        dgm_type,
                        em_model,
                        date_val,
                        time_ms,
                        cnt,
                        sys_ser,
                    ) = _HDR_LE.unpack(hdr)
                    if (
                        stx == _STX
                        and 16 <= dgm_len <= file_size - pos - 4
                        and _date_to_midnight_epoch(date_val, date_cache) is not None
                    ):
                        endian = "<"
                        endian_detected = True
                    else:
                        (
                            dgm_len,
                            stx,
                            dgm_type,
                            em_model,
                            date_val,
                            time_ms,
                            cnt,
                            sys_ser,
                        ) = _HDR_BE.unpack(hdr)
                        if (
                            stx == _STX
                            and 16 <= dgm_len <= file_size - pos - 4
                            and _date_to_midnight_epoch(date_val, date_cache)
                            is not None
                        ):
                            endian = ">"
                            endian_detected = True
                        else:
                            emit_log(
                                log,
                                "warning",
                                f"Stopping at invalid .all header in {all_path.name} (offset {pos}).",
                            )
                            break
                else:
                    hdr_struct = _HDR_LE if endian == "<" else _HDR_BE
                    (
                        dgm_len,
                        stx,
                        dgm_type,
                        em_model,
                        date_val,
                        time_ms,
                        cnt,
                        sys_ser,
                    ) = hdr_struct.unpack(hdr)
                    if stx != _STX or dgm_len < 16 or pos + 4 + dgm_len > file_size:
                        emit_log(
                            log,
                            "warning",
                            f"Stopping at truncated datagram in {all_path.name} (offset {pos}).",
                        )
                        break

                body_len = dgm_len - 16  # excludes 16B header after the 4B length field
                day_epoch = _date_to_midnight_epoch(date_val, date_cache)
                epoch_sec = (
                    day_epoch + float(time_ms) * 1e-3 if day_epoch is not None else None
                )

                # Installation parameters: 'I' (0x49) start or 'i' (0x69) stop
                if dgm_type in (0x49, 0x69) and not installation.system_model:
                    body = fh.read(body_len)
                    if len(body) >= 5:
                        sec_ser = int(struct.unpack_from(endian + "H", body, 0)[0])
                        txt_raw = body[2:-3].split(b"\x00", 1)[0]
                        kv = _parse_all_install_kv(
                            txt_raw.decode("latin1", errors="replace")
                        )
                        stc_val = (
                            int(kv["STC"]) if kv.get("STC", "").isdigit() else None
                        )
                        installation.system_model = _format_em_model(em_model, stc_val)
                        # Map primary & secondary RX system serial numbers
                        if sys_ser > 0:
                            rx_serial_to_id.setdefault(int(sys_ser), 0)
                            r1s = kv.get("R1S", str(sys_ser))
                            rx_serial_names[0] = f"RX1 (S/N {r1s})"
                            installation.rx_transducers[0] = rx_serial_names[0]
                        if sec_ser > 0 and sec_ser != sys_ser:
                            rx_serial_to_id.setdefault(int(sec_ser), 1)
                            r2s = kv.get("R2S", str(sec_ser))
                            rx_serial_names[1] = f"RX2 (S/N {r2s})"
                            installation.rx_transducers[1] = rx_serial_names[1]

                # Runtime parameters: 'R' (0x52)
                elif dgm_type == 0x52 and extract_runtime and epoch_sec is not None:
                    body = fh.read(body_len)
                    params = _decode_runtime_params(em_model, body, endian)
                    if params:
                        total_r_packets += 1
                        dt_utc = datetime.fromtimestamp(epoch_sec, tz=UTC).replace(
                            tzinfo=None
                        )
                        if (
                            raw_runtime_segments
                            and raw_runtime_segments[-1].params == params
                        ):
                            cur_seg = raw_runtime_segments[-1]
                            cur_seg.end_utc = max(cur_seg.end_utc, dt_utc)
                            cur_seg.raw_iop_count += 1
                            if all_path.name not in cur_seg.source_files:
                                cur_seg.source_files.append(all_path.name)
                        else:
                            raw_runtime_segments.append(
                                _RawRuntimeSegment(
                                    params=params,
                                    start_utc=dt_utc,
                                    end_utc=dt_utc,
                                    source_files=[all_path.name],
                                    raw_iop_count=1,
                                )
                            )

                # SVP: 'U' (0x55)
                elif dgm_type == 0x55 and extract_svp:
                    body = fh.read(body_len)
                    if len(body) >= 15:
                        p_date, p_time, n_ent, depth_res_cm = struct.unpack_from(
                            endian + "IIHH", body, 0
                        )
                        if p_time > 86_400:
                            p_time = p_time // 1000
                        pts_bytes = int(n_ent) * 8
                        if (
                            n_ent > 0
                            and depth_res_cm > 0
                            and 12 + pts_bytes <= len(body)
                        ):
                            pts = np.frombuffer(
                                body,
                                dtype=_get_dtype("U", endian),
                                count=int(n_ent),
                                offset=12,
                            )
                            depths = pts["depth"].astype(np.float64) * (
                                float(depth_res_cm) / 100.0
                            )
                            svs = pts["sv"].astype(np.float64) * 0.1
                            valid_pts = (
                                np.isfinite(depths) & np.isfinite(svs) & (svs > 0.0)
                            )
                            if np.any(valid_pts):
                                df_svp = pd.DataFrame(
                                    {
                                        "Depth": depths[valid_pts],
                                        "SV": svs[valid_pts],
                                        "Temp": np.zeros(
                                            int(np.count_nonzero(valid_pts)),
                                            dtype=np.float64,
                                        ),
                                        "Salinity": np.zeros(
                                            int(np.count_nonzero(valid_pts)),
                                            dtype=np.float64,
                                        ),
                                    }
                                )
                                p_day = _date_to_midnight_epoch(int(p_date), date_cache)
                                ts_utc = (
                                    datetime.fromtimestamp(
                                        p_day + float(p_time), tz=UTC
                                    ).replace(tzinfo=None)
                                    if p_day is not None
                                    else (
                                        datetime.fromtimestamp(
                                            epoch_sec, tz=UTC
                                        ).replace(tzinfo=None)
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
                                if key not in seen_svp_keys:
                                    seen_svp_keys.add(key)
                                    svp_casts.append(cast)
                                    if cast.lat is None:
                                        file_pending_svps.append(cast)

                # Position: 'P' (0x50)
                elif dgm_type == 0x50 and need_pos_scan and epoch_sec is not None:
                    # Fast path when only SVP coordinate lookup is needed and already found
                    if (
                        not (extract_position or extract_coverage)
                        and file_first_pos is not None
                    ):
                        pass
                    else:
                        body = fh.read(body_len)
                        if len(body) >= 18:
                            (
                                lat_raw,
                                lon_raw,
                                fix_q_cm,
                                sog_cms,
                                cog_cdeg,
                                _hdg_cdeg,
                                pos_desc,
                                n_in,
                            ) = struct.unpack_from(endian + "iiHHHHBB", body, 0)
                            if lat_raw != _INVALID_INT32 and lon_raw != _INVALID_INT32:
                                lat = float(lat_raw) / 20_000_000.0
                                lon = float(lon_raw) / 10_000_000.0
                                sys_num = int(pos_desc & 0x03)
                                s_id = max(0, sys_num - 1)
                                is_active = bool(pos_desc & 0x80)
                                is_null = (
                                    abs(lat) < _NULL_COORD_EPS
                                    and abs(lon) < _NULL_COORD_EPS
                                )
                                if is_null:
                                    if extract_position or extract_coverage:
                                        pos_null_skipped[s_id] = (
                                            pos_null_skipped.get(s_id, 0) + 1
                                        )
                                elif (
                                    np.isfinite(lat)
                                    and np.isfinite(lon)
                                    and abs(lat) <= 90.0
                                    and abs(lon) <= 180.0
                                ):
                                    if file_first_pos is None and (
                                        is_active or not pos_active_flags
                                    ):
                                        file_first_pos = (lat, lon)
                                        for pending_cast in file_pending_svps:
                                            pending_cast.lat = lat
                                            pending_cast.lon = lon
                                        file_pending_svps.clear()
                                    if extract_position or extract_coverage:
                                        sog = (
                                            float(sog_cms) * 0.01
                                            if sog_cms < 0xFFFF
                                            else 0.0
                                        )
                                        cog = (
                                            float(cog_cdeg) * 0.01
                                            if cog_cdeg < 0xFFFF
                                            else 0.0
                                        )
                                        fq = (
                                            float(fix_q_cm) * 0.01
                                            if fix_q_cm < 0xFFFF
                                            else 0.0
                                        )
                                        pos_chunks.setdefault(s_id, []).append(
                                            (epoch_sec, lat, lon, sog, cog, fq)
                                        )
                                        pos_active_flags[s_id] = is_active
                                        if s_id not in pos_formats and n_in > 0:
                                            raw_in = body[18 : 18 + int(n_in)].decode(
                                                "latin1", errors="replace"
                                            )
                                            fmt = _detect_nmea_format(raw_in)
                                            if fmt:
                                                pos_formats[s_id] = fmt

                # Height: 'h' (0x68)
                elif dgm_type == 0x68 and extract_position and epoch_sec is not None:
                    body = fh.read(body_len)
                    if len(body) >= 5:
                        h_cm, _h_type = struct.unpack_from(endian + "iB", body, 0)
                        if abs(h_cm) < 10_000_000:
                            height_chunks.append((epoch_sec, float(h_cm) * 0.01))

                # Attitude: 'A' (0x41)
                elif dgm_type == 0x41 and extract_heading and epoch_sec is not None:
                    body = fh.read(body_len)
                    if len(body) >= 6:
                        n_ent = int(struct.unpack_from(endian + "H", body, 0)[0])
                        data_end = 2 + n_ent * 12
                        if n_ent > 0 and data_end + 1 <= len(body):
                            s_desc = int(body[data_end])
                            s_id = (s_desc >> 4) & 0x03
                            hdg_act = bool(s_desc & 0x01)
                            roll_act = not bool(s_desc & 0x02)
                            pitch_act = not bool(s_desc & 0x04)
                            heave_act = not bool(s_desc & 0x08)
                            is_act = roll_act or pitch_act or heave_act or hdg_act

                            recs = np.frombuffer(
                                body,
                                dtype=_get_dtype("A", endian),
                                count=n_ent,
                                offset=2,
                            )
                            epochs = epoch_sec + recs["dt_ms"].astype(np.float64) * 1e-3
                            roll = recs["roll"].astype(np.float64) * 0.01
                            pitch = recs["pitch"].astype(np.float64) * 0.01
                            heave = recs["heave"].astype(np.float64) * 0.01
                            hdg_raw = recs["heading"]
                            hdg = np.where(
                                hdg_raw < 36_000,
                                (hdg_raw.astype(np.float64) * 0.01) % 360.0,
                                np.nan,
                            )
                            att_chunks.setdefault(s_id, []).append(
                                (epochs, hdg, roll, pitch, heave)
                            )
                            att_active_flags[s_id] = is_act
                            att_hdg_active_flags[s_id] = hdg_act
                            att_source_kind[s_id] = "A"

                # Network Attitude Velocity: 'n' (0x6E)
                elif dgm_type == 0x6E and extract_heading and epoch_sec is not None:
                    body = fh.read(body_len)
                    if len(body) >= 8:
                        n_ent, s_desc_s, _spare = struct.unpack_from(
                            endian + "HbB", body, 0
                        )
                        if n_ent > 0 and s_desc_s != -1:
                            s_desc = s_desc_s & 0xFF
                            hdg_act = bool(s_desc & 0x01)
                            roll_act = not bool(s_desc & 0x02)
                            pitch_act = not bool(s_desc & 0x04)
                            heave_act = not bool(s_desc & 0x08)
                            is_act = roll_act or pitch_act or heave_act or hdg_act
                            # Only record Network Attitude if it actually supplies active
                            # motion/heading channels (velocity-only 0x6e is skipped)
                            if is_act:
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
                                    dt_ms, r_i, p_i, hv_i, h_u, nx = struct.unpack_from(
                                        entry_fmt, body, off
                                    )
                                    off += 11 + int(nx)
                                    ep_list.append(epoch_sec + float(dt_ms) * 1e-3)
                                    r_list.append(float(r_i) * 0.01)
                                    p_list.append(float(p_i) * 0.01)
                                    hv_list.append(float(hv_i) * 0.01)
                                    h_list.append(
                                        (float(h_u) * 0.01) % 360.0
                                        if h_u < 36_000
                                        else float("nan")
                                    )
                                if ep_list:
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

                # Dedicated Heading: 'H' (0x48)
                elif dgm_type == 0x48 and extract_heading and epoch_sec is not None:
                    body = fh.read(body_len)
                    if len(body) >= 6:
                        n_ent = int(struct.unpack_from(endian + "H", body, 0)[0])
                        data_end = 2 + n_ent * 4
                        if n_ent > 0 and data_end + 1 <= len(body):
                            h_ind = int(body[data_end])
                            if h_ind != 0:
                                hdg_h_active = True
                            recs = np.frombuffer(
                                body,
                                dtype=_get_dtype("H", endian),
                                count=n_ent,
                                offset=2,
                            )
                            epochs = epoch_sec + recs["dt_ms"].astype(np.float64) * 1e-3
                            hdg_raw = recs["heading"]
                            valid_h = hdg_raw < 36_000
                            if np.any(valid_h):
                                hdg_h_chunks.append(
                                    (
                                        epochs[valid_h],
                                        (hdg_raw[valid_h].astype(np.float64) * 0.01)
                                        % 360.0,
                                    )
                                )

                # XYZ 88 bathymetry: 'X' (0x58)
                elif dgm_type == 0x58 and epoch_sec is not None:
                    if extract_runtime and raw_runtime_segments:
                        _record_runtime_ping(all_path.name, int(cnt), epoch_sec)
                    if extract_coverage:
                        body = fh.read(body_len)
                        if len(body) >= 20:
                            (
                                hdg_cdeg,
                                _sv_dms,
                                tx_depth_m,
                                n_beams,
                                _n_valid,
                                _fs_hz,
                                _scan_info,
                            ) = struct.unpack_from(endian + "HHfHHfB", body, 0)
                            if (
                                n_beams >= 2
                                and hdg_cdeg < 36_000
                                and 20 + int(n_beams) * 20 <= len(body)
                            ):
                                recs = np.frombuffer(
                                    body,
                                    dtype=_get_dtype("X", endian),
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
                                min_beams = max(2, int(int(n_beams) * 0.05))
                                valid_count = int(np.count_nonzero(valid))
                                if valid_count >= min_beams:
                                    y_v = y[valid]
                                    x_v = x[valid]
                                    z_v = z[valid]
                                    p_idx, s_idx = _select_outer_swath_indices(y_v)
                                    tx_d = (
                                        float(tx_depth_m)
                                        if np.isfinite(tx_depth_m)
                                        and abs(tx_depth_m) < 500.0
                                        else 0.0
                                    )
                                    mean_depth = float(np.mean(z_v + tx_d))
                                    cov_raw_by_serial.setdefault(
                                        int(sys_ser), []
                                    ).append(
                                        (
                                            epoch_sec,
                                            int(cnt),
                                            float(hdg_cdeg) * 0.01,
                                            float(x_v[p_idx]),
                                            float(y_v[p_idx]),
                                            float(x_v[s_idx]),
                                            float(y_v[s_idx]),
                                            mean_depth,
                                            valid_count,
                                        )
                                    )

                # Legacy Depth datagram fallback: 'D' (0x44)
                elif dgm_type == 0x44 and epoch_sec is not None:
                    if extract_runtime and raw_runtime_segments:
                        _record_runtime_ping(all_path.name, int(cnt), epoch_sec)
                    if extract_coverage:
                        body = fh.read(body_len)
                        if len(body) >= 16:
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
                                n_valid_b >= 2
                                and z_res_cm > 0
                                and xy_res_cm > 0
                                and hdg_cdeg < 36_000
                                and data_end + 1 <= len(body)
                            ):
                                offset_mult = int(
                                    struct.unpack_from("b", body, data_end)[0]
                                )
                                unsigned_z = em_model in (120, 300)
                                recs = np.frombuffer(
                                    body,
                                    dtype=_get_dtype(
                                        "Du" if unsigned_z else "Ds", endian
                                    ),
                                    count=int(n_valid_b),
                                    offset=12,
                                )
                                z = recs["z"].astype(np.float64) * (
                                    float(z_res_cm) / 100.0
                                )
                                y = recs["y"].astype(np.float64) * (
                                    float(xy_res_cm) / 100.0
                                )
                                x = recs["x"].astype(np.float64) * (
                                    float(xy_res_cm) / 100.0
                                )
                                valid = (
                                    np.isfinite(x)
                                    & np.isfinite(y)
                                    & np.isfinite(z)
                                    & (np.abs(y) < _MAX_ACROSS_M)
                                    & (np.abs(z) < _MAX_DEPTH_M)
                                )
                                min_beams = max(
                                    2, int(max(int(max_beams), int(n_valid_b)) * 0.05)
                                )
                                valid_count = int(np.count_nonzero(valid))
                                if valid_count >= min_beams:
                                    y_v = y[valid]
                                    x_v = x[valid]
                                    z_v = z[valid]
                                    p_idx, s_idx = _select_outer_swath_indices(y_v)
                                    tx_d = (
                                        float(tx_depth_cm)
                                        + float(offset_mult) * 65536.0
                                    ) / 100.0
                                    mean_depth = float(np.mean(z_v + tx_d))
                                    cov_raw_by_serial.setdefault(
                                        int(sys_ser), []
                                    ).append(
                                        (
                                            epoch_sec,
                                            int(cnt),
                                            float(hdg_cdeg) * 0.01,
                                            float(x_v[p_idx]),
                                            float(y_v[p_idx]),
                                            float(x_v[s_idx]),
                                            float(y_v[s_idx]),
                                            mean_depth,
                                            valid_count,
                                        )
                                    )

                pos += 4 + dgm_len

        if progress:
            progress(int((file_idx / total_files) * 75))

    check_cancelled(cancel_event)

    for s_id, skipped_n in sorted(pos_null_skipped.items()):
        emit_log(
            log,
            "warning",
            f"Kongsberg .all Position sensor ID {s_id}: skipped {skipped_n} null (0.0, 0.0) epoch(s).",
        )

    # Prepare Height (h) array for interpolation onto active Position
    h_t = np.array([], dtype=np.float64)
    h_v = np.array([], dtype=np.float64)
    if height_chunks:
        h_arr = np.asarray(height_chunks, dtype=np.float64)
        h_ord = np.argsort(h_arr[:, 0], kind="mergesort")
        h_arr = h_arr[h_ord]
        keep_h = np.concatenate(([True], np.diff(h_arr[:, 0]) > 0.0))
        h_t = h_arr[keep_h, 0]
        h_v = h_arr[keep_h, 1]

    # Assemble Position series (also keep raw active pos arrays for XYZ88 georeferencing)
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

        # Sort and deduplicate raw epochs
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

        if extract_position:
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

    check_cancelled(cancel_event)

    # Prepare dedicated Heading (H) series if present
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

    # Assemble Attitude / Heading series
    heading_series: dict[int, KmallSensorSeries] = {}
    has_active_a = any(
        att_active_flags.get(sid, False) and att_source_kind.get(sid) == "A"
        for sid in att_chunks
    )
    h_merged_into_att = False

    for s_id in sorted(att_chunks.keys()):
        # Skip Network Attitude (n) duplicates if Attitude (A) already supplies active motion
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
                h_merged_into_att = True

        # Replace remaining NaN headings with 0.0 only if motion channels are valid
        if not np.any(np.isfinite(hdg)):
            hdg = np.zeros_like(epochs)

        df_hdg = (
            pd.DataFrame(
                {
                    "Datetime": pd.to_datetime(epochs, unit="s"),
                    "EpochSec": epochs,
                    "Heading": np.where(np.isfinite(hdg), hdg % 360.0, 0.0),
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
        label = f"{src_lbl}_{display_idx}" + (
            " + HDG(H)" if h_merged_into_att and is_active else ""
        )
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

    check_cancelled(cancel_event)

    # Assemble MBES Swath Coverage per RX transducer from X (XYZ88) / D (Depth)
    coverage_series: dict[int, KmallCoverageSeries] = {}
    if extract_coverage and cov_raw_by_serial:
        if active_pos_t.size == 0:
            emit_log(
                log,
                "warning",
                "Kongsberg .all coverage: no valid Position (P) datagrams found to georeference XYZ88/Depth swaths.",
            )
        else:
            # Handle SIS 5.0 `.kmall -> .all` dual-RX files where both RX1 (Port) and
            # RX2 (Starboard) share the same `sys_serial` and identical (EpochSec, PingCnt)
            if len(cov_raw_by_serial) == 1:
                only_ser, only_rows = next(iter(cov_raw_by_serial.items()))
                if len(only_rows) >= 4:
                    seen_pairs: dict[tuple[float, int], int] = {}
                    dup_pairs = 0
                    for row in only_rows:
                        pk = (row[0], row[1])
                        c = seen_pairs.get(pk, 0) + 1
                        seen_pairs[pk] = c
                        if c == 2:
                            dup_pairs += 1
                    if dup_pairs >= max(2, len(only_rows) // 6):
                        port_rows = []
                        stbd_rows = []
                        for row in only_rows:
                            center_y = 0.5 * (row[4] + row[6])
                            if center_y < 0.0:
                                port_rows.append(row)
                            else:
                                stbd_rows.append(row)
                        if port_rows and stbd_rows:
                            sec_ser = next(
                                (s for s, rid in rx_serial_to_id.items() if rid == 1),
                                only_ser + 1000,
                            )
                            rx_serial_to_id[only_ser] = 0
                            rx_serial_to_id[sec_ser] = 1
                            cov_raw_by_serial = {
                                only_ser: port_rows,
                                sec_ser: stbd_rows,
                            }

            # Assign deterministic rx_id for any serial not seen in Installation (I)
            next_rx_id = max(rx_serial_to_id.values(), default=-1) + 1
            for ser in sorted(cov_raw_by_serial.keys()):
                if ser not in rx_serial_to_id:
                    rx_serial_to_id[ser] = next_rx_id
                    next_rx_id += 1

            # Group raw rows by rx_id
            by_rx: dict[
                int,
                tuple[
                    int,
                    list[
                        tuple[float, int, float, float, float, float, float, float, int]
                    ],
                ],
            ] = {}
            for ser, rows in cov_raw_by_serial.items():
                rid = rx_serial_to_id[ser]
                if rid not in by_rx:
                    by_rx[rid] = (ser, list(rows))
                else:
                    by_rx[rid][1].extend(rows)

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
                    df_cov.sort_values(
                        ["EpochSec", "PingCnt", "SwathPos"], kind="mergesort"
                    )
                    .drop_duplicates(subset=["EpochSec", "PingCnt"])
                    .reset_index(drop=True)
                )

                # Consolidate closely spaced dual-swath sub-pings if present
                if len(df_cov) >= 2:
                    dt_arr = np.diff(df_cov["EpochSec"].to_numpy(dtype=np.float64))
                    # Dual-swath in .all emits Fore/Aft sub-pings with alternating short/long dt
                    # (short dt can be 0 ms at 1 ms timestamp resolution while ping interval is > 2.5x larger)
                    nonneg_dt = dt_arr[dt_arr >= 0.0]
                    if nonneg_dt.size >= 4:
                        q25 = float(np.quantile(nonneg_dt, 0.25))
                        q75 = float(np.quantile(nonneg_dt, 0.75))
                        if q25 <= 0.12 and q75 > max(0.15, q25 * 2.5):
                            # Group Fore/Aft sub-ping pairs separated by <= pair_thresh
                            pair_thresh = min(0.15, max(0.03, q25 * 1.5))
                            new_cycle = np.concatenate(([True], dt_arr > pair_thresh))
                            orig_ping_cnts = df_cov["PingCnt"].to_numpy(dtype=np.int64)
                            cycle_ids = np.cumsum(new_cycle)
                            # Keep real first PingCnt of each cycle while merging pairs
                            first_pos = np.flatnonzero(new_cycle)
                            cycle_ping_map = orig_ping_cnts[first_pos]
                            df_cov = df_cov.copy()
                            df_cov["PingCnt"] = cycle_ping_map[cycle_ids - 1]
                            df_cov = _consolidate_coverage_cycles(
                                df_cov,
                                max_cycle_dt_sec=1.0,
                                sum_valid_soundings=False,
                            )

                rx_label = f"RX{rx_id + 1}"
                if num_rx_found >= 2 and not df_cov.empty:
                    mean_center_y = float(
                        ((df_cov["PortY_m"] + df_cov["StbdY_m"]) * 0.5).mean()
                    )
                    if mean_center_y < -1.0:
                        rx_label = f"RX{rx_id + 1} (Port)"
                    elif mean_center_y > 1.0:
                        rx_label = f"RX{rx_id + 1} (Starboard)"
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
