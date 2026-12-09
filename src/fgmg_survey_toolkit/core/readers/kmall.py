"""Kongsberg KMALL binary reader for SVP (#SVP), Position (#SPO), and Heading/Attitude (#SKM).

Implements fast, seek-based binary datagram parsing following the Kongsberg Maritime
KMALL format specification (EMdgmFormat Rev J) and Val Schmidt's `kmall` Python reader
conventions (https://github.com/valschmidt/kmall, BSD-2-Clause License).

Only target datagrams (#IIP, #SVP, #SPO, #SKM) are unpacked; large bathymetry (#MRZ)
and water-column (#MWC) packets are skipped via `seek()`, achieving ~0.2-0.5 s per
450 MB file with zero extra third-party dependencies.
"""

from __future__ import annotations

import re
import struct
import threading
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

import numpy as np
import pandas as pd

from fgmg_survey_toolkit.core.geodesy import meridian_convergence_array, wgs84_to_utm
from fgmg_survey_toolkit.core.models import (
    LogCallback,
    OperationCancelledError,
    ProgressCallback,
)

# Common 20-byte KMALL datagram header (EMdgmHeader_def)
_HDR_STRUCT = struct.Struct("<I4sBBHII")
# #SVP common header (28 bytes): numBytesCmnPart, numSamples, sensorFormat, time_sec, lat, lon
_SVP_HDR_STRUCT = struct.Struct("<HH4sIdd")
# #SVP point (20 bytes): depth_m, soundVelocity_mPerSec, padding, temp_C, salinity
_SVP_PT_DTYPE = np.dtype(
    [
        ("depth", "<f4"),
        ("sv", "<f4"),
        ("padding", "<u4"),
        ("temp", "<f4"),
        ("salinity", "<f4"),
    ]
)
# #SPO common sensor header (8 bytes): numBytesCmnPart, sensorSystem, sensorStatus, padding
_SPO_CMN_STRUCT = struct.Struct("<HHHH")
# #SPO data block header (40 bytes): time_sec, time_nsec, fixQuality, lat, lon, sog, cog, height
_SPO_DATA_STRUCT = struct.Struct("<IIfddfff")
# #SKM info header (12 bytes)
_SKM_INFO_STRUCT = struct.Struct("<HBBHHHBB")
# First 60 bytes of each KMbinary sample inside #SKM
_KMB_STRUCT = struct.Struct("<4sHHIIIddfffff")

KMALL_POSITION_SENSOR_CHOICES: tuple[str, ...] = (
    "Primary (Active)",
    "Secondary (Passive)",
    "Position System 1 (ID 0)",
    "Position System 2 (ID 1)",
)

KMALL_HEADING_SENSOR_CHOICES: tuple[str, ...] = (
    "Primary (Active)",
    "Secondary (Passive)",
    "Attitude System 1 (ID 0)",
    "Attitude System 2 (ID 1)",
)


def _emit(log: LogCallback | None, level: str, message: str) -> None:
    if log is not None:
        log(level, message)


def _check_cancelled(cancel_event: threading.Event | None) -> None:
    if cancel_event is not None and cancel_event.is_set():
        raise OperationCancelledError("Operation cancelled by user.")


@dataclass(slots=True)
class KmallSensorMeta:
    """Installation metadata parsed from Kongsberg #IIP datagram."""

    sensor_id: int
    label: str
    sensor_format: str = ""
    usage: str = ""
    is_active: bool = False


@dataclass(slots=True)
class KmallInstallationInfo:
    """Summary of echo sounder and installed position/attitude sensors from #IIP."""

    system_model: str = ""
    position_sensors: dict[int, KmallSensorMeta] = field(default_factory=dict)
    attitude_sensors: dict[int, KmallSensorMeta] = field(default_factory=dict)


@dataclass(slots=True)
class KmallSvpCast:
    """Single Sound Velocity Profile extracted from a KMALL #SVP datagram."""

    source_path: Path
    timestamp_utc: datetime | None
    sensor_format: str
    lat: float | None
    lon: float | None
    data: pd.DataFrame

    def dedup_key(self) -> tuple[object, ...]:
        """Return a stable fingerprint to deduplicate repeated #SVP packets across files."""
        ts_key = (
            int(self.timestamp_utc.timestamp())
            if self.timestamp_utc is not None
            else None
        )
        n = len(self.data)
        first_sv = round(float(self.data["SV"].iloc[0]), 3) if n > 0 else 0.0
        last_sv = round(float(self.data["SV"].iloc[-1]), 3) if n > 0 else 0.0
        max_d = round(float(self.data["Depth"].max()), 2) if n > 0 else 0.0
        return (ts_key, n, first_sv, last_sv, max_d)

    def format_asvp(self) -> str:
        """Serialize cast to standard Kongsberg `.asvp` ASCII format."""
        dt_str = (
            self.timestamp_utc.strftime("%Y%m%d%H%M")
            if self.timestamp_utc is not None
            else "197001010000"
        )
        lat_val = self.lat if self.lat is not None else 0.0
        lon_val = self.lon if self.lon is not None else 0.0
        n_pts = len(self.data)
        lines = [
            f"( SoundVelocity  1.0 0 {dt_str} {lat_val:.6f} {lon_val:.6f} "
            f"-1 0 0 {self.sensor_format or 'KMALL'} {n_pts} P )"
        ]
        for depth, sv in zip(
            self.data["Depth"].to_numpy(dtype=float),
            self.data["SV"].to_numpy(dtype=float),
            strict=False,
        ):
            lines.append(f"{depth:.2f} {sv:.2f}")
        return "\n".join(lines) + "\n"


@dataclass(slots=True)
class KmallSensorSeries:
    """Extracted time-series for one KMALL position or attitude/heading sensor."""

    sensor_id: int
    role: str  # "primary" | "secondary" | "sensor_<id>"
    is_active: bool
    label: str
    data: pd.DataFrame


@dataclass(slots=True)
class KmallExtractionBundle:
    """Complete extracted sensor datasets from one or more KMALL files."""

    source_files: list[Path]
    installation: KmallInstallationInfo
    svp_casts: list[KmallSvpCast] = field(default_factory=list)
    position_series: dict[int, KmallSensorSeries] = field(default_factory=dict)
    heading_series: dict[int, KmallSensorSeries] = field(default_factory=dict)


def discover_kmall_files(input_path: Path) -> list[Path]:
    """Return sorted list of `.kmall` files from a single file or recursive folder."""
    path = Path(input_path)
    if path.is_file():
        if path.suffix.lower() != ".kmall":
            raise ValueError(f"Expected a .kmall file, got: {path.name}")
        return [path]
    if path.is_dir():
        return sorted(
            p for p in path.rglob("*") if p.is_file() and p.suffix.lower() == ".kmall"
        )
    raise FileNotFoundError(f"KMALL path not found: {path}")


def _parse_iip_text(text: str) -> KmallInstallationInfo:
    """Parse Kongsberg #IIP installation string for SYSTEM, POSI_*, and ATTI_* metadata."""
    info = KmallInstallationInfo()
    for segment in text.split(","):
        seg = segment.strip()
        if seg.startswith("SYSTEM:"):
            info.system_model = seg.split(":", 1)[1].strip()
        elif seg.startswith("POSI_"):
            match = re.match(r"POSI_(\d+):(.*)", seg)
            if match:
                idx = int(match.group(1)) - 1  # POSI_1 -> sensorSystem 0
                kv = _parse_semicolon_kv(match.group(2))
                usage = kv.get("U", "").upper()
                fmt = kv.get("F", "")
                if usage != "NOT_SET":
                    info.position_sensors[idx] = KmallSensorMeta(
                        sensor_id=idx,
                        label=f"POSI_{idx + 1}" + (f" ({fmt})" if fmt else ""),
                        sensor_format=fmt,
                        usage=usage,
                        is_active=(usage == "ACTIVE"),
                    )
        elif seg.startswith("ATTI_"):
            match = re.match(r"ATTI_(\d+):(.*)", seg)
            if match:
                idx = int(match.group(1)) - 1  # ATTI_1 -> sensorSystem 0
                kv = _parse_semicolon_kv(match.group(2))
                usage = kv.get("U", "").upper()
                fmt = kv.get("F", "")
                if usage != "NOT_SET":
                    info.attitude_sensors[idx] = KmallSensorMeta(
                        sensor_id=idx,
                        label=f"ATTI_{idx + 1}" + (f" ({fmt})" if fmt else ""),
                        sensor_format=fmt,
                        usage=usage,
                        is_active=(usage == "ACTIVE"),
                    )
    return info


def _parse_semicolon_kv(raw: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for token in raw.split(";"):
        if "=" in token:
            k, v = token.split("=", 1)
            out[k.strip()] = v.strip()
    return out


def _make_kmb_dtype(num_bytes_per_sample: int) -> np.dtype:
    """Build a NumPy structured dtype matching KMbinary fields with exact record stride."""
    return np.dtype(
        {
            "names": [
                "time_sec",
                "time_nanosec",
                "status",
                "lat",
                "lon",
                "height",
                "roll",
                "pitch",
                "heading",
                "heave",
            ],
            "formats": [
                "<u4",
                "<u4",
                "<u4",
                "<f8",
                "<f8",
                "<f4",
                "<f4",
                "<f4",
                "<f4",
                "<f4",
            ],
            "offsets": [8, 12, 16, 20, 28, 36, 40, 44, 48, 52],
            "itemsize": num_bytes_per_sample,
        }
    )


def _interpolate_to_1hz_grid(
    timestamps_sec: np.ndarray,
    *,
    max_gap_sec: float = 2.0,
) -> tuple[np.ndarray, np.ndarray]:
    """Return `(valid_grid_sec, sorted_unique_idx)` for whole-second UTC grid points."""
    order = np.argsort(timestamps_sec, kind="mergesort")
    t_sorted = timestamps_sec[order]
    # Keep strictly increasing timestamps
    keep = np.concatenate(([True], np.diff(t_sorted) > 0.0))
    idx_unique = order[keep]
    t_u = timestamps_sec[idx_unique]
    if t_u.size < 2:
        return np.array([], dtype=np.float64), idx_unique

    t_start = np.ceil(t_u[0])
    t_end = np.floor(t_u[-1])
    if t_end < t_start:
        return np.array([], dtype=np.float64), idx_unique

    grid = np.arange(t_start, t_end + 1.0, 1.0, dtype=np.float64)
    # Exclude grid points that fall inside data gaps > max_gap_sec
    right_idx = np.searchsorted(t_u, grid, side="left")
    right_idx = np.clip(right_idx, 1, t_u.size - 1)
    left_idx = right_idx - 1
    dt_span = t_u[right_idx] - t_u[left_idx]
    valid_mask = (grid >= t_u[0]) & (grid <= t_u[-1]) & (dt_span <= max_gap_sec)
    return grid[valid_mask], idx_unique


def resample_position_1hz(
    df: pd.DataFrame, *, max_gap_sec: float = 2.0
) -> pd.DataFrame:
    """Linearly interpolate a KMALL position DataFrame to exact whole-second UTC epochs."""
    if df.empty or len(df) < 2:
        return df.copy()

    t_sec = df["EpochSec"].to_numpy(dtype=np.float64)
    grid, idx_u = _interpolate_to_1hz_grid(t_sec, max_gap_sec=max_gap_sec)
    if grid.size == 0:
        return df.iloc[0:0].copy()

    t_u = t_sec[idx_u]
    out: dict[str, object] = {
        "Datetime": pd.to_datetime(grid, unit="s"),
        "EpochSec": grid,
    }
    for col in ("Lat", "Lon", "Height", "SOG", "FixQuality"):
        if col in df.columns:
            vals = df[col].to_numpy(dtype=np.float64)[idx_u]
            out[col] = np.interp(grid, t_u, vals)
    if "COG" in df.columns:
        cog_rad = np.unwrap(np.deg2rad(df["COG"].to_numpy(dtype=np.float64)[idx_u]))
        out["COG"] = np.rad2deg(np.interp(grid, t_u, cog_rad)) % 360.0

    result = pd.DataFrame(out)
    easting, northing, _ = wgs84_to_utm(
        result["Lat"].to_numpy(dtype=float),
        result["Lon"].to_numpy(dtype=float),
    )
    result["Easting"] = easting
    result["Northing"] = northing
    return result


def resample_heading_1hz(df: pd.DataFrame, *, max_gap_sec: float = 2.0) -> pd.DataFrame:
    """Circularly interpolate KMALL heading/attitude DataFrame to exact whole-second UTC epochs."""
    if df.empty or len(df) < 2:
        return df.copy()

    t_sec = df["EpochSec"].to_numpy(dtype=np.float64)
    grid, idx_u = _interpolate_to_1hz_grid(t_sec, max_gap_sec=max_gap_sec)
    if grid.size == 0:
        return df.iloc[0:0].copy()

    t_u = t_sec[idx_u]
    hdg_rad = np.unwrap(np.deg2rad(df["Heading"].to_numpy(dtype=np.float64)[idx_u]))
    hdg_interp = np.rad2deg(np.interp(grid, t_u, hdg_rad)) % 360.0
    hdg_interp = np.where(hdg_interp >= 360.0 - 1e-12, 0.0, hdg_interp)

    out: dict[str, object] = {
        "Datetime": pd.to_datetime(grid, unit="s"),
        "EpochSec": grid,
        "Heading": hdg_interp,
    }
    for col in ("Roll", "Pitch", "Heave"):
        if col in df.columns:
            vals = df[col].to_numpy(dtype=np.float64)[idx_u]
            out[col] = np.interp(grid, t_u, vals)
    return pd.DataFrame(out)


def read_kmall_bundle(
    input_path: Path | list[Path],
    *,
    extract_svp: bool = True,
    extract_position: bool = True,
    extract_heading: bool = True,
    resample_1hz: bool = True,
    log: LogCallback | None = None,
    progress: ProgressCallback | None = None,
    cancel_event: threading.Event | None = None,
) -> KmallExtractionBundle:
    """Scan one or more `.kmall` files and extract `#IIP`, `#SVP`, `#SPO`, and `#SKM` data."""
    if isinstance(input_path, list):
        files = sorted(Path(p) for p in input_path)
    else:
        files = discover_kmall_files(Path(input_path))

    if not files:
        raise FileNotFoundError(f"No .kmall files found in: {input_path}")

    installation = KmallInstallationInfo()
    svp_casts: list[KmallSvpCast] = []
    seen_svp_keys: set[tuple[object, ...]] = set()

    spo_chunks: dict[
        int, list[tuple[float, float, float, float, float, float, float]]
    ] = {}
    spo_active_flags: dict[int, bool] = {}

    skm_chunks: dict[
        int, list[tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray]]
    ] = {}
    skm_active_flags: dict[int, bool] = {}
    kmb_dtype_cache: dict[int, np.dtype] = {}

    total_files = len(files)
    for file_idx, kmall_path in enumerate(files, start=1):
        _check_cancelled(cancel_event)
        file_size = kmall_path.stat().st_size
        _emit(
            log,
            "info",
            f"[{file_idx}/{total_files}] Scanning {kmall_path.name} ({file_size / 1e6:.1f} MB)",
        )

        with kmall_path.open("rb") as fh:
            pos = 0
            while pos + 20 <= file_size:
                fh.seek(pos)
                hdr = fh.read(20)
                if len(hdr) < 20:
                    break
                num_bytes, dgm_type, _ver, _sys_id, _em_id, h_sec, h_nsec = (
                    _HDR_STRUCT.unpack(hdr)
                )
                if num_bytes < 20 or pos + num_bytes > file_size:
                    _emit(
                        log,
                        "warning",
                        f"Stopping at truncated datagram in {kmall_path.name} (offset {pos}).",
                    )
                    break

                if dgm_type == b"#IIP" and not installation.system_model:
                    body = fh.read(num_bytes - 20)
                    if len(body) > 12:
                        txt = (
                            body[12:]
                            .split(b"\x00", 1)[0]
                            .decode("latin1", errors="replace")
                        )
                        installation = _parse_iip_text(txt)

                elif dgm_type == b"#SVP" and extract_svp:
                    body = fh.read(num_bytes - 20)
                    if len(body) >= _SVP_HDR_STRUCT.size:
                        n_cmn, n_samp, sfmt_b, t_sec, lat, lon = (
                            _SVP_HDR_STRUCT.unpack_from(body, 0)
                        )
                        pts_offset = max(n_cmn, _SVP_HDR_STRUCT.size)
                        pts_bytes = n_samp * _SVP_PT_DTYPE.itemsize
                        if n_samp > 0 and pts_offset + pts_bytes <= len(body):
                            pts = np.frombuffer(
                                body,
                                dtype=_SVP_PT_DTYPE,
                                count=n_samp,
                                offset=pts_offset,
                            )
                            df_svp = pd.DataFrame(
                                {
                                    "Depth": pts["depth"].astype(np.float64),
                                    "SV": pts["sv"].astype(np.float64),
                                    "Temp": pts["temp"].astype(np.float64),
                                    "Salinity": pts["salinity"].astype(np.float64),
                                }
                            )
                            cast = KmallSvpCast(
                                source_path=kmall_path,
                                timestamp_utc=(
                                    datetime.fromtimestamp(t_sec, tz=UTC).replace(
                                        tzinfo=None
                                    )
                                    if t_sec > 0
                                    else None
                                ),
                                sensor_format=sfmt_b.split(b"\x00", 1)[0].decode(
                                    "ascii", errors="replace"
                                ),
                                lat=float(lat)
                                if np.isfinite(lat) and abs(lat) <= 90.0
                                else None,
                                lon=float(lon)
                                if np.isfinite(lon) and abs(lon) <= 180.0
                                else None,
                                data=df_svp,
                            )
                            key = cast.dedup_key()
                            if key not in seen_svp_keys:
                                seen_svp_keys.add(key)
                                svp_casts.append(cast)

                elif dgm_type == b"#SPO" and extract_position:
                    body = fh.read(num_bytes - 20)
                    if len(body) >= _SPO_CMN_STRUCT.size:
                        n_cmn, s_sys, s_stat, _ = _SPO_CMN_STRUCT.unpack_from(body, 0)
                        if n_cmn + _SPO_DATA_STRUCT.size <= len(body):
                            t_s, t_ns, fq, lat, lon, sog, cog, h_ell = (
                                _SPO_DATA_STRUCT.unpack_from(body, n_cmn)
                            )
                            if (
                                np.isfinite(lat)
                                and np.isfinite(lon)
                                and abs(lat) <= 90.0
                                and abs(lon) <= 180.0
                            ):
                                epoch = (
                                    float(t_s) + float(t_ns) * 1e-9
                                    if t_s > 0
                                    else float(h_sec) + float(h_nsec) * 1e-9
                                )
                                spo_chunks.setdefault(int(s_sys), []).append(
                                    (
                                        epoch,
                                        float(lat),
                                        float(lon),
                                        float(h_ell),
                                        float(sog),
                                        float(cog),
                                        float(fq),
                                    )
                                )
                                spo_active_flags[int(s_sys)] = bool(s_stat & 0x0001)

                elif dgm_type == b"#SKM" and extract_heading:
                    body = fh.read(num_bytes - 20)
                    if len(body) >= _SKM_INFO_STRUCT.size:
                        (
                            n_info,
                            s_sys,
                            s_stat,
                            _s_fmt,
                            n_samp,
                            n_bps,
                            _s_cont,
                            _,
                        ) = _SKM_INFO_STRUCT.unpack_from(body, 0)
                        if (
                            n_samp > 0
                            and n_bps >= _KMB_STRUCT.size
                            and n_info + n_samp * n_bps <= len(body)
                        ):
                            dt = kmb_dtype_cache.get(n_bps)
                            if dt is None:
                                dt = _make_kmb_dtype(n_bps)
                                kmb_dtype_cache[n_bps] = dt
                            recs = np.frombuffer(
                                body, dtype=dt, count=n_samp, offset=n_info
                            )
                            epochs = (
                                recs["time_sec"].astype(np.float64)
                                + recs["time_nanosec"].astype(np.float64) * 1e-9
                            )
                            hdg = recs["heading"].astype(np.float64)
                            roll = recs["roll"].astype(np.float64)
                            pitch = recs["pitch"].astype(np.float64)
                            heave = recs["heave"].astype(np.float64)
                            valid = (
                                np.isfinite(epochs) & (epochs > 0.0) & np.isfinite(hdg)
                            )
                            if np.any(valid):
                                skm_chunks.setdefault(int(s_sys), []).append(
                                    (
                                        epochs[valid],
                                        hdg[valid] % 360.0,
                                        roll[valid],
                                        pitch[valid],
                                        heave[valid],
                                    )
                                )
                                skm_active_flags[int(s_sys)] = bool(s_stat & 0x0001)

                pos += num_bytes

        if progress:
            progress(int((file_idx / total_files) * 75))

    _check_cancelled(cancel_event)

    # Assemble Position Series per sensorSystem
    position_series: dict[int, KmallSensorSeries] = {}
    for s_sys in sorted(spo_chunks.keys()):
        rows = spo_chunks[s_sys]
        arr = np.asarray(rows, dtype=np.float64)
        df_pos = pd.DataFrame(
            {
                "Datetime": pd.to_datetime(arr[:, 0], unit="s"),
                "EpochSec": arr[:, 0],
                "Lat": arr[:, 1],
                "Lon": arr[:, 2],
                "Height": arr[:, 3],
                "SOG": arr[:, 4],
                "COG": arr[:, 5],
                "FixQuality": arr[:, 6],
            }
        )
        df_pos = (
            df_pos.sort_values("EpochSec")
            .drop_duplicates(subset=["EpochSec"])
            .reset_index(drop=True)
        )
        easting, northing, _ = wgs84_to_utm(
            df_pos["Lat"].to_numpy(dtype=float),
            df_pos["Lon"].to_numpy(dtype=float),
        )
        df_pos["Easting"] = easting
        df_pos["Northing"] = northing
        if resample_1hz:
            df_pos = resample_position_1hz(df_pos)

        meta = installation.position_sensors.get(s_sys)
        is_active = (
            meta.is_active
            if meta is not None
            else spo_active_flags.get(s_sys, s_sys == 0)
        )
        role = "primary" if is_active else "secondary"
        label = (
            meta.label
            if meta is not None
            else f"Position System {s_sys + 1} (ID {s_sys})"
        )
        position_series[s_sys] = KmallSensorSeries(
            sensor_id=s_sys,
            role=role,
            is_active=is_active,
            label=label,
            data=df_pos,
        )

    _check_cancelled(cancel_event)

    # Assemble Heading / Attitude Series per sensorSystem
    heading_series: dict[int, KmallSensorSeries] = {}
    for s_sys in sorted(skm_chunks.keys()):
        chunks = skm_chunks[s_sys]
        epochs = np.concatenate([c[0] for c in chunks])
        hdg = np.concatenate([c[1] for c in chunks])
        roll = np.concatenate([c[2] for c in chunks])
        pitch = np.concatenate([c[3] for c in chunks])
        heave = np.concatenate([c[4] for c in chunks])
        df_hdg = pd.DataFrame(
            {
                "Datetime": pd.to_datetime(epochs, unit="s"),
                "EpochSec": epochs,
                "Heading": hdg,
                "Roll": roll,
                "Pitch": pitch,
                "Heave": heave,
            }
        )
        df_hdg = (
            df_hdg.sort_values("EpochSec")
            .drop_duplicates(subset=["EpochSec"])
            .reset_index(drop=True)
        )
        if resample_1hz:
            df_hdg = resample_heading_1hz(df_hdg)

        meta = installation.attitude_sensors.get(s_sys)
        is_active = (
            meta.is_active
            if meta is not None
            else skm_active_flags.get(s_sys, s_sys == 0)
        )
        role = "primary" if is_active else "secondary"
        label = (
            meta.label
            if meta is not None
            else f"Attitude System {s_sys + 1} (ID {s_sys})"
        )
        heading_series[s_sys] = KmallSensorSeries(
            sensor_id=s_sys,
            role=role,
            is_active=is_active,
            label=label,
            data=df_hdg,
        )

    if progress:
        progress(100)

    return KmallExtractionBundle(
        source_files=files,
        installation=installation,
        svp_casts=svp_casts,
        position_series=position_series,
        heading_series=heading_series,
    )


def select_kmall_sensor(
    series_map: dict[int, KmallSensorSeries],
    selector: str,
    *,
    kind: str,
) -> KmallSensorSeries:
    """Resolve user sensor selector ('Primary (Active)', 'Secondary (Passive)', or ID) to a series."""
    if not series_map:
        raise ValueError(f"No KMALL {kind} sensor data found in input file(s).")

    sel = selector.strip().lower()
    available_desc = ", ".join(
        f"ID {sid}: {s.label} ({'Primary/Active' if s.is_active else 'Secondary/Passive'}, {len(s.data)} epochs)"
        for sid, s in series_map.items()
    )

    if sel.startswith("primary") or sel == "active":
        for s in series_map.values():
            if s.is_active:
                return s
        return next(iter(series_map.values()))

    if sel.startswith("secondary") or sel == "passive":
        for s in series_map.values():
            if not s.is_active:
                return s
        raise ValueError(
            f"No secondary (passive) KMALL {kind} sensor found. Available: {available_desc}"
        )

    # Match explicit ID (e.g. "Position System 1 (ID 0)" or "0" or "1")
    id_match = re.search(r"id\s*(\d+)", sel)
    if id_match:
        sid = int(id_match.group(1))
        if sid in series_map:
            return series_map[sid]
    elif sel.isdigit():
        sid = int(sel)
        if sid in series_map:
            return series_map[sid]
    elif "system 1" in sel and 0 in series_map:
        return series_map[0]
    elif "system 2" in sel and 1 in series_map:
        return series_map[1]

    raise ValueError(
        f"KMALL {kind} sensor '{selector}' not found. Available: {available_desc}"
    )


def read_kmall_svp_casts(
    kmall_path: Path,
    *,
    log: LogCallback | None = None,
) -> list[KmallSvpCast]:
    """Convenience helper to extract all deduplicated `#SVP` casts from a single `.kmall` file."""
    bundle = read_kmall_bundle(
        kmall_path,
        extract_svp=True,
        extract_position=False,
        extract_heading=False,
        log=log,
    )
    if not bundle.svp_casts:
        raise ValueError(f"No #SVP sound velocity profiles found in: {kmall_path.name}")
    return bundle.svp_casts


def read_kmall_position_df(
    kmall_path: Path,
    *,
    role: str = "Observed",
    sensor: str = "Primary (Active)",
    resample_1hz: bool = True,
    include_geo: bool = False,
    log: LogCallback | None = None,
) -> pd.DataFrame:
    """Read a KMALL `#SPO` position sensor directly into DGNSS Verification DataFrame format."""
    bundle = read_kmall_bundle(
        kmall_path,
        extract_svp=False,
        extract_position=True,
        extract_heading=False,
        resample_1hz=resample_1hz,
        log=log,
    )
    chosen = select_kmall_sensor(bundle.position_series, sensor, kind="position")
    _emit(
        log,
        "info",
        f"Selected KMALL {role} position sensor: {chosen.label} "
        f"({'Active' if chosen.is_active else 'Passive'}, {len(chosen.data)} epochs)",
    )
    df = chosen.data
    out = pd.DataFrame(
        {
            "Datetime": pd.to_datetime(df["Datetime"]),
            f"UTM_EASTING_{role}": df["Easting"].to_numpy(dtype=float),
            f"UTM_NORTHING_{role}": df["Northing"].to_numpy(dtype=float),
        }
    )
    if include_geo:
        lat_arr = df["Lat"].to_numpy(dtype=float)
        lon_arr = df["Lon"].to_numpy(dtype=float)
        conv, _epsg, zone = meridian_convergence_array(lat_arr, lon_arr)
        out[f"LAT_{role}"] = lat_arr
        out[f"LON_{role}"] = lon_arr
        out[f"UTMZONE_{role}"] = zone
        out[f"MERIDIAN_CONVERGENCE_{role}"] = conv
    return out


def read_kmall_heading_df(
    kmall_path: Path,
    *,
    role: str = "Observed",
    sensor: str = "Primary (Active)",
    resample_1hz: bool = True,
    log: LogCallback | None = None,
) -> pd.DataFrame:
    """Read a KMALL `#SKM` heading sensor directly into Heading Verification DataFrame format."""
    bundle = read_kmall_bundle(
        kmall_path,
        extract_svp=False,
        extract_position=False,
        extract_heading=True,
        resample_1hz=resample_1hz,
        log=log,
    )
    chosen = select_kmall_sensor(bundle.heading_series, sensor, kind="heading")
    _emit(
        log,
        "info",
        f"Selected KMALL heading sensor: {chosen.label} "
        f"({'Active' if chosen.is_active else 'Passive'}, {len(chosen.data)} epochs)",
    )
    df = chosen.data
    return pd.DataFrame(
        {
            "Datetime": pd.to_datetime(df["Datetime"]),
            f"HEADING_{role}": df["Heading"].to_numpy(dtype=float),
        }
    )
