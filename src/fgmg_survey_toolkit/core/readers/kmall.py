"""Kongsberg KMALL binary reader for SVP (#SVP), Position (#SPO), Attitude (#SKM), and MBES Coverage (#MRZ).

Implements fast, seek-based binary datagram parsing following the Kongsberg Maritime
KMALL format specification (EMdgmFormat Rev J), Val Schmidt's `kmall` Python reader
conventions (https://github.com/valschmidt/kmall, BSD-2-Clause License), and MB-System's
`mbsys_kmbes.c` / `mbr_kemkmall.c` practices (https://github.com/dwcaress/MB-System) for
dual-swath ping-cycle consolidation and Kongsberg beam-flag filtering.

By default only target datagrams (#IIP, #IOP, #SVP, #SPO, #SKM) are unpacked; large
bathymetry (#MRZ) and water-column (#MWC) packets are skipped via `seek()`, achieving
~0.2-0.5 s per 450 MB file with zero extra third-party dependencies. When
`extract_coverage=True`, `#MRZ` soundings are decoded via vectorized NumPy views to
extract per-RX and combined outer swath limits.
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
    ProgressCallback,
    check_cancelled,
    emit_log,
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
# #MRZ partition header (4 bytes): numOfDgms, dgmNum (EMdgmMpartition_def)
_MRZ_PART_STRUCT = struct.Struct("<HH")
# #MRZ common body part (12 bytes): EMdgmMbody_def
_MRZ_CMN_STRUCT = struct.Struct("<HHBBBBBBBB")
# #MRZ rxInfo block (32 bytes): EMdgmMRZ_rxInfo_def
_MRZ_RXINFO_STRUCT = struct.Struct("<HHHHffffHHHH")
# #MRZ pingInfo offsets (EMdgmMRZ_pingInfo_def, #pragma pack(4))
_MRZ_PINFO_MIN_SIZE = 144
_MRZ_PINFO_TX_SECTORS_OFFSET = 92
_MRZ_PINFO_WATERLEVEL_OFFSET = 108
_MRZ_PINFO_LATLON_OFFSET = 124
# #MRZ sounding record minimum size (EMdgmMRZ_sounding_def, standard = 120 bytes)
_MRZ_SND_MIN_SIZE = 104
_MRZ_MAX_DELTA_DEG = 5.0
_MRZ_MAX_ACROSS_M = 100_000.0
_MRZ_MAX_DEPTH_M = 20_000.0

KMALL_POSITION_SENSOR_CHOICES: tuple[str, ...] = (
    "Primary (Active)",
    "Secondary (Passive)",
    "Position System 1 (ID 0)",
    "Position System 2 (ID 1)",
    "Position System 3 (ID 2)",
)

KMALL_HEADING_SENSOR_CHOICES: tuple[str, ...] = (
    "Primary (Active)",
    "Secondary (Passive)",
    "Attitude System 1 (ID 0)",
    "Attitude System 2 (ID 1)",
)

_NULL_COORD_EPS = 1e-9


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
    rx_transducers: dict[int, str] = field(default_factory=dict)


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
class KmallCoverageSeries:
    """Achieved MBES outer swath coverage limits for one RX transducer (or combined) from `#MRZ`."""

    rx_id: int
    label: str
    data: pd.DataFrame
    serial_number: str = ""


@dataclass(slots=True)
class KmallCoverageStats:
    """Summary statistics for achieved MBES swath coverage of one RX transducer (or combined)."""

    rx_id: int
    label: str
    swath_count: int
    mean_width_m: float
    min_width_m: float
    max_width_m: float
    mean_port_reach_m: float
    max_port_reach_m: float
    mean_stbd_reach_m: float
    max_stbd_reach_m: float
    mean_depth_m: float
    min_depth_m: float
    max_depth_m: float
    coverage_ratio: float | None
    mean_valid_soundings: float
    median_width_m: float = 0.0
    p05_width_m: float = 0.0
    p95_width_m: float = 0.0
    median_depth_m: float = 0.0


def compute_kmall_coverage_stats(
    series: KmallCoverageSeries,
) -> KmallCoverageStats | None:
    """Compute achieved swath width, port/starboard reach, and depth statistics."""
    df = series.data
    if df.empty:
        return None
    widths = pd.to_numeric(df["SwathWidthM"], errors="coerce").to_numpy(dtype=float)
    port_r = pd.to_numeric(df["PortReachM"], errors="coerce").to_numpy(dtype=float)
    stbd_r = pd.to_numeric(df["StbdReachM"], errors="coerce").to_numpy(dtype=float)
    depths = pd.to_numeric(df["MeanDepthM"], errors="coerce").to_numpy(dtype=float)
    valid_snd = (
        pd.to_numeric(df["ValidSoundings"], errors="coerce").to_numpy(dtype=float)
        if "ValidSoundings" in df.columns
        else np.zeros(len(df), dtype=float)
    )
    mask = (
        np.isfinite(widths)
        & np.isfinite(port_r)
        & np.isfinite(stbd_r)
        & np.isfinite(depths)
    )
    if not np.any(mask):
        return None
    w = widths[mask]
    pr = port_r[mask]
    sr = stbd_r[mask]
    d = depths[mask]
    vs = valid_snd[mask]
    mean_w = float(np.mean(w))
    med_w = float(np.median(w))
    p05_w = float(np.percentile(w, 5))
    p95_w = float(np.percentile(w, 95))
    mean_d = float(np.mean(d))
    med_d = float(np.median(d))
    ratio = (mean_w / mean_d) if mean_d > 0.1 else None
    return KmallCoverageStats(
        rx_id=series.rx_id,
        label=series.label,
        swath_count=int(len(w)),
        mean_width_m=mean_w,
        min_width_m=float(np.min(w)),
        max_width_m=float(np.max(w)),
        mean_port_reach_m=float(np.mean(pr)),
        max_port_reach_m=float(np.max(pr)),
        mean_stbd_reach_m=float(np.mean(sr)),
        max_stbd_reach_m=float(np.max(sr)),
        mean_depth_m=mean_d,
        min_depth_m=float(np.min(d)),
        max_depth_m=float(np.max(d)),
        coverage_ratio=ratio,
        mean_valid_soundings=float(np.mean(vs)) if len(vs) > 0 else 0.0,
        median_width_m=med_w,
        p05_width_m=p05_w,
        p95_width_m=p95_w,
        median_depth_m=med_d,
    )


def _consolidate_coverage_cycles(
    df_cov: pd.DataFrame,
    *,
    max_cycle_dt_sec: float = 1.0,
    sum_valid_soundings: bool = False,
) -> pd.DataFrame:
    """Merge `#MRZ` rows belonging to the same ping cycle into one unified outer envelope.

    Uses a monotonic cycle ID (`PingCnt` change or `EpochSec` gap > `max_cycle_dt_sec`)
    so 16-bit `PingCnt` wraparound (65535 -> 0) never merges distant pings.
    """
    if df_cov.empty or len(df_cov) < 2:
        return df_cov.reset_index(drop=True)

    ordered = df_cov.sort_values(
        ["EpochSec", "PingCnt", "SwathPos"], kind="mergesort"
    ).reset_index(drop=True)
    ping_changed = ordered["PingCnt"].ne(ordered["PingCnt"].shift())
    time_jumped = ordered["EpochSec"].diff().fillna(0.0) > max_cycle_dt_sec
    cycle_id = (ping_changed | time_jumped).cumsum()

    if int(cycle_id.nunique()) == len(ordered):
        return ordered

    grouped = ordered.groupby(cycle_id, sort=True)
    port_idx = grouped["PortY_m"].idxmin().to_numpy()
    stbd_idx = grouped["StbdY_m"].idxmax().to_numpy()

    port_y = ordered.loc[port_idx, "PortY_m"].to_numpy(dtype=np.float64)
    stbd_y = ordered.loc[stbd_idx, "StbdY_m"].to_numpy(dtype=np.float64)
    mean_epoch = grouped["EpochSec"].mean().to_numpy(dtype=np.float64)
    valid_snd = (
        grouped["ValidSoundings"].sum().to_numpy(dtype=np.int64)
        if sum_valid_soundings
        else np.rint(
            grouped["ValidSoundings"].mean().to_numpy(dtype=np.float64)
        ).astype(np.int64)
    )

    merged = pd.DataFrame(
        {
            "Datetime": pd.to_datetime(mean_epoch, unit="s"),
            "EpochSec": mean_epoch,
            "PingCnt": grouped["PingCnt"].first().to_numpy(dtype=np.int64),
            "SwathPos": np.zeros(len(mean_epoch), dtype=np.int64),
            "PortLat": ordered.loc[port_idx, "PortLat"].to_numpy(dtype=np.float64),
            "PortLon": ordered.loc[port_idx, "PortLon"].to_numpy(dtype=np.float64),
            "StbdLat": ordered.loc[stbd_idx, "StbdLat"].to_numpy(dtype=np.float64),
            "StbdLon": ordered.loc[stbd_idx, "StbdLon"].to_numpy(dtype=np.float64),
            "PortY_m": port_y,
            "StbdY_m": stbd_y,
            "PortReachM": np.maximum(0.0, -port_y),
            "StbdReachM": np.maximum(0.0, stbd_y),
            "SwathWidthM": np.maximum(0.0, stbd_y - port_y),
            "MeanDepthM": grouped["MeanDepthM"].mean().to_numpy(dtype=np.float64),
            "ValidSoundings": valid_snd,
        }
    )
    return merged.reset_index(drop=True)


def build_combined_coverage_series(
    coverage_series: dict[int, KmallCoverageSeries],
    *,
    max_cycle_dt_sec: float = 0.5,
) -> KmallCoverageSeries | None:
    """Build a unified system-wide swath envelope across all RX heads on dual/multi-RX systems.

    Follows MB-System's `.fnv` / `mbview_nav` convention of combining multi-head pings into
    a single outer Port-to-Starboard swath footprint for line-overlap and holiday QC.
    Returns ``None`` when fewer than two non-empty RX coverage series are present.
    """
    valid_frames = [
        cov.data
        for _rx_id, cov in sorted(coverage_series.items())
        if not cov.data.empty
        and {
            "EpochSec",
            "PingCnt",
            "PortLat",
            "PortLon",
            "StbdLat",
            "StbdLon",
            "PortY_m",
            "StbdY_m",
        }.issubset(cov.data.columns)
    ]
    if len(valid_frames) < 2:
        return None

    combined_raw = pd.concat(valid_frames, ignore_index=True)
    if "SwathPos" not in combined_raw.columns:
        combined_raw["SwathPos"] = 0
    if "MeanDepthM" not in combined_raw.columns:
        combined_raw["MeanDepthM"] = 0.0
    if "ValidSoundings" not in combined_raw.columns:
        combined_raw["ValidSoundings"] = 0

    merged = _consolidate_coverage_cycles(
        combined_raw,
        max_cycle_dt_sec=max_cycle_dt_sec,
        sum_valid_soundings=True,
    )
    if merged.empty:
        return None

    return KmallCoverageSeries(
        rx_id=-1,
        label="Combined (All RX)",
        data=merged,
    )


@dataclass(slots=True)
class KmallRuntimeInterval:
    """One continuous ping/time interval with a constant set of MBS `#IOP` parameters."""

    interval_index: int
    start_utc: datetime
    end_utc: datetime
    first_ping: int | None
    last_ping: int | None
    ping_count: int
    source_files: list[str]
    params: dict[str, str]
    changed_from_prev: dict[str, tuple[str | None, str | None]] = field(
        default_factory=dict
    )
    raw_iop_count: int = 1


@dataclass(slots=True)
class KmallRuntimeSummary:
    """Aggregated Kongsberg `#IOP` runtime parameter timeline across one or more KMALL files."""

    intervals: list[KmallRuntimeInterval]
    all_param_keys: list[str]
    constant_params: dict[str, str]
    changing_param_keys: list[str]
    total_iop_packets: int
    total_pings: int
    first_ping: int | None
    last_ping: int | None
    start_utc: datetime | None
    end_utc: datetime | None
    collapsed_zero_ping_states: int = 0


@dataclass(slots=True)
class KmallExtractionBundle:
    """Complete extracted sensor datasets from one or more KMALL files."""

    source_files: list[Path]
    installation: KmallInstallationInfo
    svp_casts: list[KmallSvpCast] = field(default_factory=list)
    position_series: dict[int, KmallSensorSeries] = field(default_factory=dict)
    heading_series: dict[int, KmallSensorSeries] = field(default_factory=dict)
    coverage_series: dict[int, KmallCoverageSeries] = field(default_factory=dict)
    runtime_summary: KmallRuntimeSummary | None = None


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
        elif seg.startswith("TRAI_RX"):
            match = re.match(r"TRAI_RX(\d+):(.*)", seg)
            if match:
                idx = int(match.group(1)) - 1  # TRAI_RX1 -> rxTransducerInd 0
                kv = _parse_semicolon_kv(match.group(2))
                serial = kv.get("S", "")
                info.rx_transducers[idx] = (
                    f"RX{idx + 1} (S/N {serial})" if serial else f"RX{idx + 1}"
                )
    return info


def _parse_semicolon_kv(raw: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for token in raw.split(";"):
        if "=" in token:
            k, v = token.split("=", 1)
            out[k.strip()] = v.strip()
    return out


def parse_iop_text(text: str) -> dict[str, str]:
    """Parse Kongsberg `#IOP` runtime parameter text into ordered `Section / Key -> Value` pairs."""
    section = ""
    params: dict[str, str] = {}
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            section = ""
            continue
        if ":" in line:
            key, val = line.split(":", 1)
            key_clean = key.strip()
            val_clean = val.strip()
            if not key_clean:
                continue
            full_key = f"{section} / {key_clean}" if section else key_clean
            params[full_key] = val_clean
        else:
            section = line
    return params


@dataclass(slots=True)
class _RawRuntimeSegment:
    params: dict[str, str]
    start_utc: datetime
    end_utc: datetime
    first_ping: int | None = None
    last_ping: int | None = None
    ping_count: int = 0
    source_files: list[str] = field(default_factory=list)
    raw_iop_count: int = 1


def _build_runtime_summary(
    raw_segments: list[_RawRuntimeSegment],
    *,
    total_iop_packets: int,
) -> KmallRuntimeSummary | None:
    """Collapse zero-ping transient `#IOP` bursts, merge identical states, and compute diffs."""
    if not raw_segments:
        return None

    total_pings = sum(seg.ping_count for seg in raw_segments)
    collapsed_zero_ping = 0

    if total_pings > 0:
        effective: list[_RawRuntimeSegment] = []
        pending_iop_count = 0
        for seg in raw_segments:
            if seg.ping_count == 0:
                collapsed_zero_ping += 1
                pending_iop_count += seg.raw_iop_count
                continue
            seg_copy = _RawRuntimeSegment(
                params=seg.params,
                start_utc=seg.start_utc,
                end_utc=seg.end_utc,
                first_ping=seg.first_ping,
                last_ping=seg.last_ping,
                ping_count=seg.ping_count,
                source_files=list(seg.source_files),
                raw_iop_count=seg.raw_iop_count + pending_iop_count,
            )
            pending_iop_count = 0
            if effective and effective[-1].params == seg_copy.params:
                prev = effective[-1]
                prev.end_utc = max(prev.end_utc, seg_copy.end_utc)
                if prev.first_ping is None:
                    prev.first_ping = seg_copy.first_ping
                if seg_copy.last_ping is not None:
                    prev.last_ping = seg_copy.last_ping
                prev.ping_count += seg_copy.ping_count
                prev.raw_iop_count += seg_copy.raw_iop_count
                for fname in seg_copy.source_files:
                    if fname not in prev.source_files:
                        prev.source_files.append(fname)
            else:
                effective.append(seg_copy)
        if not effective:
            effective = [raw_segments[-1]]
    else:
        # No #MRZ pings in file(s): preserve every distinct #IOP state chronologically
        effective = []
        for seg in raw_segments:
            if effective and effective[-1].params == seg.params:
                prev = effective[-1]
                prev.end_utc = max(prev.end_utc, seg.end_utc)
                prev.raw_iop_count += seg.raw_iop_count
                for fname in seg.source_files:
                    if fname not in prev.source_files:
                        prev.source_files.append(fname)
            else:
                effective.append(seg)

    all_keys: list[str] = []
    seen_keys: set[str] = set()
    for seg in effective:
        for key in seg.params:
            if key not in seen_keys:
                seen_keys.add(key)
                all_keys.append(key)

    intervals: list[KmallRuntimeInterval] = []
    prev_params: dict[str, str] | None = None
    for idx, seg in enumerate(effective, start=1):
        changed: dict[str, tuple[str | None, str | None]] = {}
        if prev_params is not None:
            for key in all_keys:
                old_v = prev_params.get(key)
                new_v = seg.params.get(key)
                if old_v != new_v:
                    changed[key] = (old_v, new_v)
        intervals.append(
            KmallRuntimeInterval(
                interval_index=idx,
                start_utc=seg.start_utc,
                end_utc=seg.end_utc,
                first_ping=seg.first_ping,
                last_ping=seg.last_ping,
                ping_count=seg.ping_count,
                source_files=seg.source_files,
                params=seg.params,
                changed_from_prev=changed,
                raw_iop_count=seg.raw_iop_count,
            )
        )
        prev_params = seg.params

    constant_params: dict[str, str] = {}
    changing_keys: list[str] = []
    for key in all_keys:
        vals = {iv.params.get(key) for iv in intervals}
        if len(vals) == 1:
            only_val = intervals[0].params.get(key)
            if only_val is not None:
                constant_params[key] = only_val
        else:
            changing_keys.append(key)

    first_pings = [iv.first_ping for iv in intervals if iv.first_ping is not None]
    last_pings = [iv.last_ping for iv in intervals if iv.last_ping is not None]

    return KmallRuntimeSummary(
        intervals=intervals,
        all_param_keys=all_keys,
        constant_params=constant_params,
        changing_param_keys=changing_keys,
        total_iop_packets=total_iop_packets,
        total_pings=sum(iv.ping_count for iv in intervals),
        first_ping=first_pings[0] if first_pings else None,
        last_ping=last_pings[-1] if last_pings else None,
        start_utc=intervals[0].start_utc if intervals else None,
        end_utc=intervals[-1].end_utc if intervals else None,
        collapsed_zero_ping_states=collapsed_zero_ping,
    )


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


def _make_mrz_sounding_dtype(num_bytes_per_sounding: int) -> np.dtype:
    """Build a NumPy structured dtype for EMdgmMRZ_sounding_def with exact stride."""
    names = [
        "detection_type",
        "detection_method",
        "rejection_info1",
        "delta_lat",
        "delta_lon",
        "z",
        "y",
    ]
    formats = ["u1", "u1", "u1", "<f4", "<f4", "<f4", "<f4"]
    offsets = [3, 4, 5, 88, 92, 96, 100]
    if num_bytes_per_sounding >= 113:
        names.append("rt_clean_info")
        formats.append("i1")
        offsets.append(112)
    return np.dtype(
        {
            "names": names,
            "formats": formats,
            "offsets": offsets,
            "itemsize": num_bytes_per_sounding,
        }
    )


def _select_outer_swath_indices(y_v: np.ndarray) -> tuple[int, int]:
    """Return `(port_idx, stbd_idx)` into `y_v`, trimming isolated outer stray beams.

    For swaths with at least 10 valid soundings, steps inward past isolated outer
    beams separated by an anomalous across-track gap (`> max(15 m, 8 * median_spacing)`)
    from the coherent swath body.
    """
    n = int(y_v.size)
    if n < 10:
        return int(np.argmin(y_v)), int(np.argmax(y_v))

    order = np.argsort(y_v)
    y_sorted = y_v[order]
    spacing = np.diff(y_sorted)
    med_spacing = max(0.25, float(np.median(spacing)))
    max_outer_gap = max(15.0, 8.0 * med_spacing)
    outer_check = min(8, n // 10)

    left = 0
    if outer_check > 0:
        port_gaps = np.nonzero(spacing[:outer_check] > max_outer_gap)[0]
        if port_gaps.size > 0:
            left = int(port_gaps[-1]) + 1

    right = n - 1
    if outer_check > 0:
        tail_start = len(spacing) - outer_check
        stbd_gaps = np.nonzero(spacing[tail_start:] > max_outer_gap)[0]
        if stbd_gaps.size > 0:
            right = int(tail_start + stbd_gaps[0])

    if left >= right:
        left = 0
        right = n - 1

    return int(order[left]), int(order[right])


def _parse_mrz_coverage_payload(
    payload: bytes,
    epoch_sec: float,
    mrz_dtype_cache: dict[int, np.dtype],
) -> (
    tuple[
        int,
        tuple[
            float,
            int,
            int,
            float,
            float,
            float,
            float,
            float,
            float,
            float,
            float,
            float,
            float,
            int,
        ],
    ]
    | None
):
    """Decode outer Port/Starboard achieved coverage from a reassembled `#MRZ` payload.

    Uses only valid normal bottom detections (`detectionType == 0` and
    `detectionMethod > 0`), excluding extra (`1`) and rejected (`2`) soundings.
    """
    if len(payload) < _MRZ_CMN_STRUCT.size:
        return None

    (
        num_cmn,
        ping_cnt,
        _rx_fans,
        _rx_fan_idx,
        _swaths,
        swath_pos,
        _tx_ind,
        rx_ind,
        _num_rx,
        _algo,
    ) = _MRZ_CMN_STRUCT.unpack_from(payload, 0)

    pinfo_off = max(int(num_cmn), _MRZ_CMN_STRUCT.size)
    if pinfo_off + _MRZ_PINFO_MIN_SIZE > len(payload):
        return None

    num_info = int(struct.unpack_from("<H", payload, pinfo_off)[0])
    if num_info < _MRZ_PINFO_MIN_SIZE or pinfo_off + num_info > len(payload):
        return None

    num_tx_sectors, num_bytes_per_tx_sector = struct.unpack_from(
        "<HH", payload, pinfo_off + _MRZ_PINFO_TX_SECTORS_OFFSET
    )
    z_waterline = float(
        struct.unpack_from("<f", payload, pinfo_off + _MRZ_PINFO_WATERLEVEL_OFFSET)[0]
    )
    if not np.isfinite(z_waterline) or abs(z_waterline) > 500.0:
        z_waterline = 0.0

    ping_lat, ping_lon = struct.unpack_from(
        "<dd", payload, pinfo_off + _MRZ_PINFO_LATLON_OFFSET
    )
    if (
        not (np.isfinite(ping_lat) and np.isfinite(ping_lon))
        or abs(ping_lat) > 90.0
        or abs(ping_lon) > 180.0
        or (abs(ping_lat) < _NULL_COORD_EPS and abs(ping_lon) < _NULL_COORD_EPS)
    ):
        return None

    rxinfo_off = (
        pinfo_off + num_info + int(num_tx_sectors) * int(num_bytes_per_tx_sector)
    )
    if rxinfo_off + _MRZ_RXINFO_STRUCT.size > len(payload):
        return None

    (
        num_rx_info,
        num_snd_main,
        _num_snd_valid,
        num_bps,
        _wc_sr,
        _si_sr,
        _bs_n,
        _bs_o,
        _ex_alarm,
        num_extra_det,
        num_extra_cls,
        num_bpc,
    ) = _MRZ_RXINFO_STRUCT.unpack_from(payload, rxinfo_off)

    if num_bps < _MRZ_SND_MIN_SIZE or num_snd_main <= 0:
        return None

    snd_off = (
        rxinfo_off
        + max(int(num_rx_info), _MRZ_RXINFO_STRUCT.size)
        + int(num_extra_cls) * int(num_bpc)
    )
    if snd_off >= len(payload):
        return None

    total_snd = int(num_snd_main) + int(num_extra_det)
    avail_snd = (len(payload) - snd_off) // int(num_bps)
    n_read = min(total_snd, avail_snd)
    if n_read < 2:
        return None

    dt = mrz_dtype_cache.get(int(num_bps))
    if dt is None:
        dt = _make_mrz_sounding_dtype(int(num_bps))
        mrz_dtype_cache[int(num_bps)] = dt

    recs = np.frombuffer(payload, dtype=dt, count=n_read, offset=snd_off)
    y = recs["y"].astype(np.float64)
    z = recs["z"].astype(np.float64)
    dlat = recs["delta_lat"].astype(np.float64)
    dlon = recs["delta_lon"].astype(np.float64)

    valid = (
        (recs["detection_type"] == 0)
        & (recs["detection_method"] > 0)
        & (recs["rejection_info1"] == 0)
        & np.isfinite(y)
        & np.isfinite(z)
        & np.isfinite(dlat)
        & np.isfinite(dlon)
        & (np.abs(y) < _MRZ_MAX_ACROSS_M)
        & (np.abs(z) < _MRZ_MAX_DEPTH_M)
        & (np.abs(dlat) < _MRZ_MAX_DELTA_DEG)
        & (np.abs(dlon) < _MRZ_MAX_DELTA_DEG)
    )
    if recs.dtype.names is not None and "rt_clean_info" in recs.dtype.names:
        valid &= recs["rt_clean_info"] == 0

    min_beams = max(2, int(num_snd_main * 0.05))
    valid_count = int(np.count_nonzero(valid))
    if valid_count < min_beams:
        return None

    y_v = y[valid]
    z_v = z[valid]
    dlat_v = dlat[valid]
    dlon_v = dlon[valid]

    port_idx, stbd_idx = _select_outer_swath_indices(y_v)
    port_lat = float(ping_lat + dlat_v[port_idx])
    port_lon = float(ping_lon + dlon_v[port_idx])
    stbd_lat = float(ping_lat + dlat_v[stbd_idx])
    stbd_lon = float(ping_lon + dlon_v[stbd_idx])
    if (
        abs(port_lat) > 90.0
        or abs(stbd_lat) > 90.0
        or abs(port_lon) > 180.0
        or abs(stbd_lon) > 180.0
    ):
        return None

    port_y = float(y_v[port_idx])
    stbd_y = float(y_v[stbd_idx])
    port_reach = max(0.0, -port_y)
    stbd_reach = max(0.0, stbd_y)
    swath_width = max(0.0, stbd_y - port_y)
    mean_depth = float(np.mean(z_v - z_waterline))

    return (
        int(rx_ind),
        (
            epoch_sec,
            int(ping_cnt),
            int(swath_pos),
            port_lat,
            port_lon,
            stbd_lat,
            stbd_lon,
            port_y,
            stbd_y,
            port_reach,
            stbd_reach,
            swath_width,
            mean_depth,
            valid_count,
        ),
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
    extract_runtime: bool = False,
    extract_coverage: bool = False,
    resample_1hz: bool = True,
    log: LogCallback | None = None,
    progress: ProgressCallback | None = None,
    cancel_event: threading.Event | None = None,
) -> KmallExtractionBundle:
    """Scan one or more `.kmall` files and extract `#IIP`, `#IOP`, `#SVP`, `#SPO`, `#SKM`, and optional `#MRZ` coverage."""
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
    spo_null_skipped: dict[int, int] = {}

    skm_chunks: dict[
        int, list[tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray]]
    ] = {}
    skm_active_flags: dict[int, bool] = {}
    kmb_dtype_cache: dict[int, np.dtype] = {}

    mrz_cov_chunks: dict[
        int,
        list[
            tuple[
                float,
                int,
                int,
                float,
                float,
                float,
                float,
                float,
                float,
                float,
                float,
                float,
                float,
                int,
            ]
        ],
    ] = {}
    mrz_dtype_cache: dict[int, np.dtype] = {}

    raw_runtime_segments: list[_RawRuntimeSegment] = []
    total_iop_packets = 0
    last_global_ping_key: tuple[str, int] | None = None

    def _record_runtime_ping(
        fname: str, ping_cnt: int, h_sec_val: int, h_nsec_val: int
    ) -> None:
        nonlocal last_global_ping_key
        dt_utc = datetime.fromtimestamp(
            float(h_sec_val) + float(h_nsec_val) * 1e-9, tz=UTC
        ).replace(tzinfo=None)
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

    total_files = len(files)
    for file_idx, kmall_path in enumerate(files, start=1):
        check_cancelled(cancel_event)
        file_size = kmall_path.stat().st_size
        emit_log(
            log,
            "info",
            f"[{file_idx}/{total_files}] Scanning {kmall_path.name} ({file_size / 1e6:.1f} MB)",
        )
        mrz_inflight: dict[
            tuple[int, int, int, int], tuple[float, dict[int, bytes]]
        ] = {}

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
                    emit_log(
                        log,
                        "warning",
                        f"Stopping at truncated datagram in {kmall_path.name} (offset {pos}).",
                    )
                    break

                if dgm_type == b"#IIP" and not installation.system_model:
                    body = fh.read(num_bytes - 20)
                    if len(body) > 12:
                        txt_end = max(12, len(body) - 4)
                        txt = (
                            body[12:txt_end]
                            .split(b"\x00", 1)[0]
                            .decode("latin1", errors="replace")
                        )
                        installation = _parse_iip_text(txt)

                elif dgm_type == b"#IOP" and extract_runtime:
                    body = fh.read(num_bytes - 20)
                    if len(body) > 6:
                        txt_end = max(6, len(body) - 4)
                        txt = (
                            body[6:txt_end]
                            .split(b"\x00", 1)[0]
                            .decode("latin1", errors="replace")
                        )
                        params = parse_iop_text(txt)
                        if params:
                            total_iop_packets += 1
                            dt_utc = datetime.fromtimestamp(
                                float(h_sec) + float(h_nsec) * 1e-9, tz=UTC
                            ).replace(tzinfo=None)
                            if (
                                raw_runtime_segments
                                and raw_runtime_segments[-1].params == params
                            ):
                                cur_seg = raw_runtime_segments[-1]
                                cur_seg.end_utc = max(cur_seg.end_utc, dt_utc)
                                cur_seg.raw_iop_count += 1
                                if kmall_path.name not in cur_seg.source_files:
                                    cur_seg.source_files.append(kmall_path.name)
                            else:
                                raw_runtime_segments.append(
                                    _RawRuntimeSegment(
                                        params=params,
                                        start_utc=dt_utc,
                                        end_utc=dt_utc,
                                        source_files=[kmall_path.name],
                                        raw_iop_count=1,
                                    )
                                )

                elif dgm_type == b"#MRZ" and (
                    extract_coverage or (extract_runtime and raw_runtime_segments)
                ):
                    if not extract_coverage:
                        peek = fh.read(8)
                        if len(peek) == 8:
                            ping_cnt = int(struct.unpack_from("<H", peek, 6)[0])
                            _record_runtime_ping(
                                kmall_path.name, ping_cnt, h_sec, h_nsec
                            )
                    else:
                        body = fh.read(num_bytes - 20)
                        if len(body) >= 8:
                            num_of_dgms, dgm_num = _MRZ_PART_STRUCT.unpack_from(body, 0)
                            frag = body[4:-4] if len(body) > 8 else b""
                            if (
                                extract_runtime
                                and raw_runtime_segments
                                and dgm_num == 1
                                and len(frag) >= 4
                            ):
                                ping_cnt = int(struct.unpack_from("<H", frag, 2)[0])
                                _record_runtime_ping(
                                    kmall_path.name, ping_cnt, h_sec, h_nsec
                                )

                            full_payload: bytes | None = None
                            epoch_mrz = float(h_sec) + float(h_nsec) * 1e-9
                            if num_of_dgms <= 1:
                                full_payload = frag
                            elif 1 <= dgm_num <= num_of_dgms:
                                pkey = (
                                    int(h_sec),
                                    int(h_nsec),
                                    int(_em_id),
                                    int(num_of_dgms),
                                )
                                entry = mrz_inflight.get(pkey)
                                if entry is None:
                                    part_epoch = epoch_mrz
                                    frags: dict[int, bytes] = {int(dgm_num): frag}
                                    mrz_inflight[pkey] = (part_epoch, frags)
                                else:
                                    part_epoch, frags = entry
                                    if dgm_num == 1:
                                        part_epoch = epoch_mrz
                                        mrz_inflight[pkey] = (part_epoch, frags)
                                    frags[int(dgm_num)] = frag
                                if len(frags) == int(num_of_dgms):
                                    full_payload = b"".join(
                                        frags[k] for k in range(1, int(num_of_dgms) + 1)
                                    )
                                    epoch_mrz = part_epoch
                                    del mrz_inflight[pkey]
                                elif len(mrz_inflight) > 32:
                                    oldest_key = next(iter(mrz_inflight))
                                    del mrz_inflight[oldest_key]

                            if full_payload:
                                parsed_cov = _parse_mrz_coverage_payload(
                                    full_payload,
                                    epoch_mrz,
                                    mrz_dtype_cache,
                                )
                                if parsed_cov is not None:
                                    rx_id, cov_row = parsed_cov
                                    mrz_cov_chunks.setdefault(rx_id, []).append(cov_row)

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
                            is_null_island = (
                                abs(lat) < _NULL_COORD_EPS
                                and abs(lon) < _NULL_COORD_EPS
                            )
                            if is_null_island:
                                spo_null_skipped[int(s_sys)] = (
                                    spo_null_skipped.get(int(s_sys), 0) + 1
                                )
                            elif (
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

    check_cancelled(cancel_event)

    for s_sys, skipped_n in sorted(spo_null_skipped.items()):
        emit_log(
            log,
            "warning",
            f"KMALL #SPO sensor ID {s_sys}: skipped {skipped_n} null (0.0, 0.0) position epoch(s).",
        )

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

    check_cancelled(cancel_event)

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

    # Assemble MBES Swath Coverage Series per RX transducer (#MRZ)
    coverage_series: dict[int, KmallCoverageSeries] = {}
    num_rx_found = len(mrz_cov_chunks)
    for rx_id in sorted(mrz_cov_chunks.keys()):
        cov_rows = mrz_cov_chunks[rx_id]
        df_cov = pd.DataFrame(
            cov_rows,
            columns=[
                "EpochSec",
                "PingCnt",
                "SwathPos",
                "PortLat",
                "PortLon",
                "StbdLat",
                "StbdLon",
                "PortY_m",
                "StbdY_m",
                "PortReachM",
                "StbdReachM",
                "SwathWidthM",
                "MeanDepthM",
                "ValidSoundings",
            ],
        )
        df_cov.insert(0, "Datetime", pd.to_datetime(df_cov["EpochSec"], unit="s"))
        df_cov = (
            df_cov.sort_values(["EpochSec", "PingCnt", "SwathPos"], kind="mergesort")
            .drop_duplicates(subset=["EpochSec", "PingCnt", "SwathPos"])
            .reset_index(drop=True)
        )
        # Consolidate dual-swath sub-pings (SwathPos 0/1) within each ping cycle
        if not df_cov.empty and df_cov["SwathPos"].nunique() > 1:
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
        rx_meta = installation.rx_transducers.get(rx_id, "")
        sn_match = re.search(r"S/N\s+([^\)\s]+)", rx_meta)
        serial_number = sn_match.group(1) if sn_match else ""
        coverage_series[rx_id] = KmallCoverageSeries(
            rx_id=rx_id,
            label=rx_label,
            data=df_cov,
            serial_number=serial_number,
        )
        if not df_cov.empty:
            emit_log(
                log,
                "info",
                f"KMALL #MRZ coverage [{rx_label}]: {len(df_cov):,} swaths, "
                f"mean width {float(df_cov['SwathWidthM'].mean()):.1f} m, "
                f"mean depth {float(df_cov['MeanDepthM'].mean()):.1f} m.",
            )

    runtime_summary = (
        _build_runtime_summary(
            raw_runtime_segments, total_iop_packets=total_iop_packets
        )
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
    elif "system 3" in sel and 2 in series_map:
        return series_map[2]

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
    emit_log(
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
        out[f"Lat_{role}"] = lat_arr
        out[f"Lon_{role}"] = lon_arr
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
    emit_log(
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
