"""Pure-Python SVP readers for UNB (.unb), Kongsberg ASVP (.asvp), and MVP (.s01, .m1)."""

from __future__ import annotations

import re
from datetime import datetime
from io import StringIO
from pathlib import Path
from typing import Protocol

import pandas as pd

from fgmg_survey_toolkit.core.models import LogCallback, SvpProfile, SvpStats, emit_log

SUPPORTED_SVP_EXTENSIONS: frozenset[str] = frozenset(
    {".unb", ".asvp", ".s01", ".m1", ".kmall", ".all"}
)

_UNB_DATA_ROW_RE = re.compile(r"^\s*\d+\s+[-+]?\d+(?:\.\d+)?\s+[-+]?\d+(?:\.\d+)?")
_ASVP_HEADER_RE = re.compile(
    r"^\(\s*SoundVelocity\s+[\d.]+\s+\d+\s+(\d{12,14})\s+"
    r"([-+]?\d+(?:\.\d+)?)\s+([-+]?\d+(?:\.\d+)?)"
)
_PROBE_TYPE_RE = re.compile(r"(?i)[A-Z\d]+(?:-[A-Z\d]+)+")


def discover_svp_files(input_path: Path) -> list[Path]:
    """Return sorted supported SVP files from a single file or recursively from a folder."""
    path = Path(input_path)
    if not path.exists():
        raise FileNotFoundError(f"Input path does not exist: {path}")

    if path.is_file():
        if path.suffix.lower() not in SUPPORTED_SVP_EXTENSIONS:
            raise ValueError(
                f"Unsupported SVP file extension '{path.suffix}'. "
                f"Expected one of: {', '.join(sorted(SUPPORTED_SVP_EXTENSIONS))}"
            )
        return [path]

    files = [
        p
        for p in path.rglob("*")
        if p.is_file()
        and not p.name.startswith("._")
        and p.suffix.lower() in SUPPORTED_SVP_EXTENSIONS
    ]
    files.sort()
    return files


def extract_profile_number(filename: str, separator: str = "_") -> int | None:
    """Extract leading integer profile number from filename (handles '000_...' -> 0)."""
    parts = filename.split(separator)
    if not parts or not parts[0].strip().isdigit():
        return None
    try:
        return int(parts[0].strip())
    except ValueError:
        return None


def extract_probe_type(filename: str) -> str | None:
    """Extract hyphenated probe token (e.g. 'CTD-45051' -> 'CTD 45051') from filename."""
    stem = Path(filename).stem
    match = _PROBE_TYPE_RE.search(stem)
    if match:
        return match.group(0).replace("-", " ")
    return None


def decimal_degrees_to_ddm(value: float | None, *, is_lat: bool) -> str:
    """Format decimal degrees as Degrees Decimal Minutes (e.g. 54° 12.345' N)."""
    if value is None:
        return "Unknown"
    hemi = ("N" if value >= 0 else "S") if is_lat else ("E" if value >= 0 else "W")
    abs_val = abs(value)
    degrees = int(abs_val)
    minutes = (abs_val - degrees) * 60.0
    if minutes >= 59.9995:
        degrees += 1
        minutes = 0.0
    return f"{degrees}° {minutes:06.3f}' {hemi}"


def _parse_nmea_ddm(raw_coord: str, hemi: str, *, deg_digits: int) -> float:
    coord = raw_coord.strip()
    deg = int(coord[:deg_digits])
    minutes = float(coord[deg_digits:])
    value = deg + minutes / 60.0
    if hemi.strip().upper() in {"S", "W"}:
        value = -value
    return value


def _parse_asvp_datetime(dt_str: str) -> datetime | None:
    if len(dt_str) == 12:
        return datetime.strptime(dt_str, "%Y%m%d%H%M")
    if len(dt_str) == 14:
        return datetime.strptime(dt_str, "%Y%m%d%H%M%S")
    return None


def _filter_depth(
    df: pd.DataFrame,
    *,
    remove_zero_depth: bool,
    max_depth: float | None,
) -> pd.DataFrame:
    filtered = df.copy()
    if remove_zero_depth:
        filtered = filtered[filtered["Depth"] > 0]
    if max_depth is not None and max_depth > 0:
        filtered = filtered[filtered["Depth"] <= max_depth]
    return filtered.reset_index(drop=True)


def compute_svp_stats(
    df: pd.DataFrame,
    *,
    filename: str,
    date_str: str | None,
    time_str: str | None,
    lat: float | None,
    lon: float | None,
    probe_type: str | None = None,
    vessel_name: str = "",
    project_name: str = "",
    client_name: str = "",
) -> SvpStats:
    """Compute summary statistics for an SVP profile (upcast-safe Surface/Bottom SV)."""

    def _stat(col: str, fn: str) -> float | None:
        if col not in df.columns or df.empty:
            return None
        series = df[col].dropna()
        if series.empty:
            return None
        val = getattr(series, fn)()
        return float(val)

    surface_sv: float | None = None
    bottom_sv: float | None = None
    if not df.empty and "Depth" in df.columns and "SV" in df.columns:
        valid = df[["Depth", "SV"]].dropna()
        if not valid.empty:
            surface_sv = float(valid.loc[valid["Depth"].idxmin(), "SV"])
            bottom_sv = float(valid.loc[valid["Depth"].idxmax(), "SV"])

    return SvpStats(
        filename=filename,
        svp_number=extract_profile_number(filename),
        probe_type=probe_type or extract_probe_type(filename),
        date=date_str,
        time=time_str,
        lat=lat,
        lon=lon,
        count_samples=len(df),
        min_depth=_stat("Depth", "min"),
        max_depth=_stat("Depth", "max"),
        min_sv=_stat("SV", "min"),
        max_sv=_stat("SV", "max"),
        mean_sv=_stat("SV", "mean"),
        surface_sv=surface_sv,
        bottom_sv=bottom_sv,
        min_temp=_stat("Temp", "min"),
        max_temp=_stat("Temp", "max"),
        mean_temp=_stat("Temp", "mean"),
        min_sal=_stat("Salinity", "min"),
        max_sal=_stat("Salinity", "max"),
        mean_sal=_stat("Salinity", "mean"),
        vessel_name=vessel_name,
        project_name=project_name,
        client_name=client_name,
    )


def _finalize_svp_profile(
    path: Path,
    df: pd.DataFrame,
    *,
    remove_zero_depth: bool,
    max_depth: float | None,
    date_str: str | None,
    time_str: str | None,
    lat: float | None,
    lon: float | None,
    probe_type: str | None = None,
    vessel_name: str = "",
    project_name: str = "",
    client_name: str = "",
    empty_error: str | None = None,
) -> SvpProfile:
    filtered = _filter_depth(
        df, remove_zero_depth=remove_zero_depth, max_depth=max_depth
    )
    if filtered.empty:
        raise ValueError(
            empty_error or f"No valid samples remain after filtering in {path.name}"
        )
    stats = compute_svp_stats(
        filtered,
        filename=path.name,
        date_str=date_str,
        time_str=time_str,
        lat=lat,
        lon=lon,
        probe_type=probe_type,
        vessel_name=vessel_name,
        project_name=project_name,
        client_name=client_name,
    )
    return SvpProfile(source_path=path, data=filtered, stats=stats)


def read_unb_file(
    path: Path,
    *,
    remove_zero_depth: bool = True,
    max_depth: float | None = None,
    vessel_name: str = "",
    project_name: str = "",
    client_name: str = "",
    log: LogCallback | None = None,
) -> SvpProfile:
    """Read a HYO2/UNB (.unb) sound velocity profile with dynamic header detection."""
    lines = path.read_text(encoding="utf-8", errors="replace").splitlines()

    lat: float | None = None
    lon: float | None = None
    date_str: str | None = None
    time_str: str | None = None
    data_start_line: int | None = None

    for idx, line in enumerate(lines):
        stripped = line.strip()
        if not stripped:
            continue

        lower = stripped.lower()
        if "lat and long of observation" in lower:
            tokens = stripped.split()
            if len(tokens) >= 2:
                try:
                    lat = float(tokens[0])
                    lon = float(tokens[1])
                except ValueError:
                    emit_log(
                        log, "warning", f"{path.name}: could not parse lat/lon line"
                    )
        elif "date and time of observation" in lower:
            tokens = stripped.split()
            if len(tokens) >= 3:
                try:
                    dt = datetime.strptime(
                        f"{tokens[0]} {tokens[1]} {tokens[2]}", "%Y %j %H:%M:%S"
                    )
                    date_str = dt.strftime("%d/%m/%Y")
                    time_str = dt.strftime("%H:%M")
                except ValueError:
                    emit_log(
                        log, "warning", f"{path.name}: could not parse observation date"
                    )

        if data_start_line is None and "#" not in line and _UNB_DATA_ROW_RE.match(line):
            data_start_line = idx

    if data_start_line is None:
        raise ValueError(f"No numeric SVP data rows found in UNB file: {path.name}")

    df_raw = pd.read_csv(
        path,
        sep=r"\s+",
        skiprows=data_start_line,
        header=None,
        comment="#",
        engine="python",
    )

    if df_raw.shape[1] < 3:
        raise ValueError(
            f"UNB file {path.name} has {df_raw.shape[1]} columns; expected at least 3"
        )

    col_map: dict[str, pd.Series] = {
        "Depth": pd.to_numeric(df_raw.iloc[:, 1], errors="coerce"),
        "SV": pd.to_numeric(df_raw.iloc[:, 2], errors="coerce"),
    }
    if df_raw.shape[1] >= 4:
        col_map["Temp"] = pd.to_numeric(df_raw.iloc[:, 3], errors="coerce")
    if df_raw.shape[1] >= 5:
        col_map["Salinity"] = pd.to_numeric(df_raw.iloc[:, 4], errors="coerce")

    df = pd.DataFrame(col_map).dropna(subset=["Depth", "SV"])
    return _finalize_svp_profile(
        path,
        df,
        remove_zero_depth=remove_zero_depth,
        max_depth=max_depth,
        date_str=date_str,
        time_str=time_str,
        lat=lat,
        lon=lon,
        vessel_name=vessel_name,
        project_name=project_name,
        client_name=client_name,
    )


def read_asvp_file(
    path: Path,
    *,
    remove_zero_depth: bool = True,
    max_depth: float | None = None,
    vessel_name: str = "",
    project_name: str = "",
    client_name: str = "",
    log: LogCallback | None = None,
) -> SvpProfile:
    """Read a Kongsberg ASVP (.asvp) sound velocity profile file."""
    lines = path.read_text(encoding="utf-8", errors="replace").splitlines()

    lat: float | None = None
    lon: float | None = None
    date_str: str | None = None
    time_str: str | None = None
    header_idx: int | None = None

    for idx, line in enumerate(lines):
        match = _ASVP_HEADER_RE.match(line.strip())
        if match:
            header_idx = idx
            dt = _parse_asvp_datetime(match.group(1))
            if dt is not None:
                date_str = dt.strftime("%d/%m/%Y")
                time_str = dt.strftime("%H:%M")
            lat = float(match.group(2))
            lon = float(match.group(3))
            break

    if header_idx is None:
        raise ValueError(f"Missing '( SoundVelocity ... )' header in {path.name}")

    df_raw = pd.read_csv(
        path,
        sep=r"\s+",
        skiprows=header_idx + 1,
        header=None,
        usecols=[0, 1],
        names=["Depth", "SV"],
        engine="python",
    )
    df = df_raw.apply(pd.to_numeric, errors="coerce").dropna()
    return _finalize_svp_profile(
        path,
        df,
        remove_zero_depth=remove_zero_depth,
        max_depth=max_depth,
        date_str=date_str,
        time_str=time_str,
        lat=lat,
        lon=lon,
        vessel_name=vessel_name,
        project_name=project_name,
        client_name=client_name,
    )


def _parse_s01_metadata(
    header_fields: list[str],
    footer_fields: list[str],
    filename: str,
    log: LogCallback | None,
) -> tuple[str | None, str | None, float | None, float | None, str | None]:
    date_str: str | None = None
    time_str: str | None = None
    if len(header_fields) >= 7:
        try:
            hhmmss = header_fields[3].strip().zfill(6)
            dt = datetime(
                int(header_fields[6]),
                int(header_fields[5]),
                int(header_fields[4]),
                int(hhmmss[0:2]),
                int(hhmmss[2:4]),
                int(hhmmss[4:6]),
            )
            date_str = dt.strftime("%d/%m/%Y")
            time_str = dt.strftime("%H:%M")
        except (ValueError, IndexError):
            emit_log(
                log, "warning", f"{filename}: could not parse S01 header timestamp"
            )

    lat: float | None = None
    lon: float | None = None
    if len(footer_fields) >= 4:
        try:
            lat = _parse_nmea_ddm(footer_fields[0], footer_fields[1], deg_digits=2)
            lon = _parse_nmea_ddm(footer_fields[2], footer_fields[3], deg_digits=3)
        except (ValueError, IndexError):
            emit_log(
                log, "warning", f"{filename}: could not parse S01 footer coordinates"
            )

    probe_type: str | None = None
    raw_sensor = next((f for f in reversed(footer_fields) if f.strip()), "")
    if raw_sensor:
        sensor_clean = raw_sensor.split("*")[0].rstrip("\\").strip()
        if sensor_clean:
            probe_type = sensor_clean

    return date_str, time_str, lat, lon, probe_type


def _parse_s01_rows(
    header_fields: list[str],
    body_lines: list[str],
) -> list[tuple[float, float, float | None, float | None]]:
    rows: list[tuple[float, float, float | None, float | None]] = []
    # Include the inline sample carried on line 0 if present (indices 7..10)
    if len(header_fields) >= 9:
        try:
            d0 = float(header_fields[7])
            sv0 = float(header_fields[8])
            t0 = (
                float(header_fields[9])
                if len(header_fields) > 9 and header_fields[9]
                else None
            )
            s0 = (
                float(header_fields[10])
                if len(header_fields) > 10 and header_fields[10]
                else None
            )
            rows.append((d0, sv0, t0, s0))
        except ValueError:
            pass

    for line in body_lines:
        parts = [p.strip() for p in line.split(",") if p.strip() != ""]
        if len(parts) < 2:
            continue
        try:
            depth = float(parts[0])
            sv = float(parts[1])
            temp = float(parts[2]) if len(parts) >= 3 else None
            sal = float(parts[3]) if len(parts) >= 4 else None
            rows.append((depth, sv, temp, sal))
        except ValueError:
            continue
    return rows


def read_s01_file(
    path: Path,
    *,
    remove_zero_depth: bool = True,
    max_depth: float | None = None,
    vessel_name: str = "",
    project_name: str = "",
    client_name: str = "",
    log: LogCallback | None = None,
) -> SvpProfile:
    """Read an MVP S01 (.s01) sound velocity profile ($MVS01/$MVS12 format)."""
    raw_lines = [
        line.strip()
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines()
        if line.strip()
    ]
    if len(raw_lines) < 3:
        raise ValueError(
            f"MVP S01 file {path.name} is too short ({len(raw_lines)} lines)"
        )

    header_fields = raw_lines[0].split(",")
    footer_fields = raw_lines[-1].split(",")
    date_str, time_str, lat, lon, probe_type = _parse_s01_metadata(
        header_fields, footer_fields, path.name, log
    )
    rows = _parse_s01_rows(header_fields, raw_lines[1:-1])

    if not rows:
        raise ValueError(f"No valid numeric rows found in S01 file: {path.name}")

    df = pd.DataFrame(rows, columns=["Depth", "SV", "Temp", "Salinity"]).dropna(
        subset=["Depth", "SV"]
    )
    return _finalize_svp_profile(
        path,
        df,
        remove_zero_depth=remove_zero_depth,
        max_depth=max_depth,
        date_str=date_str,
        time_str=time_str,
        lat=lat,
        lon=lon,
        probe_type=probe_type,
        vessel_name=vessel_name,
        project_name=project_name,
        client_name=client_name,
    )


def _parse_m1_coord(
    line: str,
    *,
    deg_digits: int,
    label: str,
    filename: str,
    log: LogCallback | None,
) -> float | None:
    try:
        coord_part = line.split(":", 1)[-1].strip()
        ddm, hemi = [p.strip() for p in coord_part.split(",", 1)]
        return _parse_nmea_ddm(ddm, hemi, deg_digits=deg_digits)
    except (ValueError, IndexError):
        emit_log(log, "warning", f"{filename}: could not parse M1 {label}")
        return None


def _parse_m1_header(
    lines: list[str],
    filename: str,
    log: LogCallback | None,
) -> tuple[str | None, str | None, float | None, float | None, str | None, int]:
    lat: float | None = None
    lon: float | None = None
    date_str: str | None = None
    time_str: str | None = None
    probe_type: str | None = None
    end_of_header_idx: int | None = None

    for idx, raw_line in enumerate(lines):
        line = raw_line.strip()
        if not line:
            continue
        if line.startswith("Date (dd/mm/yyyy):"):
            raw_date = line.split(":", 1)[-1].strip()
            try:
                dt = datetime.strptime(raw_date, "%d/%m/%Y")
                date_str = dt.strftime("%d/%m/%Y")
            except ValueError:
                emit_log(log, "warning", f"{filename}: could not parse M1 date")
        elif line.startswith("Time (hh|mm|ss.s):"):
            raw_time = line.split()[-1].strip()
            parts = raw_time.split(":")
            if len(parts) >= 2:
                try:
                    time_str = f"{int(parts[0]):02d}:{int(parts[1]):02d}"
                except ValueError:
                    emit_log(log, "warning", f"{filename}: could not parse M1 time")
        elif line.startswith("LAT ("):
            parsed_lat = _parse_m1_coord(
                line, deg_digits=2, label="latitude", filename=filename, log=log
            )
            if parsed_lat is not None:
                lat = parsed_lat
        elif line.startswith("LON ("):
            parsed_lon = _parse_m1_coord(
                line, deg_digits=3, label="longitude", filename=filename, log=log
            )
            if parsed_lon is not None:
                lon = parsed_lon
        elif line.startswith("SER1 Type:"):
            parts = line.split(",")
            if len(parts) >= 2 and parts[1].strip():
                probe_type = parts[1].strip()
        elif line.startswith("<END_OF_HEADER>"):
            end_of_header_idx = idx + 1
            break

    if end_of_header_idx is None:
        raise ValueError(f"Missing '<END_OF_HEADER>' marker in M1 file: {filename}")

    return date_str, time_str, lat, lon, probe_type, end_of_header_idx


def _extract_m1_columns(df_raw: pd.DataFrame, filename: str) -> pd.DataFrame:
    lower_map = {str(c).strip().lower(): c for c in df_raw.columns}

    def _find_col(
        candidates: tuple[str, ...], fallback_idx: int | None
    ) -> pd.Series | None:
        for name in candidates:
            if name in lower_map:
                return pd.to_numeric(df_raw[lower_map[name]], errors="coerce")
        if fallback_idx is not None and df_raw.shape[1] > fallback_idx:
            return pd.to_numeric(df_raw.iloc[:, fallback_idx], errors="coerce")
        return None

    depth_s = _find_col(("depth",), 1)
    sv_s = _find_col(("sv", "speed", "sound velocity"), 2)
    if depth_s is None or sv_s is None:
        raise ValueError(
            f"Could not locate Depth and SV columns in M1 file: {filename}"
        )

    col_map: dict[str, pd.Series] = {"Depth": depth_s, "SV": sv_s}
    temp_s = _find_col(("temp", "temperature"), 3)
    if temp_s is not None:
        col_map["Temp"] = temp_s
    sal_s = _find_col(("sal", "salinity"), 5)
    if sal_s is not None:
        col_map["Salinity"] = sal_s

    return pd.DataFrame(col_map).dropna(subset=["Depth", "SV"])


def read_m1_file(
    path: Path,
    *,
    remove_zero_depth: bool = True,
    max_depth: float | None = None,
    vessel_name: str = "",
    project_name: str = "",
    client_name: str = "",
    log: LogCallback | None = None,
) -> SvpProfile:
    """Read an MVP M1 (.m1) sound velocity profile file."""
    lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    date_str, time_str, lat, lon, probe_type, end_of_header_idx = _parse_m1_header(
        lines, path.name, log
    )

    # Skip blank lines to locate the column header row (e.g. "Press, Depth, SV, ...")
    body_lines = [ln for ln in lines[end_of_header_idx:] if ln.strip()]
    if len(body_lines) < 3:
        raise ValueError(f"No data rows found after '<END_OF_HEADER>' in {path.name}")

    col_names = [c.strip() for c in body_lines[0].split(",")]
    # Skip units row (body_lines[1]) if it is non-numeric
    data_start = 2
    first_tokens = [t.strip() for t in body_lines[1].split(",")]
    try:
        float(first_tokens[0])
        data_start = 1
    except ValueError:
        data_start = 2

    csv_payload = "\n".join(body_lines[data_start:])
    df_raw = pd.read_csv(
        StringIO(csv_payload),
        sep=r"\s*,\s*",
        header=None,
        engine="python",
    )

    if len(col_names) == df_raw.shape[1]:
        df_raw.columns = col_names

    df = _extract_m1_columns(df_raw, path.name)
    return _finalize_svp_profile(
        path,
        df,
        remove_zero_depth=remove_zero_depth,
        max_depth=max_depth,
        date_str=date_str,
        time_str=time_str,
        lat=lat,
        lon=lon,
        probe_type=probe_type or "MVP",
        vessel_name=vessel_name,
        project_name=project_name,
        client_name=client_name,
    )


def read_kmall_svp_file(
    path: Path,
    *,
    remove_zero_depth: bool = True,
    max_depth: float | None = None,
    vessel_name: str = "",
    project_name: str = "",
    client_name: str = "",
    log: LogCallback | None = None,
) -> SvpProfile:
    """Read the first sound velocity profile from a Kongsberg `.kmall` or `.all` file."""
    from fgmg_survey_toolkit.core.readers.mbes import read_mbes_svp_casts

    casts = read_mbes_svp_casts(path, log=log)
    is_all = path.suffix.lower() == ".all"
    dgm_label = "U (SVP)" if is_all else "#SVP"
    if len(casts) > 1:
        emit_log(
            log,
            "info",
            f"{path.name}: contains {len(casts)} unique {dgm_label} casts; using first cast "
            f"(use Kongsberg MBES Extractor to export all casts individually).",
        )
    cast = casts[0]
    date_str = cast.timestamp_utc.strftime("%d/%m/%Y") if cast.timestamp_utc else None
    time_str = cast.timestamp_utc.strftime("%H:%M") if cast.timestamp_utc else None
    if is_all:
        probe_type = "Kongsberg ALL"
    else:
        probe_type = f"KMALL ({cast.sensor_format})" if cast.sensor_format else "KMALL"
    return _finalize_svp_profile(
        path,
        cast.data,
        remove_zero_depth=remove_zero_depth,
        max_depth=max_depth,
        date_str=date_str,
        time_str=time_str,
        lat=cast.lat,
        lon=cast.lon,
        probe_type=probe_type,
        vessel_name=vessel_name,
        project_name=project_name,
        client_name=client_name,
        empty_error=f"No valid SVP samples remain after filtering in Kongsberg file: {path.name}",
    )


class _SvpReader(Protocol):
    def __call__(
        self,
        path: Path,
        *,
        remove_zero_depth: bool = ...,
        max_depth: float | None = ...,
        vessel_name: str = ...,
        project_name: str = ...,
        client_name: str = ...,
        log: LogCallback | None = ...,
    ) -> SvpProfile: ...


_SVP_READERS: dict[str, _SvpReader] = {
    ".unb": read_unb_file,
    ".asvp": read_asvp_file,
    ".s01": read_s01_file,
    ".m1": read_m1_file,
    ".kmall": read_kmall_svp_file,
    ".all": read_kmall_svp_file,
}


def read_svp_file(
    path: Path,
    *,
    remove_zero_depth: bool = True,
    max_depth: float | None = None,
    vessel_name: str = "",
    project_name: str = "",
    client_name: str = "",
    log: LogCallback | None = None,
) -> SvpProfile:
    """Dispatch reading to UNB, ASVP, MVP S01, MVP M1, or Kongsberg KMALL/ALL reader."""
    reader = _SVP_READERS.get(path.suffix.lower())
    if reader is None:
        raise ValueError(f"Unsupported SVP format: {path.name}")
    return reader(
        path,
        remove_zero_depth=remove_zero_depth,
        max_depth=max_depth,
        vessel_name=vessel_name,
        project_name=project_name,
        client_name=client_name,
        log=log,
    )
