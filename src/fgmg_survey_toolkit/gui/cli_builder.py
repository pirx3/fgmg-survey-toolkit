"""Generate reproducible `fgmg-survey` CLI commands from current GUI form values."""

from __future__ import annotations

import shlex
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any

_DEFAULT_LEAP_SECONDS = 18
_ToolArgsBuilder = Callable[[dict[str, Any], Path | None], list[str]]


def _quote(value: str) -> str:
    return shlex.quote(value)


def _add_opt(parts: list[str], flag: str, value: Any) -> None:
    if value is None:
        return
    if isinstance(value, datetime):
        text = value.isoformat(timespec="seconds")
    else:
        text = str(value).strip()
    if text:
        parts.extend([flag, _quote(text)])


def _add_bool(
    parts: list[str],
    true_flag: str,
    false_flag: str,
    value: Any,
    *,
    default: bool,
) -> None:
    if value is None:
        return
    flag_val = bool(value)
    if flag_val != default:
        parts.append(true_flag if flag_val else false_flag)


def _add_project_or_metadata_opts(
    parts: list[str],
    values: dict[str, Any],
    project_path: Path | None,
    *,
    include_location: bool = False,
    include_logos: bool = True,
    baseline_key: str | None = None,
) -> None:
    if project_path is not None:
        _add_opt(parts, "--project-file", str(project_path))
        if baseline_key is not None:
            _add_opt(parts, "--baseline", values.get(baseline_key))
        return
    if baseline_key is not None:
        _add_opt(parts, "--gnss-system", values.get(baseline_key))
    _add_opt(parts, "--vessel", values.get("vessel"))
    if include_location:
        _add_opt(parts, "--location", values.get("location"))
    _add_opt(parts, "--project", values.get("project_name"))
    _add_opt(parts, "--client", values.get("client_name"))
    if include_logos:
        _add_opt(parts, "--company-logo", values.get("company_logo"))
        _add_opt(parts, "--client-logo", values.get("client_logo"))


def _add_common_export_flags(
    parts: list[str],
    values: dict[str, Any],
    *,
    include_pdf: bool = False,
    include_map: bool = False,
) -> None:
    if include_pdf:
        _add_bool(parts, "--pdf", "--no-pdf", values.get("save_pdf"), default=True)
    _add_bool(parts, "--png", "--no-png", values.get("save_png"), default=False)
    _add_bool(parts, "--csv", "--no-csv", values.get("save_csv"), default=True)
    _add_bool(parts, "--html", "--no-html", values.get("save_html"), default=True)
    if include_map:
        _add_bool(
            parts,
            "--map",
            "--no-map",
            values.get("save_map", True),
            default=True,
        )
    _add_bool(
        parts,
        "--offline-html",
        "--cdn-html",
        values.get("offline_html"),
        default=True,
    )


def _add_leap_seconds_opt(
    parts: list[str],
    values: dict[str, Any],
    project_path: Path | None,
) -> None:
    leap = values.get("leap_seconds")
    if project_path is None and leap is not None and int(leap) != _DEFAULT_LEAP_SECONDS:
        parts.extend(["--leap-seconds", str(int(leap))])


def _add_kmall_sensor_opts(
    parts: list[str],
    values: dict[str, Any],
    sensor_key: str,
) -> None:
    kmall_sensor = values.get(sensor_key)
    if kmall_sensor and str(kmall_sensor) != "Primary (Active)":
        _add_opt(parts, "--kmall-sensor", kmall_sensor)
    if values.get("kmall_resample_1hz") is False:
        parts.append("--kmall-native-rate")


def _build_svp_report_args(
    values: dict[str, Any], project_path: Path | None
) -> list[str]:
    parts = [
        "svp-report",
        _quote(str(values.get("input_path") or "<INPUT_PATH>")),
    ]
    _add_opt(parts, "--out", values.get("output_folder"))
    _add_project_or_metadata_opts(parts, values, project_path)
    _add_bool(
        parts,
        "--individual-pdfs",
        "--combined-pdf",
        values.get("individual_pdfs"),
        default=False,
    )
    _add_common_export_flags(parts, values, include_map=True)
    _add_bool(
        parts,
        "--remove-zero-depth",
        "--keep-zero-depth",
        values.get("remove_zero_depth"),
        default=True,
    )
    max_d = values.get("max_depth")
    if max_d and float(max_d) > 0:
        parts.extend(["--max-depth", str(max_d)])
    return parts


def _build_svp_comparison_args(
    values: dict[str, Any], project_path: Path | None
) -> list[str]:
    parts = [
        "svp-compare",
        _quote(str(values.get("primary_path") or "<PRIMARY_SVP>")),
        _quote(str(values.get("secondary_path") or "<SECONDARY_SVP>")),
    ]
    _add_opt(parts, "--out", values.get("output_folder"))
    _add_project_or_metadata_opts(parts, values, project_path)
    _add_bool(
        parts,
        "--residuals",
        "--no-residuals",
        values.get("plot_residuals"),
        default=True,
    )
    _add_common_export_flags(parts, values)
    _add_bool(
        parts,
        "--remove-zero-depth",
        "--keep-zero-depth",
        values.get("remove_zero_depth"),
        default=True,
    )
    max_d = values.get("max_depth")
    if max_d and float(max_d) > 0:
        parts.extend(["--max-depth", str(max_d)])
    return parts


def _build_dgnss_verification_args(
    values: dict[str, Any], project_path: Path | None
) -> list[str]:
    parts = [
        "dgnss-verify",
        _quote(str(values.get("observed_path") or "<OBSERVED_GNSS>")),
        _quote(str(values.get("reference_path") or "<REFERENCE_PPP>")),
    ]
    _add_opt(parts, "--out", values.get("output_folder"))
    _add_project_or_metadata_opts(parts, values, project_path, include_location=True)
    _add_opt(parts, "--observed-name", values.get("observed_name"))
    _add_opt(parts, "--reference-name", values.get("reference_name"))
    _add_opt(parts, "--observed-ts", values.get("observed_time_system"))
    _add_opt(parts, "--reference-ts", values.get("reference_time_system"))
    _add_leap_seconds_opt(parts, values, project_path)
    _add_bool(
        parts,
        "--histogram",
        "--no-histogram",
        values.get("include_histogram"),
        default=False,
    )
    _add_bool(parts, "--dynamic", "--static", values.get("dynamic"), default=False)
    _add_bool(
        parts,
        "--remove-outliers",
        "--keep-outliers",
        values.get("remove_outliers"),
        default=False,
    )
    _add_opt(parts, "--start", values.get("start_time"))
    _add_opt(parts, "--end", values.get("end_time"))
    _add_kmall_sensor_opts(parts, values, "kmall_position_sensor")
    _add_common_export_flags(parts, values)
    return parts


def _build_heading_verification_args(
    values: dict[str, Any], project_path: Path | None
) -> list[str]:
    parts = [
        "heading-verify",
        _quote(str(values.get("position_antenna_path") or "<POS_ANT_PPP>")),
        _quote(str(values.get("vector_antenna_path") or "<VEC_ANT_PPP>")),
        _quote(str(values.get("observed_heading_path") or "<OBS_HDG>")),
    ]
    _add_opt(parts, "--out", values.get("output_folder"))
    _add_project_or_metadata_opts(
        parts,
        values,
        project_path,
        include_location=True,
        baseline_key="gnss_system_name",
    )
    adj = values.get("heading_adjustment_deg")
    if adj is not None and (project_path is None or float(adj) != 0.0):
        parts.extend(["--hdg-adjustment", f"{float(adj):.3f}"])
    _add_opt(parts, "--hdg-system", values.get("hdg_system_name"))
    _add_opt(parts, "--reference-ts", values.get("reference_time_system"))
    _add_opt(parts, "--observed-ts", values.get("observed_hdg_time_system"))
    _add_leap_seconds_opt(parts, values, project_path)
    _add_bool(parts, "--dynamic", "--static", values.get("dynamic"), default=False)
    _add_bool(
        parts,
        "--remove-outliers",
        "--keep-outliers",
        values.get("remove_outliers"),
        default=False,
    )
    _add_opt(parts, "--start", values.get("start_time"))
    _add_opt(parts, "--end", values.get("end_time"))
    _add_kmall_sensor_opts(parts, values, "kmall_heading_sensor")
    _add_common_export_flags(parts, values)
    return parts


def _build_system_comparison_args(
    values: dict[str, Any], project_path: Path | None
) -> list[str]:
    parts = [
        "system-compare",
        _quote(str(values.get("main_path") or "<MAIN_FILE>")),
        _quote(str(values.get("reference_path") or "<REF_FILE>")),
    ]
    _add_opt(parts, "--out", values.get("output_folder"))
    _add_project_or_metadata_opts(
        parts,
        values,
        project_path,
        include_location=True,
        include_logos=False,
    )
    _add_opt(parts, "--main-name", values.get("main_name"))
    _add_opt(parts, "--ref-name", values.get("reference_name"))
    if values.get("main_adjustment"):
        parts.extend(["--main-adj", str(values["main_adjustment"])])
    if values.get("reference_adjustment"):
        parts.extend(["--ref-adj", str(values["reference_adjustment"])])
    _add_opt(parts, "--main-ts", values.get("main_time_system"))
    _add_opt(parts, "--ref-ts", values.get("reference_time_system"))
    _add_leap_seconds_opt(parts, values, project_path)
    for key, flag, default_val in (
        ("main_header_row", "--main-header-row", 1),
        ("main_value_row", "--main-value-row", 2),
        ("main_datetime_col", "--main-dt-col", 1),
        ("main_value_col", "--main-val-col", 2),
        ("reference_header_row", "--ref-header-row", 1),
        ("reference_value_row", "--ref-value-row", 2),
        ("reference_datetime_col", "--ref-dt-col", 1),
        ("reference_value_col", "--ref-val-col", 2),
    ):
        val = values.get(key)
        if val is not None and int(val) != default_val:
            parts.extend([flag, str(int(val))])
    _add_bool(
        parts,
        "--remove-outliers",
        "--keep-outliers",
        values.get("remove_outliers"),
        default=False,
    )
    _add_opt(parts, "--start", values.get("start_time"))
    _add_opt(parts, "--end", values.get("end_time"))
    _add_common_export_flags(parts, values)
    return parts


def _build_weather_plots_args(
    values: dict[str, Any], project_path: Path | None
) -> list[str]:
    parts = [
        "weather-plots",
        _quote(str(values.get("excel_path") or "<BOL_WORKBOOK.xlsx>")),
    ]
    _add_opt(parts, "--out", values.get("output_folder"))
    _add_project_or_metadata_opts(parts, values, project_path, include_logos=False)
    _add_opt(parts, "--sheet", values.get("sheet_name"))
    if values.get("recording_interval_hours"):
        parts.extend(["--interval", str(values["recording_interval_hours"])])
    _add_opt(parts, "--segment", values.get("segment"))
    _add_opt(parts, "--start", values.get("start_date"))
    _add_opt(parts, "--end", values.get("end_date"))
    _add_common_export_flags(parts, values, include_pdf=True)
    return parts


def _build_kmall_extractor_args(
    values: dict[str, Any], project_path: Path | None
) -> list[str]:
    del project_path
    parts = [
        "mbes-extract",
        _quote(str(values.get("input_path") or "<KMALL_OR_ALL_FILE_OR_FOLDER>")),
    ]
    _add_opt(parts, "--out", values.get("output_folder"))
    _add_bool(parts, "--svp", "--no-svp", values.get("extract_svp"), default=True)
    _add_bool(
        parts,
        "--position",
        "--no-position",
        values.get("extract_position"),
        default=True,
    )
    _add_bool(
        parts,
        "--heading",
        "--no-heading",
        values.get("extract_heading"),
        default=True,
    )
    _add_bool(
        parts,
        "--motion",
        "--no-motion",
        values.get("extract_motion"),
        default=True,
    )
    _add_bool(
        parts,
        "--runtime",
        "--no-runtime",
        values.get("extract_runtime", True),
        default=True,
    )
    _add_bool(
        parts,
        "--coverage",
        "--no-coverage",
        values.get("extract_coverage", False),
        default=False,
    )
    _add_bool(parts, "--1hz", "--native-rate", values.get("resample_1hz"), default=True)
    _add_bool(
        parts,
        "--full-csv",
        "--minimal-csv",
        values.get("export_full_metadata"),
        default=True,
    )
    _add_bool(
        parts,
        "--map",
        "--no-map",
        values.get("save_map", True),
        default=True,
    )
    _add_bool(
        parts,
        "--motion-html",
        "--no-motion-html",
        values.get("save_motion_html", True),
        default=True,
    )
    _add_bool(
        parts,
        "--offline-html",
        "--cdn-html",
        values.get("offline_html", True),
        default=True,
    )
    return parts


def _build_timeseries_qc_args(
    values: dict[str, Any], project_path: Path | None
) -> list[str]:
    parts = [
        "timeseries-qc",
        _quote(str(values.get("input_path") or "<INPUT_CSV_OR_TXT>")),
    ]
    _add_opt(parts, "--out", values.get("output_folder"))
    if project_path is not None:
        _add_opt(parts, "--project-file", str(project_path))
    dt_col = str(values.get("datetime_column") or "").strip()
    if dt_col and dt_col.lower() not in {"auto", "auto-detect"}:
        _add_opt(parts, "--datetime-col", dt_col)
    raw_cols = values.get("data_columns")
    if isinstance(raw_cols, (list, tuple)) and raw_cols:
        _add_opt(parts, "--columns", ",".join(str(c) for c in raw_cols))
    elif isinstance(raw_cols, str) and raw_cols.strip():
        _add_opt(parts, "--columns", raw_cols.strip())
    layout = str(values.get("layout_mode") or "Stacked")
    if layout != "Stacked":
        _add_opt(parts, "--layout", layout)
    _add_bool(parts, "--mean", "--no-mean", values.get("show_mean", True), default=True)
    _add_bool(
        parts,
        "--1sigma",
        "--no-1sigma",
        values.get("show_1sigma", True),
        default=True,
    )
    _add_bool(
        parts,
        "--2sigma",
        "--no-2sigma",
        values.get("show_2sigma", True),
        default=True,
    )
    if values.get("lower_limit") not in (None, ""):
        _add_opt(parts, "--lower-limit", values.get("lower_limit"))
    if values.get("upper_limit") not in (None, ""):
        _add_opt(parts, "--upper-limit", values.get("upper_limit"))
    _add_bool(
        parts,
        "--highlight-exceedances",
        "--no-highlight-exceedances",
        values.get("highlight_exceedances", True),
        default=True,
    )
    _add_bool(
        parts,
        "--break-gaps",
        "--connect-gaps",
        values.get("break_gaps", True),
        default=True,
    )
    rw = int(values.get("rolling_window") or 0)
    if rw > 0:
        parts.extend(["--rolling-window", str(rw)])
    _add_bool(
        parts,
        "--histogram",
        "--no-histogram",
        values.get("include_histogram", False),
        default=False,
    )
    _add_bool(parts, "--csv", "--no-csv", values.get("save_csv", True), default=True)
    _add_bool(
        parts,
        "--offline-html",
        "--cdn-html",
        values.get("offline_html", True),
        default=True,
    )
    raw_hdr_row = values.get("header_row")
    hdr_row = 1 if raw_hdr_row is None else int(raw_hdr_row)
    if hdr_row != 1:
        parts.extend(["--header-row", str(hdr_row)])
    if int(values.get("value_start_row") or 2) != 2:
        parts.extend(["--start-row", str(values["value_start_row"])])
    _add_opt(parts, "--separator", values.get("separator"))
    _add_opt(parts, "--start", values.get("start_time"))
    _add_opt(parts, "--end", values.get("end_time"))
    _add_opt(parts, "--title", values.get("title"))
    return parts


_TOOL_CLI_BUILDERS: dict[str, _ToolArgsBuilder] = {
    "svp_report": _build_svp_report_args,
    "svp_comparison": _build_svp_comparison_args,
    "dgnss_verification": _build_dgnss_verification_args,
    "heading_verification": _build_heading_verification_args,
    "system_comparison": _build_system_comparison_args,
    "weather_plots": _build_weather_plots_args,
    "kmall_extractor": _build_kmall_extractor_args,
    "timeseries_qc": _build_timeseries_qc_args,
}


def build_cli_command(
    tool_id: str,
    values: dict[str, Any],
    *,
    project_path: Path | None = None,
    executable: str = "fgmg-survey",
) -> str:
    """Build a copy-pasteable `fgmg-survey` CLI command matching the current GUI form."""
    builder = _TOOL_CLI_BUILDERS.get(tool_id)
    tool_args = builder(values, project_path) if builder is not None else [tool_id]
    return " ".join([executable, *tool_args])
