"""Generate reproducible `fgmg-survey` CLI commands from current GUI form values."""

from __future__ import annotations

import shlex
from datetime import datetime
from pathlib import Path
from typing import Any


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
    flag_val = bool(value)
    if flag_val != default:
        parts.append(true_flag if flag_val else false_flag)


def build_cli_command(
    tool_id: str,
    values: dict[str, Any],
    *,
    project_path: Path | None = None,
    executable: str = "fgmg-survey",
) -> str:
    """Build a copy-pasteable `fgmg-survey` CLI command matching the current GUI form."""
    parts: list[str] = [executable]

    if tool_id == "svp_report":
        parts.append("svp-report")
        parts.append(_quote(str(values.get("input_path") or "<INPUT_PATH>")))
        _add_opt(parts, "--out", values.get("output_folder"))
        if project_path is not None:
            _add_opt(parts, "--project-file", str(project_path))
        else:
            _add_opt(parts, "--vessel", values.get("vessel"))
            _add_opt(parts, "--project", values.get("project_name"))
            _add_opt(parts, "--client", values.get("client_name"))
            _add_opt(parts, "--company-logo", values.get("company_logo"))
            _add_opt(parts, "--client-logo", values.get("client_logo"))
        _add_bool(
            parts,
            "--individual-pdfs",
            "--combined-pdf",
            values.get("individual_pdfs"),
            default=False,
        )
        _add_bool(parts, "--png", "--no-png", values.get("save_png"), default=False)
        _add_bool(parts, "--csv", "--no-csv", values.get("save_csv"), default=True)
        _add_bool(parts, "--html", "--no-html", values.get("save_html"), default=True)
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

    elif tool_id == "svp_comparison":
        parts.append("svp-compare")
        parts.append(_quote(str(values.get("primary_path") or "<PRIMARY_SVP>")))
        parts.append(_quote(str(values.get("secondary_path") or "<SECONDARY_SVP>")))
        _add_opt(parts, "--out", values.get("output_folder"))
        if project_path is not None:
            _add_opt(parts, "--project-file", str(project_path))
        else:
            _add_opt(parts, "--vessel", values.get("vessel"))
            _add_opt(parts, "--project", values.get("project_name"))
            _add_opt(parts, "--client", values.get("client_name"))
            _add_opt(parts, "--company-logo", values.get("company_logo"))
            _add_opt(parts, "--client-logo", values.get("client_logo"))
        _add_bool(
            parts,
            "--residuals",
            "--no-residuals",
            values.get("plot_residuals"),
            default=True,
        )
        _add_bool(parts, "--png", "--no-png", values.get("save_png"), default=False)
        _add_bool(parts, "--csv", "--no-csv", values.get("save_csv"), default=True)
        _add_bool(parts, "--html", "--no-html", values.get("save_html"), default=True)
        _add_bool(
            parts,
            "--offline-html",
            "--cdn-html",
            values.get("offline_html"),
            default=True,
        )
        max_d = values.get("max_depth")
        if max_d and float(max_d) > 0:
            parts.extend(["--max-depth", str(max_d)])

    elif tool_id == "dgnss_verification":
        parts.append("dgnss-verify")
        parts.append(_quote(str(values.get("observed_path") or "<OBSERVED_GNSS>")))
        parts.append(_quote(str(values.get("reference_path") or "<REFERENCE_PPP>")))
        _add_opt(parts, "--out", values.get("output_folder"))
        if project_path is not None:
            _add_opt(parts, "--project-file", str(project_path))
        else:
            _add_opt(parts, "--vessel", values.get("vessel"))
            _add_opt(parts, "--location", values.get("location"))
            _add_opt(parts, "--project", values.get("project_name"))
            _add_opt(parts, "--client", values.get("client_name"))
            _add_opt(parts, "--company-logo", values.get("company_logo"))
            _add_opt(parts, "--client-logo", values.get("client_logo"))
        _add_opt(parts, "--observed-name", values.get("observed_name"))
        _add_opt(parts, "--reference-name", values.get("reference_name"))
        _add_opt(parts, "--observed-ts", values.get("observed_time_system"))
        _add_opt(parts, "--reference-ts", values.get("reference_time_system"))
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
        kmall_pos = values.get("kmall_position_sensor")
        if kmall_pos and str(kmall_pos) != "Primary (Active)":
            _add_opt(parts, "--kmall-sensor", kmall_pos)
        if values.get("kmall_resample_1hz") is False:
            parts.append("--kmall-native-rate")
        _add_bool(parts, "--png", "--no-png", values.get("save_png"), default=False)
        _add_bool(parts, "--csv", "--no-csv", values.get("save_csv"), default=True)
        _add_bool(parts, "--html", "--no-html", values.get("save_html"), default=True)
        _add_bool(
            parts,
            "--offline-html",
            "--cdn-html",
            values.get("offline_html"),
            default=True,
        )

    elif tool_id == "heading_verification":
        parts.append("heading-verify")
        parts.append(
            _quote(str(values.get("position_antenna_path") or "<POS_ANT_PPP>"))
        )
        parts.append(_quote(str(values.get("vector_antenna_path") or "<VEC_ANT_PPP>")))
        parts.append(_quote(str(values.get("observed_heading_path") or "<OBS_HDG>")))
        _add_opt(parts, "--out", values.get("output_folder"))
        if project_path is not None:
            _add_opt(parts, "--project-file", str(project_path))
            _add_opt(parts, "--baseline", values.get("gnss_system_name"))
        else:
            _add_opt(parts, "--gnss-system", values.get("gnss_system_name"))
            _add_opt(parts, "--vessel", values.get("vessel"))
            _add_opt(parts, "--location", values.get("location"))
            _add_opt(parts, "--project", values.get("project_name"))
            _add_opt(parts, "--client", values.get("client_name"))
            _add_opt(parts, "--company-logo", values.get("company_logo"))
            _add_opt(parts, "--client-logo", values.get("client_logo"))
        adj = values.get("heading_adjustment_deg")
        if adj is not None and (project_path is None or float(adj) != 0.0):
            parts.extend(["--hdg-adjustment", f"{float(adj):.3f}"])
        _add_opt(parts, "--hdg-system", values.get("hdg_system_name"))
        _add_opt(parts, "--reference-ts", values.get("reference_time_system"))
        _add_opt(parts, "--observed-ts", values.get("observed_hdg_time_system"))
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
        kmall_hdg = values.get("kmall_heading_sensor")
        if kmall_hdg and str(kmall_hdg) != "Primary (Active)":
            _add_opt(parts, "--kmall-sensor", kmall_hdg)
        if values.get("kmall_resample_1hz") is False:
            parts.append("--kmall-native-rate")
        _add_bool(parts, "--png", "--no-png", values.get("save_png"), default=False)
        _add_bool(parts, "--csv", "--no-csv", values.get("save_csv"), default=True)
        _add_bool(parts, "--html", "--no-html", values.get("save_html"), default=True)
        _add_bool(
            parts,
            "--offline-html",
            "--cdn-html",
            values.get("offline_html"),
            default=True,
        )

    elif tool_id == "system_comparison":
        parts.append("system-compare")
        parts.append(_quote(str(values.get("main_path") or "<MAIN_FILE>")))
        parts.append(_quote(str(values.get("reference_path") or "<REF_FILE>")))
        _add_opt(parts, "--out", values.get("output_folder"))
        if project_path is not None:
            _add_opt(parts, "--project-file", str(project_path))
        else:
            _add_opt(parts, "--vessel", values.get("vessel"))
            _add_opt(parts, "--location", values.get("location"))
            _add_opt(parts, "--project", values.get("project_name"))
            _add_opt(parts, "--client", values.get("client_name"))
        _add_opt(parts, "--main-name", values.get("main_name"))
        _add_opt(parts, "--ref-name", values.get("reference_name"))
        if values.get("main_adjustment"):
            parts.extend(["--main-adj", str(values["main_adjustment"])])
        if values.get("reference_adjustment"):
            parts.extend(["--ref-adj", str(values["reference_adjustment"])])
        _add_opt(parts, "--main-ts", values.get("main_time_system"))
        _add_opt(parts, "--ref-ts", values.get("reference_time_system"))
        for key, flag, default_val in (
            ("main_header_row", "--main-header-row", 1),
            ("main_value_row", "--main-value-row", 2),
            ("main_dt_col", "--main-dt-col", 1),
            ("main_val_col", "--main-val-col", 2),
            ("ref_header_row", "--ref-header-row", 1),
            ("ref_value_row", "--ref-value-row", 2),
            ("ref_dt_col", "--ref-dt-col", 1),
            ("ref_val_col", "--ref-val-col", 2),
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
        _add_bool(parts, "--png", "--no-png", values.get("save_png"), default=False)
        _add_bool(parts, "--csv", "--no-csv", values.get("save_csv"), default=True)
        _add_bool(parts, "--html", "--no-html", values.get("save_html"), default=True)
        _add_bool(
            parts,
            "--offline-html",
            "--cdn-html",
            values.get("offline_html"),
            default=True,
        )

    elif tool_id == "weather_plots":
        parts.append("weather-plots")
        parts.append(_quote(str(values.get("excel_path") or "<BOL_WORKBOOK.xlsx>")))
        _add_opt(parts, "--out", values.get("output_folder"))
        if project_path is not None:
            _add_opt(parts, "--project-file", str(project_path))
        else:
            _add_opt(parts, "--vessel", values.get("vessel"))
            _add_opt(parts, "--project", values.get("project_name"))
            _add_opt(parts, "--client", values.get("client_name"))
        _add_opt(parts, "--sheet", values.get("sheet_name"))
        if values.get("recording_interval_hours"):
            parts.extend(["--interval", str(values["recording_interval_hours"])])
        _add_opt(parts, "--segment", values.get("segment"))
        _add_opt(parts, "--start", values.get("start_date"))
        _add_opt(parts, "--end", values.get("end_date"))
        _add_bool(parts, "--pdf", "--no-pdf", values.get("save_pdf"), default=True)
        _add_bool(parts, "--png", "--no-png", values.get("save_png"), default=False)
        _add_bool(parts, "--csv", "--no-csv", values.get("save_csv"), default=True)
        _add_bool(parts, "--html", "--no-html", values.get("save_html"), default=True)
        _add_bool(
            parts,
            "--offline-html",
            "--cdn-html",
            values.get("offline_html"),
            default=True,
        )

    elif tool_id == "kmall_extractor":
        parts.append("kmall-extract")
        parts.append(_quote(str(values.get("input_path") or "<KMALL_FILE_OR_FOLDER>")))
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
            parts, "--1hz", "--native-rate", values.get("resample_1hz"), default=True
        )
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

    else:
        parts.append(tool_id)

    return " ".join(parts)
