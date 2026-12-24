"""Unified Kongsberg MBES reader dispatcher supporting both `.kmall` and legacy `.all` files."""

from __future__ import annotations

import threading
from pathlib import Path

import pandas as pd

from fgmg_survey_toolkit.core.models import LogCallback, ProgressCallback
from fgmg_survey_toolkit.core.readers.all_reader import read_all_bundle
from fgmg_survey_toolkit.core.readers.kmall import (
    KmallCoverageSeries,
    KmallExtractionBundle,
    KmallInstallationInfo,
    KmallRuntimeSummary,
    KmallSensorSeries,
    KmallSvpCast,
    _bundle_to_heading_df,
    _bundle_to_position_df,
    _discover_files_by_ext,
    _finalize_runtime_summary,
    read_kmall_bundle,
)

SUPPORTED_MBES_EXTENSIONS: tuple[str, ...] = (".kmall", ".all")


def is_mbes_file(path: Path) -> bool:
    """Return True if `path` has a supported Kongsberg MBES extension (`.kmall` or `.all`)."""
    return Path(path).suffix.lower() in SUPPORTED_MBES_EXTENSIONS


def discover_mbes_files(input_path: Path) -> list[Path]:
    """Return sorted list of `.kmall` and `.all` files from a file or recursive folder."""
    return _discover_files_by_ext(
        input_path,
        SUPPORTED_MBES_EXTENSIONS,
        expected_desc="Kongsberg .kmall or .all",
        missing_prefix="Kongsberg MBES",
    )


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
    return _finalize_runtime_summary(
        raw_intervals,
        total_iop_packets=sum(s.total_iop_packets for s in valid),
        collapsed_zero_ping_states=sum(s.collapsed_zero_ping_states for s in valid),
    )


def _merge_installations(
    bundles: list[KmallExtractionBundle],
) -> KmallInstallationInfo:
    """Combine installation metadata across multiple extraction bundles."""
    models = [
        b.installation.system_model for b in bundles if b.installation.system_model
    ]
    installation = KmallInstallationInfo(
        system_model=" / ".join(list(dict.fromkeys(models))),
    )
    for b in bundles:
        for pos_id, pos_meta in b.installation.position_sensors.items():
            installation.position_sensors.setdefault(pos_id, pos_meta)
        for att_id, att_meta in b.installation.attitude_sensors.items():
            installation.attitude_sensors.setdefault(att_id, att_meta)
        for rx_id, rx_name in b.installation.rx_transducers.items():
            installation.rx_transducers.setdefault(rx_id, rx_name)
    return installation


def _merge_svp_casts(bundles: list[KmallExtractionBundle]) -> list[KmallSvpCast]:
    """Deduplicate and chronologically sort SVP casts across multiple bundles."""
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
    return svp_casts


def _merge_sensor_maps(
    maps: list[dict[int, KmallSensorSeries]],
) -> dict[int, KmallSensorSeries]:
    """Concatenate, sort, and deduplicate sensor series maps by sensor ID."""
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


def _merge_coverage_maps(
    bundles: list[KmallExtractionBundle],
) -> dict[int, KmallCoverageSeries]:
    """Concatenate, sort, and deduplicate coverage series per RX transducer."""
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
    return coverage_series


def _merge_bundles(bundles: list[KmallExtractionBundle]) -> KmallExtractionBundle:
    """Chronologically merge multiple `.kmall` / `.all` extraction bundles."""
    return KmallExtractionBundle(
        source_files=sorted(f for b in bundles for f in b.source_files),
        installation=_merge_installations(bundles),
        svp_casts=_merge_svp_casts(bundles),
        position_series=_merge_sensor_maps([b.position_series for b in bundles]),
        heading_series=_merge_sensor_maps([b.heading_series for b in bundles]),
        coverage_series=_merge_coverage_maps(bundles),
        runtime_summary=_merge_runtime_summaries([b.runtime_summary for b in bundles]),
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

    unsupported = [f for f in files if not is_mbes_file(f)]
    if unsupported:
        names = ", ".join(f.name for f in unsupported)
        raise ValueError(
            f"Unsupported Kongsberg MBES file(s) (expected .kmall or .all): {names}"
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
    fmt_tag = mbes_path.suffix.lstrip(".").upper() or "MBES"
    return _bundle_to_position_df(
        bundle,
        role=role,
        sensor=sensor,
        include_geo=include_geo,
        fmt_tag=fmt_tag,
        log=log,
    )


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
    fmt_tag = mbes_path.suffix.lstrip(".").upper() or "MBES"
    return _bundle_to_heading_df(
        bundle,
        role=role,
        sensor=sensor,
        fmt_tag=fmt_tag,
        log=log,
    )
