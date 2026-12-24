"""Pure-Python HTML and Markdown report generators for Kongsberg KMALL `#IOP` runtime parameters."""

from __future__ import annotations

import html
from datetime import datetime
from pathlib import Path

from fgmg_survey_toolkit.core.readers.kmall import (
    KmallRuntimeInterval,
    KmallRuntimeSummary,
)
from fgmg_survey_toolkit.core.reporting import COLOR_SV, format_duration_seconds

_MAX_TIMELINE_PARAM_COLS = 8


def _esc(value: object) -> str:
    return html.escape(str(value), quote=True)


def _md_esc(value: object) -> str:
    return str(value).replace("|", r"\|").replace("\n", " ").strip()


def _split_section_param(full_key: str) -> tuple[str, str]:
    if " / " in full_key:
        sec, param = full_key.split(" / ", 1)
        return sec.strip(), param.strip()
    return "General", full_key.strip()


def _short_param_label(full_key: str) -> str:
    _, param = _split_section_param(full_key)
    return param


def _format_dt(dt: datetime | None) -> str:
    if dt is None:
        return "—"
    return dt.strftime("%Y-%m-%d %H:%M:%S")


def _format_duration(start: datetime, end: datetime) -> str:
    return format_duration_seconds((end - start).total_seconds())


def _format_ping_range(first_ping: int | None, last_ping: int | None) -> str:
    if first_ping is None or last_ping is None:
        return "—"
    if first_ping == last_ping:
        return str(first_ping)
    return f"{first_ping} – {last_ping}"


def _format_file_list(files: list[str]) -> str:
    if not files:
        return "—"
    if len(files) == 1:
        return files[0]
    if len(files) == 2:
        return f"{files[0]}, {files[1]}"
    return f"{files[0]} … {files[-1]} ({len(files)} files)"


def _format_changes_plain(interval: KmallRuntimeInterval) -> str:
    if interval.interval_index == 1 and not interval.changed_from_prev:
        return "(Initial settings)"
    if not interval.changed_from_prev:
        return "—"
    parts: list[str] = []
    for key, (old_v, new_v) in interval.changed_from_prev.items():
        short_k = _short_param_label(key)
        parts.append(f"{short_k}: {old_v or '—'} → {new_v or '—'}")
    return "; ".join(parts)


def _format_time_span(summary: KmallRuntimeSummary) -> str:
    if summary.start_utc and summary.end_utc:
        return f"{_format_dt(summary.start_utc)} → {_format_dt(summary.end_utc)} UTC"
    return "—"


def _build_timeline_headers(
    summary: KmallRuntimeSummary,
) -> tuple[list[str], bool]:
    show_param_cols = 0 < len(summary.changing_param_keys) <= _MAX_TIMELINE_PARAM_COLS
    headers = [
        "#",
        "Ping Range",
        "Pings",
        "From (UTC)",
        "To (UTC)",
        "Duration",
        "File(s)",
    ]
    if show_param_cols:
        headers.extend(_short_param_label(k) for k in summary.changing_param_keys)
    headers.append("Changed Parameters")
    return headers, show_param_cols


def _render_md_timeline_section(summary: KmallRuntimeSummary) -> list[str]:
    lines: list[str] = [
        "## 1. Runtime Parameter Intervals (Grouped by Active Settings)",
        "",
    ]
    headers, show_param_cols = _build_timeline_headers(summary)
    lines.append("| " + " | ".join(_md_esc(h) for h in headers) + " |")
    lines.append("| " + " | ".join("---" for _ in headers) + " |")

    for iv in summary.intervals:
        row: list[str] = [
            str(iv.interval_index),
            _format_ping_range(iv.first_ping, iv.last_ping),
            f"{iv.ping_count:,}" if summary.total_pings > 0 else "—",
            _format_dt(iv.start_utc),
            _format_dt(iv.end_utc),
            _format_duration(iv.start_utc, iv.end_utc),
            _format_file_list(iv.source_files),
        ]
        if show_param_cols:
            for key in summary.changing_param_keys:
                val = iv.params.get(key, "—")
                if key in iv.changed_from_prev:
                    row.append(f"**{_md_esc(val)}**")
                else:
                    row.append(_md_esc(val))
        row.append(_md_esc(_format_changes_plain(iv)))
        lines.append("| " + " | ".join(row) + " |")

    if not summary.changing_param_keys:
        lines.append("")
        lines.append(
            "> No runtime parameter changes were detected across the scanned dataset."
        )
    return lines


def _render_md_baseline_section(summary: KmallRuntimeSummary) -> list[str]:
    lines: list[str] = [
        "",
        "## 2. Baseline Parameters (Constant Across Entire Dataset)",
        "",
    ]
    if summary.constant_params:
        lines.append("| Section | Parameter | Value |")
        lines.append("| --- | --- | --- |")
        for key, val in summary.constant_params.items():
            sec, param = _split_section_param(key)
            lines.append(f"| {_md_esc(sec)} | {_md_esc(param)} | {_md_esc(val)} |")
    else:
        lines.append("_All parameters varied across intervals._")
    return lines


def _render_md_matrix_section(summary: KmallRuntimeSummary) -> list[str]:
    if len(summary.intervals) <= 1 or not summary.all_param_keys:
        return []
    lines: list[str] = [
        "",
        "## 3. Full Parameter Matrix (All Parameters × Intervals)",
        "",
    ]
    changing_set = set(summary.changing_param_keys)
    mat_headers = ["Section", "Parameter"] + [
        f"#{iv.interval_index} ({_format_ping_range(iv.first_ping, iv.last_ping)})"
        for iv in summary.intervals
    ]
    lines.append("| " + " | ".join(_md_esc(h) for h in mat_headers) + " |")
    lines.append("| " + " | ".join("---" for _ in mat_headers) + " |")
    for key in summary.all_param_keys:
        sec, param = _split_section_param(key)
        param_disp = f"**{_md_esc(param)}**" if key in changing_set else _md_esc(param)
        vals = []
        for iv in summary.intervals:
            raw_v = iv.params.get(key, "—")
            if key in iv.changed_from_prev:
                vals.append(f"**{_md_esc(raw_v)}**")
            else:
                vals.append(_md_esc(raw_v))
        lines.append(f"| {_md_esc(sec)} | {param_disp} | " + " | ".join(vals) + " |")
    return lines


def render_runtime_parameters_markdown(
    summary: KmallRuntimeSummary,
    *,
    title: str = "MBS Runtime Parameters Report",
    system_model: str = "",
    source_name: str = "",
    files_scanned: int = 1,
) -> str:
    """Render a 3-part GitHub-Flavored Markdown report of KMALL `#IOP` runtime parameters."""
    lines: list[str] = [f"# {title}", ""]

    ping_span = _format_ping_range(summary.first_ping, summary.last_ping)
    time_span = _format_time_span(summary)
    lines.append(f"- **Echo Sounder:** {system_model or 'Unknown'}")
    if source_name:
        lines.append(f"- **Source:** `{source_name}` ({files_scanned} file(s))")
    lines.append(f"- **Time Span (UTC):** {time_span}")
    lines.append(
        f"- **Ping Range:** {ping_span} ({summary.total_pings:,} unique pings)"
    )
    lines.append(
        f"- **Runtime Parameter States:** {len(summary.intervals)} interval(s) "
        f"(from {summary.total_iop_packets:,} `#IOP` packets"
        + (
            f", {summary.collapsed_zero_ping_states} zero-ping click(s) collapsed"
            if summary.collapsed_zero_ping_states > 0
            else ""
        )
        + ")"
    )
    lines.append(
        f"- **Parameters:** {len(summary.all_param_keys)} total — "
        f"{len(summary.constant_params)} constant, "
        f"{len(summary.changing_param_keys)} changed"
    )
    lines.append("")

    lines.extend(_render_md_timeline_section(summary))
    lines.extend(_render_md_baseline_section(summary))
    lines.extend(_render_md_matrix_section(summary))
    lines.append("")
    return "\n".join(lines)


def _render_html_timeline_rows(
    summary: KmallRuntimeSummary,
    *,
    show_param_cols: bool,
) -> str:
    rows_html: list[str] = []
    for iv in summary.intervals:
        cells: list[str] = [
            f'<td class="num">{iv.interval_index}</td>',
            f'<td class="mono">{_esc(_format_ping_range(iv.first_ping, iv.last_ping))}</td>',
            f'<td class="num">{iv.ping_count:,}</td>'
            if summary.total_pings > 0
            else '<td class="num">—</td>',
            f'<td class="mono">{_esc(_format_dt(iv.start_utc))}</td>',
            f'<td class="mono">{_esc(_format_dt(iv.end_utc))}</td>',
            f'<td class="mono">{_esc(_format_duration(iv.start_utc, iv.end_utc))}</td>',
            f'<td class="files" title="{_esc(", ".join(iv.source_files))}">'
            f"{_esc(_format_file_list(iv.source_files))}</td>",
        ]
        if show_param_cols:
            for key in summary.changing_param_keys:
                val = iv.params.get(key, "—")
                if key in iv.changed_from_prev:
                    old_v, new_v = iv.changed_from_prev[key]
                    tip = f"{_short_param_label(key)}: {old_v or '—'} → {new_v or '—'}"
                    cells.append(
                        f'<td class="cell-changed" title="{_esc(tip)}">{_esc(val)}</td>'
                    )
                else:
                    cells.append(f"<td>{_esc(val)}</td>")

        if iv.interval_index == 1 and not iv.changed_from_prev:
            diff_html = '<span class="pill pill-init">Initial settings</span>'
        elif iv.changed_from_prev:
            pills = [
                f'<span class="pill pill-diff">'
                f"<strong>{_esc(_short_param_label(key))}:</strong> "
                f"{_esc(old_v or '—')} &rarr; {_esc(new_v or '—')}</span>"
                for key, (old_v, new_v) in iv.changed_from_prev.items()
            ]
            diff_html = " ".join(pills)
        else:
            diff_html = "—"
        cells.append(f'<td class="diff-col">{diff_html}</td>')
        rows_html.append(f"<tr>{''.join(cells)}</tr>")
    return "".join(rows_html)


def _render_html_baseline_grid(summary: KmallRuntimeSummary) -> str:
    grouped_constant: dict[str, list[tuple[str, str]]] = {}
    for key, val in summary.constant_params.items():
        sec, param = _split_section_param(key)
        grouped_constant.setdefault(sec, []).append((param, val))

    baseline_cards_html: list[str] = []
    for sec, items in grouped_constant.items():
        rows = "".join(
            f'<tr class="filterable-row"><th>{_esc(p)}</th><td>{_esc(v)}</td></tr>'
            for p, v in items
        )
        baseline_cards_html.append(
            f'<div class="section-card">'
            f"<h3>{_esc(sec)}</h3>"
            f'<table class="kv-table">{rows}</table>'
            f"</div>"
        )
    if baseline_cards_html:
        return f'<div class="baseline-grid">{"".join(baseline_cards_html)}</div>'
    return '<div class="info-banner">All parameters changed across intervals.</div>'


def _render_html_matrix_table(summary: KmallRuntimeSummary) -> tuple[str, str]:
    changing_set = set(summary.changing_param_keys)
    mat_th = "<th>Section</th><th>Parameter</th>" + "".join(
        f"<th>#{iv.interval_index}<br>"
        f'<span class="sub-th">{_esc(_format_ping_range(iv.first_ping, iv.last_ping))}</span></th>'
        for iv in summary.intervals
    )
    mat_rows: list[str] = []
    for key in summary.all_param_keys:
        sec, param = _split_section_param(key)
        row_cls = (
            "matrix-row row-changing"
            if key in changing_set
            else "matrix-row row-constant"
        )
        row_cells = [
            f"<td>{_esc(sec)}</td>",
            f"<th>{_esc(param)}</th>",
        ]
        for iv in summary.intervals:
            val = iv.params.get(key, "—")
            if key in iv.changed_from_prev:
                old_v, new_v = iv.changed_from_prev[key]
                tip = f"{old_v or '—'} → {new_v or '—'}"
                row_cells.append(
                    f'<td class="cell-changed" title="{_esc(tip)}">{_esc(val)}</td>'
                )
            else:
                row_cells.append(f"<td>{_esc(val)}</td>")
        mat_rows.append(f'<tr class="{row_cls}">{"".join(row_cells)}</tr>')
    return mat_th, "".join(mat_rows)


def _runtime_report_css() -> str:
    return f"""    :root {{
      --navy: {COLOR_SV};
      --navy-light: #e8eff8;
      --border: #d5dde8;
      --bg: #f6f8fb;
      --card: #ffffff;
      --text: #0f172a;
      --muted: #475569;
      --amber-bg: #fef3c7;
      --amber-border: #f59e0b;
      --amber-text: #92400e;
    }}
    * {{ box-sizing: border-box; }}
    body {{
      margin: 0;
      padding: 24px;
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Helvetica, Arial, sans-serif;
      color: var(--text);
      background: var(--bg);
      font-size: 13px;
      line-height: 1.45;
    }}
    .container {{
      max-width: 1440px;
      margin: 0 auto;
    }}
    header {{
      background: var(--card);
      border-left: 5px solid var(--navy);
      border-radius: 8px;
      padding: 16px 20px;
      box-shadow: 0 1px 4px rgba(15, 23, 42, 0.08);
      margin-bottom: 18px;
    }}
    header h1 {{
      margin: 0;
      font-size: 20px;
      color: var(--navy);
    }}
    header p {{
      margin: 4px 0 0;
      color: var(--muted);
      font-size: 13px;
    }}
    .kpi-grid {{
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(180px, 1fr));
      gap: 12px;
      margin-bottom: 20px;
    }}
    .kpi-card {{
      background: var(--card);
      border: 1px solid var(--border);
      border-radius: 8px;
      padding: 12px 14px;
    }}
    .kpi-label {{
      font-size: 11px;
      text-transform: uppercase;
      letter-spacing: 0.04em;
      color: var(--muted);
      font-weight: 600;
    }}
    .kpi-value {{
      margin-top: 4px;
      font-size: 17px;
      font-weight: 700;
      color: var(--navy);
    }}
    .kpi-sub {{
      margin-top: 2px;
      font-size: 11px;
      color: var(--muted);
    }}
    section {{
      background: var(--card);
      border: 1px solid var(--border);
      border-radius: 8px;
      padding: 16px 18px;
      margin-bottom: 18px;
      box-shadow: 0 1px 3px rgba(15, 23, 42, 0.05);
    }}
    .section-head {{
      display: flex;
      justify-content: space-between;
      align-items: center;
      gap: 12px;
      flex-wrap: wrap;
      margin-bottom: 12px;
    }}
    h2 {{
      margin: 0;
      font-size: 15px;
      color: var(--navy);
    }}
    .filter-input {{
      border: 1px solid var(--border);
      border-radius: 5px;
      padding: 5px 10px;
      font-size: 12px;
      min-width: 220px;
    }}
    .table-wrap {{
      overflow-x: auto;
    }}
    table.data-table {{
      width: 100%;
      border-collapse: collapse;
      font-size: 12px;
    }}
    table.data-table th {{
      background: var(--navy);
      color: #ffffff;
      text-align: left;
      padding: 7px 9px;
      font-weight: 600;
      white-space: nowrap;
      position: sticky;
      top: 0;
    }}
    table.data-table td {{
      padding: 6px 9px;
      border-bottom: 1px solid var(--border);
      vertical-align: top;
    }}
    table.data-table tbody tr:nth-child(even) {{
      background: #fafbfd;
    }}
    table.data-table tbody tr:hover {{
      background: var(--navy-light);
    }}
    .sub-th {{
      font-weight: 400;
      font-size: 10px;
      opacity: 0.85;
    }}
    .mono {{
      font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
      white-space: nowrap;
    }}
    .num {{
      text-align: right;
      font-variant-numeric: tabular-nums;
      white-space: nowrap;
    }}
    .files {{
      max-width: 240px;
      white-space: nowrap;
      overflow: hidden;
      text-overflow: ellipsis;
    }}
    .cell-changed {{
      background: var(--amber-bg) !important;
      color: var(--amber-text);
      font-weight: 700;
      border-left: 2px solid var(--amber-border);
    }}
    .diff-col {{
      min-width: 200px;
    }}
    .pill {{
      display: inline-block;
      padding: 2px 7px;
      border-radius: 4px;
      font-size: 11px;
      margin: 1px 4px 1px 0;
    }}
    .pill-init {{
      background: #e2e8f0;
      color: #334155;
      font-weight: 600;
    }}
    .pill-diff {{
      background: var(--amber-bg);
      color: var(--amber-text);
      border: 1px solid #fcd34d;
    }}
    .info-banner {{
      margin-top: 10px;
      padding: 9px 12px;
      border-radius: 6px;
      background: var(--navy-light);
      color: var(--navy);
      font-weight: 500;
      font-size: 12px;
    }}
    .baseline-grid {{
      display: grid;
      grid-template-columns: repeat(auto-fill, minmax(300px, 1fr));
      gap: 12px;
    }}
    .section-card {{
      border: 1px solid var(--border);
      border-radius: 6px;
      padding: 10px 12px;
      background: #fcfdff;
    }}
    .section-card h3 {{
      margin: 0 0 8px;
      font-size: 13px;
      color: var(--navy);
      border-bottom: 1px solid var(--border);
      padding-bottom: 4px;
    }}
    table.kv-table {{
      width: 100%;
      border-collapse: collapse;
      font-size: 12px;
    }}
    table.kv-table th {{
      text-align: left;
      font-weight: 500;
      color: var(--muted);
      padding: 3px 8px 3px 0;
    }}
    table.kv-table td {{
      text-align: right;
      font-weight: 600;
      color: var(--text);
      padding: 3px 0;
    }}
    details summary {{
      cursor: pointer;
      font-size: 15px;
      font-weight: 700;
      color: var(--navy);
      user-select: none;
    }}
    .matrix-controls {{
      margin: 10px 0;
      display: flex;
      gap: 14px;
      align-items: center;
      flex-wrap: wrap;
    }}
    .matrix-row.row-changing > th {{
      color: var(--amber-text);
      font-weight: 700;
    }}
    @media print {{
      body {{ background: #ffffff; padding: 0; }}
      .filter-input, .matrix-controls {{ display: none; }}
      section {{ box-shadow: none; break-inside: avoid; }}
    }}"""


def _runtime_report_js() -> str:
    return """    (function () {
      function wireTableFilter(inputId, selector) {
        const input = document.getElementById(inputId);
        if (!input) return;
        input.addEventListener("input", function () {
          const q = input.value.trim().toLowerCase();
          document.querySelectorAll(selector).forEach(function (row) {
            row.style.display = !q || row.textContent.toLowerCase().includes(q) ? "" : "none";
          });
        });
      }

      wireTableFilter("timeline-filter", "#timeline-table tbody tr");
      wireTableFilter("baseline-filter", ".baseline-grid .filterable-row");

      const chkChanged = document.getElementById("chk-changed-only");
      const matFilter = document.getElementById("matrix-filter");
      function updateMatrix() {
        const onlyChanged = chkChanged && chkChanged.checked;
        const q = matFilter ? matFilter.value.trim().toLowerCase() : "";
        document.querySelectorAll("#matrix-table tbody tr").forEach(function (row) {
          const matchChanged = !onlyChanged || row.classList.contains("row-changing");
          const matchText = !q || row.textContent.toLowerCase().includes(q);
          row.style.display = matchChanged && matchText ? "" : "none";
        });
      }
      if (chkChanged) chkChanged.addEventListener("change", updateMatrix);
      if (matFilter) matFilter.addEventListener("input", updateMatrix);
    })();"""


def render_runtime_parameters_html(
    summary: KmallRuntimeSummary,
    *,
    title: str = "MBS Runtime Parameters Report",
    system_model: str = "",
    source_name: str = "",
    files_scanned: int = 1,
) -> str:
    """Render a self-contained offline HTML report with 3-part runtime parameter views."""
    safe_title = _esc(title)
    ping_span = _format_ping_range(summary.first_ping, summary.last_ping)
    time_span = _format_time_span(summary)

    subtitle_parts: list[str] = []
    if system_model:
        subtitle_parts.append(system_model)
    if source_name:
        subtitle_parts.append(f"Source: {source_name} ({files_scanned} file(s))")
    subtitle_parts.append(time_span)
    safe_subtitle = _esc(" · ".join(subtitle_parts))

    collapsed_note = (
        f" · {summary.collapsed_zero_ping_states} transient 0-ping click(s) collapsed"
        if summary.collapsed_zero_ping_states > 0
        else ""
    )

    timeline_headers, show_param_cols = _build_timeline_headers(summary)
    th_html = "".join(f"<th>{_esc(h)}</th>" for h in timeline_headers)
    timeline_rows_html = _render_html_timeline_rows(
        summary, show_param_cols=show_param_cols
    )
    no_changes_banner = (
        '<div class="info-banner">No runtime parameter changes were detected across the scanned dataset.</div>'
        if not summary.changing_param_keys
        else ""
    )
    baseline_grid_html = _render_html_baseline_grid(summary)
    mat_th, mat_rows_html = _render_html_matrix_table(summary)

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>{safe_title}</title>
  <style>
{_runtime_report_css()}
  </style>
</head>
<body>
  <div class="container">
    <header>
      <h1>{safe_title}</h1>
      <p>{safe_subtitle}</p>
    </header>

    <div class="kpi-grid">
      <div class="kpi-card">
        <div class="kpi-label">Ping Range</div>
        <div class="kpi-value">{_esc(ping_span)}</div>
        <div class="kpi-sub">{summary.total_pings:,} unique pings</div>
      </div>
      <div class="kpi-card">
        <div class="kpi-label">Parameter Intervals</div>
        <div class="kpi-value">{len(summary.intervals)}</div>
        <div class="kpi-sub">{summary.total_iop_packets:,} #IOP packets{_esc(collapsed_note)}</div>
      </div>
      <div class="kpi-card">
        <div class="kpi-label">Changed Parameters</div>
        <div class="kpi-value">{len(summary.changing_param_keys)}</div>
        <div class="kpi-sub">of {len(summary.all_param_keys)} total parameters</div>
      </div>
      <div class="kpi-card">
        <div class="kpi-label">Constant Baseline</div>
        <div class="kpi-value">{len(summary.constant_params)}</div>
        <div class="kpi-sub">unchanged across all pings</div>
      </div>
    </div>

    <section>
      <div class="section-head">
        <h2>1. Runtime Parameter Intervals (Grouped by Active Settings)</h2>
        <input type="search" id="timeline-filter" class="filter-input" placeholder="Filter intervals, pings, files, or changes…" />
      </div>
      <div class="table-wrap">
        <table class="data-table" id="timeline-table">
          <thead><tr>{th_html}</tr></thead>
          <tbody>{timeline_rows_html}</tbody>
        </table>
      </div>
      {no_changes_banner}
    </section>

    <section>
      <div class="section-head">
        <h2>2. Baseline Parameters (Constant Across Entire Dataset)</h2>
        <input type="search" id="baseline-filter" class="filter-input" placeholder="Search baseline parameters…" />
      </div>
      {baseline_grid_html}
    </section>

    <section>
      <details>
        <summary>3. Full Parameter Snapshot Matrix ({len(summary.all_param_keys)} Parameters &times; {len(summary.intervals)} Interval(s))</summary>
        <div class="matrix-controls">
          <label><input type="checkbox" id="chk-changed-only" /> Show changed parameters only</label>
          <input type="search" id="matrix-filter" class="filter-input" placeholder="Search parameter matrix…" />
        </div>
        <div class="table-wrap">
          <table class="data-table" id="matrix-table">
            <thead><tr>{mat_th}</tr></thead>
            <tbody>{mat_rows_html}</tbody>
          </table>
        </div>
      </details>
    </section>
  </div>

  <script>
{_runtime_report_js()}
  </script>
</body>
</html>
"""


def write_runtime_parameters_reports(
    summary: KmallRuntimeSummary,
    output_folder: Path,
    base_prefix: str,
    *,
    title: str = "MBS Runtime Parameters Report",
    system_model: str = "",
    source_name: str = "",
    files_scanned: int = 1,
) -> tuple[Path, Path]:
    """Write both HTML and Markdown MBS runtime parameter reports to `output_folder`."""
    output_folder.mkdir(parents=True, exist_ok=True)
    html_path = output_folder / f"{base_prefix}_Runtime_Parameters.html"
    md_path = output_folder / f"{base_prefix}_Runtime_Parameters.md"

    html_doc = render_runtime_parameters_html(
        summary,
        title=title,
        system_model=system_model,
        source_name=source_name,
        files_scanned=files_scanned,
    )
    md_doc = render_runtime_parameters_markdown(
        summary,
        title=title,
        system_model=system_model,
        source_name=source_name,
        files_scanned=files_scanned,
    )

    html_path.write_text(html_doc, encoding="utf-8")
    md_path.write_text(md_doc, encoding="utf-8")
    return html_path, md_path
