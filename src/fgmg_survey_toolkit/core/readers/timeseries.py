"""Generic delimited ASCII / CSV time-series reader with configurable row/column indices."""

from __future__ import annotations

import csv
import re
from dataclasses import dataclass
from pathlib import Path

import pandas as pd

from fgmg_survey_toolkit.core.models import LogCallback
from fgmg_survey_toolkit.core.timeseries import calculate_sampling_frequency


@dataclass(slots=True)
class GenericSeriesData:
    """Parsed two-column time-series (`Datetime`, value column) plus source metadata."""

    source_path: Path
    value_label: str
    data: pd.DataFrame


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
