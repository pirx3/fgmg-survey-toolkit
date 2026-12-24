"""Tests for BOL-Weather openpyxl reader, corrected Wind Force Shares math, CLI, and GUI."""

from __future__ import annotations

import threading
from datetime import datetime
from pathlib import Path

import openpyxl
import pytest
from PySide6.QtCore import QSettings
from PySide6.QtWidgets import QApplication
from typer.testing import CliRunner

from fgmg_survey_toolkit.cli import app as cli_app
from fgmg_survey_toolkit.core.models import OperationCancelledError
from fgmg_survey_toolkit.core.project import ProjectConfig
from fgmg_survey_toolkit.core.readers.weather import (
    COMPASS_16_DEGREES,
    read_bol_weather_excel,
)
from fgmg_survey_toolkit.core.tools.weather_plots import (
    WeatherPlotsConfig,
    WeatherSummaryStats,
    compute_wind_force_shares,
    make_weather_plotly_figure,
    run_weather_plots,
)
from fgmg_survey_toolkit.gui.app import MainWindow


@pytest.fixture(scope="session")
def qapp() -> QApplication:
    existing = QApplication.instance()
    if isinstance(existing, QApplication):
        return existing
    return QApplication([])


def _build_bol_xlsx(path: Path) -> Path:
    """Create a realistic BOL-Weather .xlsx workbook matching Fugro column layout."""
    wb = openpyxl.Workbook()
    ws = wb.active
    assert ws is not None
    ws.title = "BOL-Weather"

    # Rows 1-4: BOL title/header metadata (skipped via skip_rows=4)
    for _ in range(4):
        ws.append(["BOL Header"] * 16)

    # Columns: 0=date, 5=segment, 6=directionStr, 7=speed(Bft), 8=speed_kn, 9=seaState, 14=pressure, 15=temp
    records = [
        # (dt, segment, dir, bft, kn, seastate, pressure, temp)
        (datetime(2025, 7, 1, 0, 15), "SEG A", "N", 3, 9.5, 2, 1013.4, 18.7),
        (datetime(2025, 7, 1, 6, 15), "SEG A", "N", 5, 19.2, 3, 1012.1, 19.4),
        (datetime(2025, 7, 1, 12, 15), "SEG A", "NW", 7, 30.1, 4, 1009.8, 21.2),
        (
            datetime(2025, 7, 1, 18, 15),
            "SEG A",
            "",
            0,
            0.0,
            0,
            1011.0,
            20.1,
        ),  # calm with blank dir
        (
            datetime(2025, 7, 2, 0, 0),
            "SEG A",
            "CALM",
            0,
            0.5,
            0,
            1014.2,
            17.5,
        ),  # calm with CALM dir
        (datetime(2025, 7, 2, 6, 0), "SEG A", "VAR", 2, 5.4, 1, 1015.0, 18.0),
        (datetime(2025, 7, 2, 12, 0), "SEG A", "SW", 11, 58.0, 6, 998.5, 16.2),
        (datetime(2025, 7, 2, 18, 0), "SEG A", "E", 4, 14.0, 2, 1010.3, 17.8),
        # Different segment
        (datetime(2025, 7, 3, 0, 0), "SEG B", "S", 2, 6.0, 1, 1016.0, 22.0),
    ]
    for dt_val, seg, d_str, bft, kn, ss, pres, temp in records:
        row = [None] * 16
        row[0] = dt_val
        row[5] = seg
        row[6] = d_str
        row[7] = bft
        row[8] = kn
        row[9] = ss
        row[14] = pres
        row[15] = temp
        ws.append(row)

    wb.save(path)
    return path


def test_bol_reader_fixes_date_filtering_floats_and_format_guard(
    tmp_path: Path,
) -> None:
    xlsx = _build_bol_xlsx(tmp_path / "bol_sample.xlsx")

    # Non-exact-hour timestamps (00:15, 06:15) must NOT be dropped, floats must be preserved
    df = read_bol_weather_excel(
        xlsx,
        segment="seg a",
        start_date="2025-07-01",
        end_date="2025-07-01",
    )
    assert len(df) == 4
    assert df["temperature"].iloc[0] == pytest.approx(18.7)
    assert df["airPressure"].iloc[0] == pytest.approx(1013.4)
    assert df["speed_kn"].iloc[0] == pytest.approx(9.5)

    # Reject legacy .xls with clear message
    bad_xls = tmp_path / "legacy.xls"
    bad_xls.write_bytes(b"not-xlsx")
    with pytest.raises(ValueError, match="openpyxl"):
        read_bol_weather_excel(bad_xls)


def test_wind_force_shares_math_16_sectors_calm_and_numerical_order(
    tmp_path: Path,
) -> None:
    xlsx = _build_bol_xlsx(tmp_path / "bol_math.xlsx")
    df = read_bol_weather_excel(xlsx, segment="SEG A")

    # 6-hour interval -> 4 records/day; SEG A has 2 calm rows (0.5 days total)
    shares = compute_wind_force_shares(df, recording_interval_hours=6.0, units="Bft")

    # Must have EXACTLY 16 compass sectors (0.0..337.5), never 17 (no 360.0 wrap)
    assert list(shares.index) == list(COMPASS_16_DEGREES)
    assert len(shares.index) == 16

    # Must be in strict numerical Beaufort order, starting with calm (NOT alphabetical)
    assert list(shares.columns) == [
        "calm",
        "0 - 2 Bft",
        "2 - 4 Bft",
        "4 - 6 Bft",
        "6 - 8 Bft",
        "8 - 10 Bft",
        "10 - 12 Bft",
    ]

    # Calm total across all 16 sectors = 2 records / 4 rec/day = 0.50 days (no double counting!)
    assert shares["calm"].sum() == pytest.approx(0.5)
    # North (0°) has 1 record at 3 Bft (2-4) and 1 record at 5 Bft (4-6) = 0.25 days each
    assert shares.loc[0.0, "2 - 4 Bft"] == pytest.approx(0.25)
    assert shares.loc[0.0, "4 - 6 Bft"] == pytest.approx(0.25)
    # SW (225°) has 1 record at 11 Bft (10-12) = 0.25 days
    assert shares.loc[225.0, "10 - 12 Bft"] == pytest.approx(0.25)


def test_run_weather_plots_and_cli_with_project(tmp_path: Path) -> None:
    xlsx = _build_bol_xlsx(tmp_path / "VESSEL_BOL.xlsx")
    out_dir = tmp_path / "weather_out"

    result = run_weather_plots(
        WeatherPlotsConfig(
            excel_path=xlsx,
            output_folder=out_dir,
            recording_interval_hours=6.0,
            vessel="Arctic",
            save_png=True,
            offline_html=False,
        )
    )
    assert result.stats.total_records == 9
    assert result.stats.calm_records == 2
    assert result.stats.var_records == 1
    assert result.pdf_file is not None and result.pdf_file.is_file()
    assert len(result.png_files) == 7
    assert result.csv_file is not None and result.csv_file.is_file()
    assert result.html_file is not None and result.html_file.is_file()

    # Interactive Weather HTML must plot both Air Temp (°C) and Air Pressure (hPa)
    df_all = read_bol_weather_excel(xlsx)
    weather_fig = make_weather_plotly_figure(
        df_all,
        result.wind_force_table,
        result.stats,
        WeatherPlotsConfig(excel_path=xlsx, output_folder=out_dir, vessel="Arctic"),
    )
    trace_names = {t.name for t in weather_fig.data}
    assert "Air Temp (°C)" in trace_names
    assert "Air Pressure (hPa)" in trace_names

    # CLI test with TOML project file
    proj_file = tmp_path / "arctic.toml"
    ProjectConfig(
        name="Weather Campaign",
        client="ISPRA",
        vessel="Arctic",
        default_output_folder="cli_weather_out",
    ).save(proj_file)

    runner = CliRunner()
    res = runner.invoke(
        cli_app,
        [
            "weather-plots",
            str(xlsx),
            "--project-file",
            str(proj_file),
            "--segment",
            "SEG A",
            "--cdn-html",
        ],
    )
    assert res.exit_code == 0, res.output
    cli_out = tmp_path / "cli_weather_out"
    assert list(cli_out.glob("*_Weather_Report.pdf"))
    assert list(cli_out.glob("*_Weather_Report.html"))
    assert list(cli_out.glob("*_Wind_Force_Shares.csv"))


def test_gui_switches_to_weather_plots(qapp: QApplication, tmp_path: Path) -> None:
    proj_file = tmp_path / "proj.toml"
    ProjectConfig(
        name="Metocean Ops",
        client="ASN",
        vessel="Fugro Supporter",
    ).save(proj_file)

    settings = QSettings(str(tmp_path / "settings.ini"), QSettings.Format.IniFormat)
    window = MainWindow(settings=settings)
    window.set_active_project(ProjectConfig.load(proj_file))

    window._tool_list.setCurrentRow(6)
    assert window.current_form.tool.tool_id == "weather_plots"
    vals = window.current_form.get_values()
    assert vals["vessel"] == "Fugro Supporter"
    assert vals["project_name"] == "Metocean Ops"
    assert vals["sheet_name"] == "BOL-Weather"
    assert vals["recording_interval_hours"] == pytest.approx(6.0)
    assert vals["save_png"] is False
    window.close()


def test_weather_plots_renders_project_and_client_in_plotly_and_pdf_metadata(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from matplotlib.backends.backend_pdf import PdfPages

    xlsx = _build_bol_xlsx(tmp_path / "bol_meta.xlsx")
    out_dir = tmp_path / "out_meta"

    captured_mpl_titles: list[str] = []
    orig_savefig = PdfPages.savefig

    def _capture_savefig(
        self: PdfPages, figure: object = None, *args: object, **kwargs: object
    ) -> object:
        if figure is not None and hasattr(figure, "axes"):
            for ax in figure.axes:
                title = ax.get_title()
                if title:
                    captured_mpl_titles.append(title)
            if hasattr(figure, "get_suptitle"):
                suptitle = figure.get_suptitle()
                if suptitle:
                    captured_mpl_titles.append(suptitle)
        return orig_savefig(self, figure, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(PdfPages, "savefig", _capture_savefig)

    cfg = WeatherPlotsConfig(
        excel_path=xlsx,
        output_folder=out_dir,
        vessel="Arctic",
        project_name="North Sea Survey",
        client_name="ACME Energy",
        save_pdf=True,
        save_html=True,
        save_png=False,
        save_csv=False,
        offline_html=False,
    )
    result = run_weather_plots(cfg)

    assert result.html_file is not None and result.html_file.is_file()
    html_text = result.html_file.read_text(encoding="utf-8")
    assert "Project: North Sea Survey" in html_text
    assert "Client: ACME Energy" in html_text

    df_all = read_bol_weather_excel(xlsx)
    fig = make_weather_plotly_figure(df_all, result.wind_force_table, result.stats, cfg)
    title_text = fig.layout.title.text
    assert "Project: North Sea Survey" in title_text
    assert "Client: ACME Energy" in title_text

    assert result.pdf_file is not None and result.pdf_file.is_file()
    pdf_bytes = result.pdf_file.read_bytes()
    assert b"/Subject (Project: North Sea Survey | Client: ACME Energy)" in pdf_bytes

    # Matplotlib figure titles remain unchanged (no project/client injected)
    assert captured_mpl_titles
    assert all("North Sea Survey" not in t for t in captured_mpl_titles)
    assert all("ACME Energy" not in t for t in captured_mpl_titles)


def test_run_weather_plots_excludes_calm_and_nan_speed_from_directional_stats(
    tmp_path: Path,
) -> None:
    xlsx = tmp_path / "bol_calm_nan_dir.xlsx"
    wb = openpyxl.Workbook()
    ws = wb.active
    assert ws is not None
    ws.title = "BOL-Weather"
    for _ in range(4):
        ws.append(["BOL Header"] * 16)

    records: list[tuple[object, ...]] = [
        (datetime(2025, 7, 1, 0, 0), "SEG A", "N", 4, 14.0, 2, 1012.0, 18.0),
        (datetime(2025, 7, 1, 6, 0), "SEG A", "SW", 6, 24.0, 3, 1010.0, 19.0),
        # Calm row that still has a compass direction label
        (datetime(2025, 7, 1, 12, 0), "SEG A", "N", 0, 0.0, 0, 1013.0, 20.0),
        # NaN-speed row that still has a compass direction label
        (datetime(2025, 7, 1, 18, 0), "SEG A", "E", None, None, 1, 1014.0, 18.5),
    ]
    for dt_val, seg, d_str, bft, kn, ss, pres, temp in records:
        row: list[object] = [None] * 16
        row[0] = dt_val
        row[5] = seg
        row[6] = d_str
        row[7] = bft
        row[8] = kn
        row[9] = ss
        row[14] = pres
        row[15] = temp
        ws.append(row)
    wb.save(xlsx)

    result = run_weather_plots(
        WeatherPlotsConfig(
            excel_path=xlsx,
            output_folder=tmp_path / "out_dir_filter",
            save_pdf=False,
            save_png=False,
            save_csv=False,
            save_html=False,
        )
    )

    assert result.stats.total_records == 4
    assert result.stats.calm_records == 1
    assert result.stats.directional_wind_records == 2


def test_make_weather_plotly_figure_respects_config_date_format(
    tmp_path: Path,
) -> None:
    xlsx = _build_bol_xlsx(tmp_path / "bol_date_fmt.xlsx")
    df = read_bol_weather_excel(xlsx)
    wind_force_df = compute_wind_force_shares(df, recording_interval_hours=6.0)
    stats = WeatherSummaryStats(
        total_records=len(df),
        directional_wind_records=6,
        calm_records=2,
        var_records=1,
        total_days=len(df) / 4.0,
        date_min=df["date"].min(),
        date_max=df["date"].max(),
        max_wind_bft=11.0,
        max_wind_kn=58.0,
        mean_temp_c=19.0,
        mean_pressure_hpa=1011.0,
    )
    cfg = WeatherPlotsConfig(
        excel_path=xlsx,
        output_folder=tmp_path / "out_date_fmt",
        vessel="Arctic",
        date_format="%Y-%m-%d",
    )

    fig = make_weather_plotly_figure(df, wind_force_df, stats, cfg)
    title_text = fig.layout.title.text
    assert "2025-07-01" in title_text
    assert "2025-07-03" in title_text
    assert "01 Jul 2025" not in title_text


def test_run_weather_plots_checks_cancel_event_after_excel_load_and_before_exports(
    tmp_path: Path,
) -> None:
    xlsx = _build_bol_xlsx(tmp_path / "bol_cancel.xlsx")
    out_dir = tmp_path / "out_cancel_20"
    cancel_event = threading.Event()
    seen_progress: list[int] = []

    def _on_progress_20(pct: int) -> None:
        seen_progress.append(pct)
        if pct >= 20:
            cancel_event.set()

    with pytest.raises(OperationCancelledError):
        run_weather_plots(
            WeatherPlotsConfig(
                excel_path=xlsx,
                output_folder=out_dir,
                save_pdf=True,
                save_png=True,
                save_csv=True,
                save_html=True,
                offline_html=False,
            ),
            progress=_on_progress_20,
            cancel_event=cancel_event,
        )

    assert seen_progress == [20]
    assert list(out_dir.iterdir()) == []

    # Also verify cancellation right before CSV/HTML export (progress 85)
    out_dir_85 = tmp_path / "out_cancel_85"
    cancel_85 = threading.Event()

    def _on_progress_85(pct: int) -> None:
        if pct >= 85:
            cancel_85.set()

    with pytest.raises(OperationCancelledError):
        run_weather_plots(
            WeatherPlotsConfig(
                excel_path=xlsx,
                output_folder=out_dir_85,
                save_pdf=False,
                save_png=False,
                save_csv=True,
                save_html=True,
                offline_html=False,
            ),
            progress=_on_progress_85,
            cancel_event=cancel_85,
        )

    assert list(out_dir_85.iterdir()) == []
