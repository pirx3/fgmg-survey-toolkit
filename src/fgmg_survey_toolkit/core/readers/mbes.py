"""Unified Kongsberg MBES reader dispatcher supporting both `.kmall` and legacy `.all` files."""

from __future__ import annotations

import threading
from pathlib import Path

import pandas as pd

from fgmg_survey_toolkit.core.geodesy import meridian_convergence_array
from fgmg_survey_toolkit.core.models import LogCallback, ProgressCallback, emit_log
from fgmg_survey_toolkit.core.readers.all_reader import read_all_bundle
from fgmg_survey_toolkit.core.readers.kmall import (
    KmallCoverageSeries,
    KmallExtractionBundle,
    KmallInstallationInfo,
    KmallRuntimeInterval,
    KmallRuntimeSummary,
    KmallSensorSeries,
    KmallSvpCast,
    read_kmall_bundle,
    select_kmall_sensor,
)

SUPPORTED_MBES_EXTENSIONS: tuple[str, ...] = (".kmall", ".all")


def is_mbes_file(path: Path) -> bool:
    """Return True if `path` has a supported Kongsberg MBES extension (`.kmall` or `.all`)."""
    return Path(path).suffix.lower() in SUPPORTED_MBES_EXTENSIONS


def discover_mbes_files(input_path: Path) -> list[Path]:
    """Return sorted list of `.kmall` and `.all` files from a file or recursive folder."""
    path = Path(input_path)
    if path.is_file():
        if not is_mbes_file(path):
            raise ValueError(
                f"Expected a Kongsberg .kmall or .all file, got: {path.name}"
            )
        return [path]
    if path.is_dir():
        return sorted(p for p in path.rglob("*") if p.is_file() and is_mbes_file(p))
    raise FileNotFoundError(f"Kongsberg MBES path not found: {path}")


def _merge_runtime_summaries(
    summaries: list[KmallRuntimeSummary | None],
) -> KmallRuntimeSummary | None:
    valid = [s for s in summaries if s is not None and s.intervals]
    if not valid:
        return None
    if len(valid) == 1:
        return valid[0]

    raw_intervals = sorted(
        (iv for s in valid for iv in s.intervals),
        key=lambda iv: (iv.start_utc, iv.end_utc),
    )
    all_keys: list[str] = []
    seen_keys: set[str] = set()
    for iv in raw_intervals:
        for key in iv.params:
            if key not in seen_keys:
                seen_keys.add(key)
                all_keys.append(key)

    intervals: list[KmallRuntimeInterval] = []
    prev_params: dict[str, str] | None = None
    for idx, iv in enumerate(raw_intervals, start=1):
        changed: dict[str, tuple[str | None, str | None]] = {}
        if prev_params is not None:
            for key in all_keys:
                old_v = prev_params.get(key)
                new_v = iv.params.get(key)
                if old_v != new_v:
                    changed[key] = (old_v, new_v)
        intervals.append(
            KmallRuntimeInterval(
                interval_index=idx,
                start_utc=iv.start_utc,
                end_utc=iv.end_utc,
                first_ping=iv.first_ping,
                last_ping=iv.last_ping,
                ping_count=iv.ping_count,
                source_files=list(iv.source_files),
                params=dict(iv.params),
                changed_from_prev=changed,
                raw_iop_count=iv.raw_iop_count,
            )
        )
        prev_params = iv.params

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
        total_iop_packets=sum(s.total_iop_packets for s in valid),
        total_pings=sum(iv.ping_count for iv in intervals),
        first_ping=first_pings[0] if first_pings else None,
        last_ping=last_pings[-1] if last_pings else None,
        start_utc=intervals[0].start_utc,
        end_utc=intervals[-1].end_utc,
        collapsed_zero_ping_states=sum(s.collapsed_zero_ping_states for s in valid),
    )


def _merge_bundles(bundles: list[KmallExtractionBundle]) -> KmallExtractionBundle:
    """Chronologically merge multiple `.kmall` / `.all` extraction bundles."""
    models = [
        b.installation.system_model for b in bundles if b.installation.system_model
    ]
    unique_models: list[str] = []
    for m in models:
        if m not in unique_models:
            unique_models.append(m)

    installation = KmallInstallationInfo(
        system_model=" / ".join(unique_models),
    )
    for b in bundles:
        for pos_id, pos_meta in b.installation.position_sensors.items():
            installation.position_sensors.setdefault(pos_id, pos_meta)
        for att_id, att_meta in b.installation.attitude_sensors.items():
            installation.attitude_sensors.setdefault(att_id, att_meta)
        for rx_id, rx_name in b.installation.rx_transducers.items():
            installation.rx_transducers.setdefault(rx_id, rx_name)

    # Deduplicate SVP casts chronologically
    svp_casts: list[KmallSvpCast] = []
    seen_svp: set[tuple[object, ...]] = set()
    for b in bundles:
        for cast in b.svp_casts:
            key = cast.dedup_key()
            if key not in seen_svp:
                seen_svp.add(key)
                svp_casts.append(cast)
    svp_casts.sort(
        key=lambda c: (
            c.timestamp_utc is None,
            c.timestamp_utc.isoformat() if c.timestamp_utc else "",
        )
    )

    def _merge_sensor_maps(
        maps: list[dict[int, KmallSensorSeries]],
    ) -> dict[int, KmallSensorSeries]:
        merged: dict[int, KmallSensorSeries] = {}
        all_ids = sorted({sid for m in maps for sid in m})
        for sid in all_ids:
            items = [m[sid] for m in maps if sid in m and not m[sid].data.empty]
            if not items:
                continue
            df = pd.concat([it.data for it in items], ignore_index=True)
            if "EpochSec" in df.columns:
                df = (
                    df.sort_values("EpochSec", kind="mergesort")
                    .drop_duplicates(subset=["EpochSec"])
                    .reset_index(drop=True)
                )
            elif "Datetime" in df.columns:
                df = (
                    df.sort_values("Datetime", kind="mergesort")
                    .drop_duplicates(subset=["Datetime"])
                    .reset_index(drop=True)
                )
            first = items[0]
            merged[sid] = KmallSensorSeries(
                sensor_id=sid,
                role=first.role,
                is_active=any(it.is_active for it in items),
                label=first.label,
                data=df,
            )
        return merged

    position_series = _merge_sensor_maps([b.position_series for b in bundles])
    heading_series = _merge_sensor_maps([b.heading_series for b in bundles])

    # Merge coverage series per rx_id
    coverage_series: dict[int, KmallCoverageSeries] = {}
    all_rx_ids = sorted({rid for b in bundles for rid in b.coverage_series})
    for rid in all_rx_ids:
        items = [
            b.coverage_series[rid]
            for b in bundles
            if rid in b.coverage_series and not b.coverage_series[rid].data.empty
        ]
        if not items:
            continue
        df_cov = pd.concat([it.data for it in items], ignore_index=True)
        sort_cols = [
            c for c in ("EpochSec", "PingCnt", "SwathPos") if c in df_cov.columns
        ]
        if sort_cols:
            df_cov = (
                df_cov.sort_values(sort_cols, kind="mergesort")
                .drop_duplicates(subset=sort_cols)
                .reset_index(drop=True)
            )
        first_cov = items[0]
        coverage_series[rid] = KmallCoverageSeries(
            rx_id=rid,
            label=first_cov.label,
            data=df_cov,
            serial_number=first_cov.serial_number,
        )

    source_files = sorted(f for b in bundles for f in b.source_files)
    runtime_summary = _merge_runtime_summaries([b.runtime_summary for b in bundles])

    return KmallExtractionBundle(
        source_files=source_files,
        installation=installation,
        svp_casts=svp_casts,
        position_series=position_series,
        heading_series=heading_series,
        coverage_series=coverage_series,
        runtime_summary=runtime_summary,
    )


def read_mbes_bundle(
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
    """Scan Kongsberg `.kmall` and/or legacy `.all` files into a unified extraction bundle."""
    if isinstance(input_path, list):
        files = sorted(Path(p) for p in input_path)
    else:
        files = discover_mbes_files(Path(input_path))

    if not files:
        raise FileNotFoundError(
            f"No Kongsberg .kmall or .all files found in: {input_path}"
        )

    kmall_files = [f for f in files if f.suffix.lower() == ".kmall"]
    all_files = [f for f in files if f.suffix.lower() == ".all"]

    if kmall_files and not all_files:
        return read_kmall_bundle(
            kmall_files,
            extract_svp=extract_svp,
            extract_position=extract_position,
            extract_heading=extract_heading,
            extract_runtime=extract_runtime,
            extract_coverage=extract_coverage,
            resample_1hz=resample_1hz,
            log=log,
            progress=progress,
            cancel_event=cancel_event,
        )

    if all_files and not kmall_files:
        return read_all_bundle(
            all_files,
            extract_svp=extract_svp,
            extract_position=extract_position,
            extract_heading=extract_heading,
            extract_runtime=extract_runtime,
            extract_coverage=extract_coverage,
            resample_1hz=resample_1hz,
            log=log,
            progress=progress,
            cancel_event=cancel_event,
        )

    # Mixed .kmall + .all folder: scan each group and merge chronologically
    b_kmall = read_kmall_bundle(
        kmall_files,
        extract_svp=extract_svp,
        extract_position=extract_position,
        extract_heading=extract_heading,
        extract_runtime=extract_runtime,
        extract_coverage=extract_coverage,
        resample_1hz=resample_1hz,
        log=log,
        progress=(lambda p: progress(int(p * 0.5))) if progress else None,
        cancel_event=cancel_event,
    )
    b_all = read_all_bundle(
        all_files,
        extract_svp=extract_svp,
        extract_position=extract_position,
        extract_heading=extract_heading,
        extract_runtime=extract_runtime,
        extract_coverage=extract_coverage,
        resample_1hz=resample_1hz,
        log=log,
        progress=(lambda p: progress(50 + int(p * 0.5))) if progress else None,
        cancel_event=cancel_event,
    )
    merged = _merge_bundles([b_kmall, b_all])
    if progress:
        progress(100)
    return merged


def read_mbes_svp_casts(
    mbes_path: Path,
    *,
    log: LogCallback | None = None,
) -> list[KmallSvpCast]:
    """Extract deduplicated SVP casts from a single Kongsberg `.kmall` or `.all` file."""
    bundle = read_mbes_bundle(
        mbes_path,
        extract_svp=True,
        extract_position=False,
        extract_heading=False,
        log=log,
    )
    if not bundle.svp_casts:
        raise ValueError(
            f"No sound velocity profiles found in Kongsberg file: {mbes_path.name}"
        )
    return bundle.svp_casts


def read_mbes_position_df(
    mbes_path: Path,
    *,
    role: str = "Observed",
    sensor: str = "Primary (Active)",
    resample_1hz: bool = True,
    include_geo: bool = False,
    log: LogCallback | None = None,
) -> pd.DataFrame:
    """Read a Kongsberg `.kmall` or `.all` position sensor into DGNSS Verification DataFrame format."""
    bundle = read_mbes_bundle(
        mbes_path,
        extract_svp=False,
        extract_position=True,
        extract_heading=False,
        resample_1hz=resample_1hz,
        log=log,
    )
    chosen = select_kmall_sensor(bundle.position_series, sensor, kind="position")
    fmt_tag = mbes_path.suffix.lstrip(".").upper() or "MBES"
    emit_log(
        log,
        "info",
        f"Selected {fmt_tag} {role} position sensor: {chosen.label} "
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


def read_mbes_heading_df(
    mbes_path: Path,
    *,
    role: str = "Observed",
    sensor: str = "Primary (Active)",
    resample_1hz: bool = True,
    log: LogCallback | None = None,
) -> pd.DataFrame:
    """Read a Kongsberg `.kmall` or `.all` heading sensor into Heading Verification DataFrame format."""
    bundle = read_mbes_bundle(
        mbes_path,
        extract_svp=False,
        extract_position=False,
        extract_heading=True,
        resample_1hz=resample_1hz,
        log=log,
    )
    chosen = select_kmall_sensor(bundle.heading_series, sensor, kind="heading")
    fmt_tag = mbes_path.suffix.lstrip(".").upper() or "MBES"
    emit_log(
        log,
        "info",
        f"Selected {fmt_tag} heading sensor: {chosen.label} "
        f"({'Active' if chosen.is_active else 'Passive'}, {len(chosen.data)} epochs)",
    )
    df = chosen.data
    return pd.DataFrame(
        {
            "Datetime": pd.to_datetime(df["Datetime"]),
            f"HEADING_{role}": df["Heading"].to_numpy(dtype=float),
        }
    )
