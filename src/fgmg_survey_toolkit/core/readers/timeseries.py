"""Generic delimited ASCII / CSV time-series reader with configurable row/column indices."""

from __future__ import annotations

import csv
import re
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import pandas as pd

from fgmg_survey_toolkit.core.models import LogCallback
from fgmg_survey_toolkit.core.timeseries import (
    FrequencyInfo,
    calculate_sampling_frequency,
)


@dataclass(slots=True)
class GenericSeriesData:
    """Parsed two-column time-series (`Datetime`, value column) plus source metadata."""

    source_path: Path
    value_label: str
    data: pd.DataFrame


@dataclass(slots=True)
class TabularAsciiPreview:
    """Header & column schema preview for a delimited ASCII/CSV time-series file."""

    source_path: Path
    columns: list[str]
    detected_datetime_col: str | None
    numeric_columns: list[str]
    detected_delimiter: str | None
    sample_row_count: int


@dataclass(slots=True)
class MultiColTimeSeries:
    """Parsed multi-column time-series (`Datetime` + selected numeric data columns)."""

    source_path: Path
    datetime_label: str
    data_columns: list[str]
    data: pd.DataFrame
    frequency: FrequencyInfo
    total_rows_raw: int
    dropped_invalid_dt_rows: int


def _detect_delimiter(sample_lines: list[str]) -> str | None:
    """Detect column delimiter (',', '\\t', ';', or whitespace) from sample text lines."""
    joined = "\n".join(line for line in sample_lines if line.strip())
    if not joined:
        return None
    try:
        dialect = csv.Sniffer().sniff(joined, delimiters=",\t;|")
        return dialect.delimiter
    except csv.Error:
        pass
    first = sample_lines[0] if sample_lines else ""
    for candidate in (",", "\t", ";", "|"):
        if candidate in first:
            return candidate
    return None


def _split_line(line: str, delimiter: str | None) -> list[str]:
    if delimiter is None:
        return [tok.strip() for tok in re.split(r"\s+", line.strip()) if tok.strip()]
    return [tok.strip() for tok in line.strip().split(delimiter)]


def _parse_datetimes_smart(series: pd.Series) -> pd.Series:
    """Parse timestamps preferring ISO-8601 order, falling back to day-first if needed."""
    parsed = pd.to_datetime(series, errors="coerce")
    if parsed.notna().sum() == 0:
        parsed = pd.to_datetime(series, dayfirst=True, errors="coerce")
    return parsed


def read_generic_timeseries(
    path: Path,
    *,
    role: str = "Main",
    header_row: int = 1,
    value_start_row: int = 2,
    datetime_col: int = 1,
    value_col: int = 2,
    separator: str | None = None,
    log: LogCallback | None = None,
) -> GenericSeriesData:
    """Read a delimited ASCII/CSV file extracting 1-based datetime and value columns.

    Args:
        path: Path to the ASCII/CSV file.
        role: Column suffix label (e.g. ``"Main"`` or ``"Reference"``).
        header_row: 1-based line number containing column names (0 disables header lookup).
        value_start_row: 1-based line number of the first numeric data row.
        datetime_col: 1-based column index of the timestamp column.
        value_col: 1-based column index of the numeric value column.
        separator: Explicit delimiter override, or ``None`` to auto-detect.
        log: Optional callback for info/warning messages.
    """
    file_path = Path(path)
    if not file_path.is_file():
        raise FileNotFoundError(f"Input file not found: {file_path}")
    if value_start_row < 1:
        raise ValueError("value_start_row must be >= 1.")
    if datetime_col < 1 or value_col < 1:
        raise ValueError("datetime_col and value_col must be >= 1.")
    if datetime_col == value_col:
        raise ValueError("datetime_col and value_col cannot be the same column.")

    lines = file_path.read_text(encoding="utf-8", errors="replace").splitlines()
    if len(lines) < value_start_row:
        raise ValueError(
            f"File '{file_path.name}' has only {len(lines)} line(s); "
            f"cannot start reading data at row {value_start_row}."
        )

    header_line = lines[header_row - 1] if 1 <= header_row <= len(lines) else ""
    sample_data_lines = [
        ln for ln in lines[value_start_row - 1 : value_start_row + 9] if ln.strip()
    ]
    detected_sep = (
        separator
        if separator is not None
        else _detect_delimiter(
            ([header_line] if header_line.strip() else []) + sample_data_lines
        )
    )

    dt_idx = datetime_col - 1
    val_idx = value_col - 1
    max_idx = max(dt_idx, val_idx)

    # Extract value column label from header row if available
    raw_value_label = "Value"
    if header_line.strip():
        header_tokens = _split_line(header_line, detected_sep)
        if val_idx < len(header_tokens) and header_tokens[val_idx]:
            raw_value_label = header_tokens[val_idx]

    read_sep = detected_sep if detected_sep is not None else r"\s+"
    df_raw = pd.read_csv(
        file_path,
        skiprows=range(0, value_start_row - 1),
        header=None,
        sep=read_sep,
        engine="python",
    )

    if df_raw.shape[1] <= max_idx:
        raise ValueError(
            f"File '{file_path.name}' has {df_raw.shape[1]} column(s), "
            f"but requested datetime col {datetime_col} and value col {value_col}."
        )

    col_name = f"Value_{role}"
    out = pd.DataFrame(
        {
            "Datetime": _parse_datetimes_smart(df_raw.iloc[:, dt_idx]),
            col_name: pd.to_numeric(df_raw.iloc[:, val_idx], errors="coerce"),
        }
    )
    out = out.dropna(subset=["Datetime", col_name]).reset_index(drop=True)
    if out.empty:
        raise ValueError(
            f"No valid (Datetime, Value) rows could be parsed from '{file_path.name}'."
        )

    freq = calculate_sampling_frequency(
        out["Datetime"], log=log, source_label=file_path.name
    )
    if log is not None:
        log(
            "info",
            f"Loaded {role} file: {file_path.name} "
            f"(col='{raw_value_label}', {freq.sample_count} rows, {freq.frequency_hz:.2f} Hz)",
        )
    return GenericSeriesData(
        source_path=file_path,
        value_label=raw_value_label,
        data=out,
    )


_DT_NAME_KEYWORDS: tuple[str, ...] = (
    "datetime",
    "timestamp",
    "date_time",
    "utctime",
    "utc",
    "time",
    "date",
)


def _normalize_separator_override(separator: str | None) -> str | None:
    if separator is None:
        return None
    raw = separator
    if raw == "":
        return None
    lower = raw.strip().lower()
    if lower in {"auto", "none"}:
        return None
    if lower in {"tab", r"\t"}:
        return "\t"
    if lower in {"space", "whitespace", r"\s+"}:
        return r"\s+"
    if lower == "comma":
        return ","
    if lower == "semicolon":
        return ";"
    return raw


def _make_unique_column_names(raw_names: list[str], ncols: int) -> list[str]:
    names: list[str] = []
    seen: dict[str, int] = {}
    for idx in range(ncols):
        base = raw_names[idx].strip() if idx < len(raw_names) else ""
        if not base:
            base = f"Col_{idx + 1}"
        count = seen.get(base, 0) + 1
        seen[base] = count
        names.append(base if count == 1 else f"{base}_{count}")
    return names


def _looks_like_pure_number(series: pd.Series) -> bool:
    non_empty = series.dropna().astype(str).str.strip()
    non_empty = non_empty[non_empty != ""]
    if non_empty.empty:
        return True
    numeric = pd.to_numeric(non_empty, errors="coerce")
    return bool(numeric.notna().all())


def _looks_like_timestamp_candidate(series: pd.Series) -> bool:
    """Quick pre-check avoiding noisy pd.to_datetime warnings on pure text/numbers."""
    non_empty = series.dropna().astype(str).str.strip()
    non_empty = non_empty[non_empty != ""]
    if non_empty.empty:
        return False
    if _looks_like_pure_number(non_empty):
        return False
    sample_vals = non_empty.iloc[:10]
    return bool(sample_vals.str.contains(r"\d.*[-/:T].*\d", regex=True).any())


def _detect_datetime_column(
    df_sample: pd.DataFrame, col_names: list[str]
) -> str | None:
    """Heuristically identify the best timestamp column from headers and sample rows."""
    if df_sample.empty or not col_names:
        return None

    # Check if separate adjacent Date + Time columns exist
    for idx in range(len(col_names) - 1):
        c1 = col_names[idx].lower()
        c2 = col_names[idx + 1].lower()
        if "date" in c1 and "time" in c2 and "time" not in c1 and "date" not in c2:
            combined = (
                df_sample.iloc[:, idx].astype(str).str.strip()
                + " "
                + df_sample.iloc[:, idx + 1].astype(str).str.strip()
            )
            if _looks_like_timestamp_candidate(combined):
                parsed = _parse_datetimes_smart(combined)
                if parsed.notna().sum() >= max(1, int(len(df_sample) * 0.5)):
                    return f"{col_names[idx]} + {col_names[idx + 1]}"

    best_name: str | None = None
    best_score = -1.0
    for idx, name in enumerate(col_names):
        series = df_sample.iloc[:, idx]
        if not _looks_like_timestamp_candidate(series):
            continue
        parsed = _parse_datetimes_smart(series)
        valid_ratio = float(parsed.notna().mean()) if len(series) > 0 else 0.0
        if valid_ratio < 0.5:
            continue
        lower = name.lower()
        keyword_bonus = 2.0 if any(kw in lower for kw in _DT_NAME_KEYWORDS) else 0.0
        pos_bonus = 0.2 if idx == 0 else 0.0
        score = valid_ratio + keyword_bonus + pos_bonus
        if score > best_score:
            best_score = score
            best_name = name
    return best_name


def _prepare_ascii_layout(
    path: Path,
    *,
    header_row: int,
    value_start_row: int,
    separator: str | None,
) -> tuple[str | None, list[str], str]:
    file_path = Path(path)
    if not file_path.is_file():
        raise FileNotFoundError(f"Input file not found: {file_path}")
    if value_start_row < 1:
        raise ValueError("value_start_row must be >= 1.")

    # Read only enough prefix lines to inspect header & detect delimiter quickly
    prefix_lines: list[str] = []
    max_needed = max(header_row, value_start_row + 25)
    with file_path.open("r", encoding="utf-8", errors="replace") as fh:
        for _ in range(max_needed):
            ln = fh.readline()
            if not ln:
                break
            prefix_lines.append(ln.rstrip("\r\n"))

    if len(prefix_lines) < value_start_row:
        raise ValueError(
            f"File '{file_path.name}' has only {len(prefix_lines)} line(s); "
            f"cannot start reading data at row {value_start_row}."
        )

    header_line = (
        prefix_lines[header_row - 1] if 1 <= header_row <= len(prefix_lines) else ""
    )
    sample_data_lines = [
        ln
        for ln in prefix_lines[value_start_row - 1 : value_start_row + 20]
        if ln.strip()
    ]
    sep_override = _normalize_separator_override(separator)
    if sep_override == r"\s+":
        detected_sep: str | None = None
        read_sep = r"\s+"
    elif sep_override is not None:
        detected_sep = sep_override
        read_sep = sep_override
    else:
        detected_sep = _detect_delimiter(
            ([header_line] if header_line.strip() else []) + sample_data_lines
        )
        read_sep = detected_sep if detected_sep is not None else r"\s+"

    raw_headers = _split_line(header_line, detected_sep) if header_line.strip() else []
    return detected_sep, raw_headers, read_sep


def inspect_tabular_ascii(
    path: Path,
    *,
    header_row: int = 1,
    value_start_row: int = 2,
    separator: str | None = None,
    sample_rows: int = 30,
) -> TabularAsciiPreview:
    """Inspect a delimited ASCII/CSV file to discover column names, datetime column, and numeric columns."""
    file_path = Path(path)
    detected_sep, raw_headers, read_sep = _prepare_ascii_layout(
        file_path,
        header_row=header_row,
        value_start_row=value_start_row,
        separator=separator,
    )

    df_sample = pd.read_csv(
        file_path,
        skiprows=range(0, value_start_row - 1),
        nrows=sample_rows,
        header=None,
        sep=read_sep,
        engine="python",
    )
    ncols = df_sample.shape[1]
    col_names = _make_unique_column_names(raw_headers, ncols)
    df_sample.columns = col_names

    dt_col = _detect_datetime_column(df_sample, col_names)
    dt_excluded: set[str] = set()
    if dt_col is not None:
        if " + " in dt_col:
            dt_excluded.update(part.strip() for part in dt_col.split(" + ", 1))
        else:
            dt_excluded.add(dt_col)

    numeric_cols: list[str] = []
    for name in col_names:
        if name in dt_excluded:
            continue
        parsed_num = pd.to_numeric(df_sample[name], errors="coerce")
        if int(parsed_num.notna().sum()) > 0:
            numeric_cols.append(name)

    return TabularAsciiPreview(
        source_path=file_path,
        columns=col_names,
        detected_datetime_col=dt_col,
        numeric_columns=numeric_cols,
        detected_delimiter=detected_sep,
        sample_row_count=len(df_sample),
    )


def read_multicol_timeseries(
    path: Path,
    *,
    datetime_col: str | int | None = None,
    data_cols: list[str] | tuple[str, ...] | None = None,
    header_row: int = 1,
    value_start_row: int = 2,
    separator: str | None = None,
    start_time: datetime | None = None,
    end_time: datetime | None = None,
    log: LogCallback | None = None,
) -> MultiColTimeSeries:
    """Read a delimited ASCII/CSV time-series file with a datetime column and one or more numeric columns."""
    file_path = Path(path)
    preview = inspect_tabular_ascii(
        file_path,
        header_row=header_row,
        value_start_row=value_start_row,
        separator=separator,
    )
    _detected_sep, raw_headers, read_sep = _prepare_ascii_layout(
        file_path,
        header_row=header_row,
        value_start_row=value_start_row,
        separator=separator,
    )

    df_raw = pd.read_csv(
        file_path,
        skiprows=range(0, value_start_row - 1),
        header=None,
        sep=read_sep,
        engine="python",
    )
    if df_raw.empty:
        raise ValueError(f"No data rows found in '{file_path.name}'.")

    col_names = _make_unique_column_names(raw_headers, df_raw.shape[1])
    df_raw.columns = col_names

    # Resolve datetime column (auto-detect, explicit name, combined "Date + Time", or 1-based index)
    dt_spec: str | None
    if datetime_col is None or (
        isinstance(datetime_col, str)
        and datetime_col.strip().lower() in {"", "auto", "auto-detect"}
    ):
        dt_spec = preview.detected_datetime_col or col_names[0]
    elif isinstance(datetime_col, int):
        if not (1 <= datetime_col <= len(col_names)):
            raise ValueError(
                f"Datetime column index {datetime_col} out of range (1..{len(col_names)})."
            )
        dt_spec = col_names[datetime_col - 1]
    else:
        raw_dt = str(datetime_col).strip()
        if raw_dt.isdigit():
            idx = int(raw_dt)
            if not (1 <= idx <= len(col_names)):
                raise ValueError(
                    f"Datetime column index {idx} out of range (1..{len(col_names)})."
                )
            dt_spec = col_names[idx - 1]
        else:
            dt_spec = raw_dt

    dt_used_cols: set[str] = set()
    if " + " in dt_spec:
        c1, c2 = [p.strip() for p in dt_spec.split(" + ", 1)]
        if c1 not in col_names or c2 not in col_names:
            raise ValueError(
                f"Datetime columns '{c1}' / '{c2}' not found in '{file_path.name}'. "
                f"Available columns: {', '.join(col_names)}"
            )
        dt_used_cols.update({c1, c2})
        raw_dt_series = (
            df_raw[c1].astype(str).str.strip()
            + " "
            + df_raw[c2].astype(str).str.strip()
        )
    else:
        if dt_spec not in col_names:
            raise ValueError(
                f"Datetime column '{dt_spec}' not found in '{file_path.name}'. "
                f"Available columns: {', '.join(col_names)}"
            )
        dt_used_cols.add(dt_spec)
        raw_dt_series = df_raw[dt_spec]

    parsed_dt = _parse_datetimes_smart(raw_dt_series)

    # Resolve requested data columns
    if data_cols:
        selected: list[str] = []
        for req in data_cols:
            req_clean = req.strip()
            if not req_clean:
                continue
            if req_clean in col_names:
                col_resolved = req_clean
            elif req_clean.isdigit() and 1 <= int(req_clean) <= len(col_names):
                col_resolved = col_names[int(req_clean) - 1]
            else:
                raise ValueError(
                    f"Data column '{req_clean}' not found in '{file_path.name}'. "
                    f"Available columns: {', '.join(col_names)}"
                )
            if col_resolved in dt_used_cols:
                raise ValueError(
                    f"Column '{col_resolved}' is already used as the datetime column."
                )
            if col_resolved not in selected:
                selected.append(col_resolved)
    else:
        selected = [c for c in preview.numeric_columns if c not in dt_used_cols]

    if not selected:
        raise ValueError(
            f"No numeric data columns found or selected in '{file_path.name}'."
        )

    out_dict: dict[str, pd.Series] = {"Datetime": parsed_dt}
    for col in selected:
        out_dict[col] = pd.to_numeric(df_raw[col], errors="coerce")

    out_df = pd.DataFrame(out_dict)
    total_raw = len(out_df)
    valid_dt_mask = out_df["Datetime"].notna()
    dropped_dt = int(total_raw - valid_dt_mask.sum())
    out_df = out_df.loc[valid_dt_mask].sort_values("Datetime", kind="mergesort")

    if start_time is not None:
        out_df = out_df[out_df["Datetime"] >= pd.Timestamp(start_time)]
    if end_time is not None:
        out_df = out_df[out_df["Datetime"] <= pd.Timestamp(end_time)]

    out_df = out_df.reset_index(drop=True)
    if out_df.empty:
        raise ValueError(
            f"No valid timestamped rows remain in '{file_path.name}' after parsing/filtering."
        )

    valid_data_cols = [c for c in selected if int(out_df[c].notna().sum()) > 0]
    if not valid_data_cols:
        raise ValueError(
            f"Selected column(s) {', '.join(selected)} contain no valid numeric values in '{file_path.name}'."
        )
    if len(valid_data_cols) < len(selected) and log is not None:
        skipped = [c for c in selected if c not in valid_data_cols]
        log(
            "warning",
            f"Skipping column(s) with zero valid numeric values: {', '.join(skipped)}",
        )

    freq = calculate_sampling_frequency(
        out_df["Datetime"], log=log, source_label=file_path.name
    )
    if log is not None:
        log(
            "info",
            f"Loaded {file_path.name}: {len(out_df):,} rows @ {freq.frequency_hz:.2f} Hz | "
            f"Datetime='{dt_spec}' | Columns={', '.join(valid_data_cols)}",
        )

    return MultiColTimeSeries(
        source_path=file_path,
        datetime_label=dt_spec,
        data_columns=valid_data_cols,
        data=out_df[["Datetime", *valid_data_cols]],
        frequency=freq,
        total_rows_raw=total_raw,
        dropped_invalid_dt_rows=dropped_dt,
    )
