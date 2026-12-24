"""Shared time-series utilities: UTC/GPS alignment, median-interval frequency, gap warnings, and outlier filtering."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Literal

import pandas as pd

from fgmg_survey_toolkit.core.models import LogCallback

TimeSystem = Literal["GPS", "UTC"]


@dataclass(slots=True)
class FrequencyInfo:
    """Sampling rate and gap summary derived from median consecutive timestamp intervals."""

    frequency_hz: float
    sample_count: int
    median_dt_s: float
    large_gap_count: int
    max_gap_s: float


def normalize_time_system(raw: str) -> TimeSystem:
    """Normalize display strings like 'GPS Time', 'GPS', or 'UTC' to 'GPS' | 'UTC'."""
    if "GPS" in raw.strip().upper():
        return "GPS"
    return "UTC"


def time_system_label(ts: TimeSystem) -> str:
    """Return human-readable report label for a normalized time system."""
    return "GPS Time" if ts == "GPS" else "UTC"


def _empty_frequency_info(sample_count: int) -> FrequencyInfo:
    return FrequencyInfo(
        frequency_hz=0.0,
        sample_count=sample_count,
        median_dt_s=0.0,
        large_gap_count=0,
        max_gap_s=0.0,
    )


def decimate_indices(n: int, max_points: int) -> list[int]:
    """Return evenly strided indices covering `[0, n - 1]` with the final index preserved."""
    stride = max(1, (n + max_points - 1) // max_points)
    idxs = list(range(0, n, stride))
    if idxs[-1] != n - 1:
        idxs.append(n - 1)
    return idxs


def calculate_sampling_frequency(
    datetimes: pd.Series,
    *,
    log: LogCallback | None = None,
    source_label: str | None = None,
    gap_multiplier: float = 5.0,
) -> FrequencyInfo:
    """Compute effective sampling frequency from the median consecutive timestamp interval.

    Logs a warning when any gap exceeds ``gap_multiplier * median_dt``.
    """
    unique_times = datetimes.dropna().drop_duplicates().sort_values()
    total_count = int(len(unique_times))
    if total_count < 2:
        return _empty_frequency_info(total_count)

    diffs = unique_times.diff().dropna().dt.total_seconds()
    positive_diffs = diffs[diffs > 0]
    if positive_diffs.empty:
        return _empty_frequency_info(total_count)

    median_dt = float(positive_diffs.median())

    freq_hz = 1.0 / median_dt
    gap_threshold = gap_multiplier * median_dt
    large_gaps = positive_diffs[positive_diffs > gap_threshold]
    gap_count = int(len(large_gaps))
    max_gap = float(large_gaps.max()) if gap_count > 0 else 0.0

    if gap_count > 0 and log is not None:
        target = f" in {source_label}" if source_label else ""
        log(
            "warning",
            f"Detected {gap_count} large time gap(s){target} "
            f"(largest gap: {max_gap:.1f} s, median interval: {median_dt:.3f} s).",
        )

    return FrequencyInfo(
        frequency_hz=freq_hz,
        sample_count=total_count,
        median_dt_s=median_dt,
        large_gap_count=gap_count,
        max_gap_s=max_gap,
    )


def align_time_systems(
    df_observed: pd.DataFrame,
    observed_ts: str,
    df_reference: pd.DataFrame,
    reference_ts: str,
    *,
    leap_seconds: int = 18,
    log: LogCallback | None = None,
) -> tuple[pd.DataFrame, pd.DataFrame, str]:
    """Align observed and reference DataFrames to a common time system without shifting if already matching."""
    obs_norm = normalize_time_system(observed_ts)
    ref_norm = normalize_time_system(reference_ts)

    obs_df = df_observed.copy()
    ref_df = df_reference.copy()

    if obs_norm == ref_norm:
        return obs_df, ref_df, time_system_label(obs_norm)

    delta = pd.Timedelta(seconds=float(leap_seconds))
    if obs_norm == "UTC":
        obs_df["Datetime"] = obs_df["Datetime"] + delta
        if log is not None:
            log(
                "info",
                f"Converted Observed timestamps from UTC to GPS Time (+{leap_seconds} s).",
            )
    if ref_norm == "UTC":
        ref_df["Datetime"] = ref_df["Datetime"] + delta
        if log is not None:
            log(
                "info",
                f"Converted Reference timestamps from UTC to GPS Time (+{leap_seconds} s).",
            )
    return obs_df, ref_df, "GPS Time"


def deduplicate_and_sort_timestamps(
    df: pd.DataFrame,
    *,
    label: str = "",
    log: LogCallback | None = None,
) -> pd.DataFrame:
    """Drop duplicate `Datetime` epochs (keeping first) and sort chronologically."""
    if df.empty or "Datetime" not in df.columns:
        return df.copy()
    dups = int(df["Datetime"].duplicated(keep="first").sum())
    out = df
    if dups > 0:
        if log is not None:
            target = f" in {label}" if label else ""
            log("warning", f"Dropped {dups} duplicate timestamp(s){target}.")
        out = out.drop_duplicates(subset=["Datetime"], keep="first")
    return out.sort_values("Datetime", kind="mergesort").reset_index(drop=True)


def merge_aligned_timestamps(
    left_df: pd.DataFrame,
    right_df: pd.DataFrame,
    *,
    left_label: str,
    right_label: str,
    empty_message: str,
    log: LogCallback | None = None,
) -> pd.DataFrame:
    """Deduplicate, inner-merge on `Datetime` (`one_to_one`), and sort chronologically."""
    left_clean = deduplicate_and_sort_timestamps(left_df, label=left_label, log=log)
    right_clean = deduplicate_and_sort_timestamps(right_df, label=right_label, log=log)
    merged = pd.merge(
        left_clean,
        right_clean,
        on="Datetime",
        how="inner",
        validate="one_to_one",
    )
    if merged.empty:
        raise ValueError(empty_message)
    return merged.sort_values("Datetime", kind="mergesort").reset_index(drop=True)


def filter_time_window(
    df: pd.DataFrame,
    *,
    start_time: str | datetime | None = None,
    end_time: str | datetime | None = None,
) -> pd.DataFrame:
    """Filter a DataFrame by optional inclusive start/end `Datetime` bounds."""
    start_dt = (
        pd.to_datetime(start_time)
        if start_time is not None and str(start_time).strip()
        else None
    )
    end_dt = (
        pd.to_datetime(end_time)
        if end_time is not None and str(end_time).strip()
        else None
    )

    if start_dt is not None and end_dt is not None and start_dt > end_dt:
        raise ValueError(
            f"Start time ({start_dt}) cannot be greater than end time ({end_dt})."
        )

    out = df
    if start_dt is not None:
        out = out[out["Datetime"] >= start_dt]
    if end_dt is not None:
        out = out[out["Datetime"] <= end_dt]
    return out.reset_index(drop=True)


def remove_outliers_sigma(
    df: pd.DataFrame,
    *,
    columns: list[str],
    sigma: float = 2.0,
    log: LogCallback | None = None,
) -> tuple[pd.DataFrame, int]:
    """Filter rows outside ``sigma`` standard deviations from the mean on ``columns``."""
    total = len(df)
    mask = pd.Series(True, index=df.index)
    for col in columns:
        if col not in df.columns:
            continue
        series = pd.to_numeric(df[col], errors="coerce")
        std = float(series.std())
        if pd.isna(std) or std == 0.0:
            continue
        mean = float(series.mean())
        mask &= ((series - mean) / std).abs() < sigma

    filtered = df.loc[mask].reset_index(drop=True)
    removed = total - len(filtered)
    if log is not None:
        log(
            "info",
            f"Outlier filter ({sigma:.1f}σ): removed {removed} of {total} observation(s).",
        )
    return filtered, removed
