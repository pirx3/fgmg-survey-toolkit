"""Unit and integration tests for SVP readers (.unb, .asvp, .s01, .m1), reporting, CLI, and GUI."""

from __future__ import annotations

import json
import threading
from pathlib import Path

import pytest
from PySide6.QtCore import QSettings
from PySide6.QtWidgets import QApplication
from typer.testing import CliRunner

from fgmg_survey_toolkit.cli import app as cli_app
from fgmg_survey_toolkit.core.models import OperationCancelledError, SvpReportConfig
from fgmg_survey_toolkit.core.project import ProjectConfig
from fgmg_survey_toolkit.core.readers import (
    decimal_degrees_to_ddm,
    discover_svp_files,
    extract_probe_type,
    extract_profile_number,
    read_svp_file,
)
from fgmg_survey_toolkit.core.tools.svp_report import (
    make_svp_plotly_figure,
    run_svp_report,
)
from fgmg_survey_toolkit.gui.app import MainWindow

REAL_UNB_DIR = Path("/home/paul/Developer/QGIS-Processing-Scripts/test-data/svp/unb")
REAL_LOGO_PATH = Path("/home/paul/Developer/Dataplotter/resources/fugro_logo.png")
REAL_MVP_DIR = Path("/home/paul/Developer/Dataplotter/test-data/input/comparison")

SAMPLE_UNB = """# File format version 2021.2.0
# header comment
54.500000 8.250000 # lat and long of observation
2025 180 14:30:00 # date and time of observation
# index depth sv temp salinity
0 0.00 1498.00 16.50 34.10
1 2.00 1499.10 16.20 34.20
2 10.00 1500.50 15.00 34.50
3 25.00 1502.20 12.10 34.80
"""

SAMPLE_ASVP = """( SoundVelocity 1.0 0 20250721120000 54.50 -8.25 100 0 0 )
0.0 1499.0
5.0 1500.2
15.0 1501.4
30.0 1503.1
"""

SAMPLE_S01 = """$MVS01,00103,0180,150111,01,11,2024,0.00,1529.97,21.801,38.2886,
2.07,1530.04,21.801,38.2886,
10.50,1528.40,19.500,38.2000,
25.00,1525.10,16.200,38.1500,
4046.12,N,00945.49,E,0.0,AML_CTD_SV*7A\\
"""

SAMPLE_M1 = """Index: 0142
LAT ( ddmm.mmmmmmm,N):  4046.1188620,N
LON (dddmm.mmmmmmm,E): 00945.4909740,E
Time (hh|mm|ss.s): 01:17:47.0
Date (dd/mm/yyyy): 07/11/2024
SER1 Type: 30, AML_CTD_SV
<END_OF_HEADER>

   Press,   Depth,      SV,   Temp,   Cond,    Sal,  Density,   LOPC, ANLG0
    dbar,       m,     m/s,      C,  mS/cm, PSS-78,   kg/m^3,  cnt/s,     V
    2.64,    2.62, 1525.89, 20.224, 52.179, 38.314, 1027.243,   0.0, 0.000
   15.00,   14.90, 1524.50, 18.100, 50.100, 38.200, 1027.100,   0.0, 0.000
   30.00,   29.80, 1522.10, 15.500, 48.000, 38.100, 1027.000,   0.0, 0.000
"""


@pytest.fixture(scope="session")
def qapp() -> QApplication:
    existing = QApplication.instance()
    if isinstance(existing, QApplication):
        return existing
    return QApplication([])


def test_helper_parsers() -> None:
    assert extract_profile_number("000_Cast_Test.unb") == 0
    assert extract_profile_number("004_VF_GBR.unb") == 4
    assert extract_profile_number("NoNumber.unb") is None

    assert extract_probe_type("001_Aramis_12112022_0750_CTD-45051.unb") == "CTD 45051"
    assert extract_probe_type("004_VF_GBR_NB.unb") is None

    assert decimal_degrees_to_ddm(54.5, is_lat=True) == "54° 30.000' N"
    assert decimal_degrees_to_ddm(-8.25, is_lat=False) == "8° 15.000' W"
    assert decimal_degrees_to_ddm(None, is_lat=True) == "Unknown"


def test_read_all_four_svp_formats(tmp_path: Path) -> None:
    unb_file = tmp_path / "000_Test_CTD-1234.unb"
    unb_file.write_text(SAMPLE_UNB, encoding="utf-8")

    profile = read_svp_file(unb_file, remove_zero_depth=True, vessel_name="Arctic")
    assert profile.stats.svp_number == 0
    assert profile.stats.probe_type == "CTD 1234"
    assert profile.stats.count_samples == 3
    assert profile.stats.min_depth == pytest.approx(2.0)
    assert profile.stats.max_depth == pytest.approx(25.0)
    assert profile.stats.surface_sv == pytest.approx(1499.10)
    assert profile.stats.bottom_sv == pytest.approx(1502.20)
    assert profile.stats.date == "29/06/2025"
    assert profile.stats.time == "14:30"

    # Upcast order in ASVP: Surface SV must still be min depth SV, not iloc[0]
    asvp_upcast = tmp_path / "002_Upcast.asvp"
    asvp_upcast.write_text(
        "( SoundVelocity 1.0 0 202507211200 54 -8 100 0 0 )\n"
        "30.0 1503.1\n"
        "10.0 1500.5\n"
        "1.0 1498.2\n",
        encoding="utf-8",
    )
    upcast_prof = read_svp_file(asvp_upcast, remove_zero_depth=True)
    assert upcast_prof.stats.surface_sv == pytest.approx(1498.2)
    assert upcast_prof.stats.bottom_sv == pytest.approx(1503.1)

    # MVP S01
    s01_file = tmp_path / "119_MVP.s01"
    s01_file.write_text(SAMPLE_S01, encoding="utf-8")
    s01_prof = read_svp_file(s01_file, remove_zero_depth=True)
    assert s01_prof.stats.count_samples == 3
    assert s01_prof.stats.date == "01/11/2024"
    assert s01_prof.stats.time == "15:01"
    assert s01_prof.stats.probe_type == "AML_CTD_SV"
    assert s01_prof.stats.lat == pytest.approx(40 + 46.12 / 60.0)
    assert s01_prof.stats.lon == pytest.approx(9 + 45.49 / 60.0)

    # MVP M1
    m1_file = tmp_path / "119_MVP.m1"
    m1_file.write_text(SAMPLE_M1, encoding="utf-8")
    m1_prof = read_svp_file(m1_file, remove_zero_depth=True)
    assert m1_prof.stats.count_samples == 3
    assert m1_prof.stats.date == "07/11/2024"
    assert m1_prof.stats.time == "01:17"
    assert m1_prof.stats.probe_type == "AML_CTD_SV"
    assert m1_prof.stats.surface_sv == pytest.approx(1525.89)
    assert m1_prof.stats.bottom_sv == pytest.approx(1522.10)


@pytest.mark.skipif(not REAL_MVP_DIR.is_dir(), reason="Real MVP samples not present")
def test_real_mvp_s01_and_m1_files() -> None:
    s01_path = REAL_MVP_DIR / "119_20241107_0118_AML-CTD.s01"
    m1_path = REAL_MVP_DIR / "119_20241107_0118_AML-CTD.m1"
    if s01_path.is_file():
        s01 = read_svp_file(s01_path, max_depth=100.0)
        assert s01.stats.count_samples > 100
        assert s01.stats.max_depth is not None and s01.stats.max_depth <= 100.0
    if m1_path.is_file():
        m1 = read_svp_file(m1_path, max_depth=100.0)
        assert m1.stats.count_samples > 100
        assert m1.stats.probe_type == "AML_CTD_SV"


def test_plotly_top_axis_spacing(tmp_path: Path) -> None:
    unb_file = tmp_path / "001_Cast.unb"
    unb_file.write_text(SAMPLE_UNB, encoding="utf-8")
    prof = read_svp_file(unb_file)

    fig = make_svp_plotly_figure([prof], title="Test SVP")
    y_domain = fig.layout.yaxis.domain
    assert y_domain[1] <= 0.85
    assert fig.layout.xaxis2.visible is True
    assert fig.layout.xaxis3.visible is True
    assert fig.layout.xaxis3.position > y_domain[1]


def test_run_svp_report_batch_and_cancellation(tmp_path: Path) -> None:
    in_dir = tmp_path / "casts"
    in_dir.mkdir()
    (in_dir / "001_Cast_CTD-101.unb").write_text(SAMPLE_UNB, encoding="utf-8")
    (in_dir / "002_Cast.asvp").write_text(SAMPLE_ASVP, encoding="utf-8")
    (in_dir / "003_Cast.s01").write_text(SAMPLE_S01, encoding="utf-8")
    (in_dir / "004_Cast.m1").write_text(SAMPLE_M1, encoding="utf-8")

    assert len(discover_svp_files(in_dir)) == 4
    assert len(discover_svp_files(in_dir / "001_Cast_CTD-101.unb")) == 1

    out_dir = tmp_path / "out_combined"
    logs: list[tuple[str, str]] = []
    config = SvpReportConfig(
        input_path=in_dir,
        output_folder=out_dir,
        vessel="Arctic",
        project_name="TestProj",
        client_name="TestClient",
        company_logo=REAL_LOGO_PATH if REAL_LOGO_PATH.exists() else None,
        individual_pdfs=False,
        save_png=True,
        save_csv=True,
        save_html=True,
        offline_html=False,
    )
    result = run_svp_report(config, log=lambda lvl, msg: logs.append((lvl, msg)))

    assert result.processed_count == 4
    assert len(result.pdf_files) == 1
    assert result.pdf_files[0].exists() and result.pdf_files[0].stat().st_size > 1000
    assert len(result.png_files) == 4
    assert result.csv_file is not None and result.csv_file.exists()
    assert len(result.html_files) == 1

    # When individual_pdfs=True, combined PDF and combined HTML MUST still be
    # created and placed first (index 0) so GUI "Open PDF" / "Open HTML" opens them.
    out_ind = tmp_path / "out_individual"
    cfg_ind = SvpReportConfig(
        input_path=in_dir,
        output_folder=out_ind,
        vessel="Arctic",
        project_name="TestProj",
        client_name="TestClient",
        company_logo=REAL_LOGO_PATH if REAL_LOGO_PATH.exists() else None,
        individual_pdfs=True,
        save_png=False,
        save_csv=False,
        save_html=True,
        offline_html=False,
    )
    res_ind = run_svp_report(cfg_ind)
    assert res_ind.processed_count == 4
    assert len(res_ind.pdf_files) == 5  # 1 combined + 4 individual
    assert res_ind.pdf_files[0].name.endswith("_SVP_Report.pdf")
    assert len(res_ind.html_files) == 5  # 1 combined + 4 individual
    assert res_ind.html_files[0].name.endswith("_SVP_Report.html")

    # Verify exact A4 MediaBox (595.28 x 841.89 pt) and 300 DPI embedded logo resolution
    import re

    pdf_bytes = res_ind.pdf_files[0].read_bytes()
    mb_match = re.search(
        rb"/MediaBox \[\s*0\s+0\s+([0-9.]+)\s+([0-9.]+)\s*\]", pdf_bytes
    )
    assert mb_match is not None
    assert abs(float(mb_match.group(1)) - 595.28) < 0.2
    assert abs(float(mb_match.group(2)) - 841.89) < 0.2
    if REAL_LOGO_PATH.exists():
        img_dims = re.findall(
            rb"/Subtype /Image.*?/Width (\d+).*?/Height (\d+)", pdf_bytes, re.S
        )
        assert img_dims
        assert max(int(w) for w, _ in img_dims) >= 300

    # Verify cooperative cancellation cleans up partial PDF
    cancel_dir = tmp_path / "out_cancel"
    cancel_evt = threading.Event()
    cancel_evt.set()
    cancel_cfg = SvpReportConfig(input_path=in_dir, output_folder=cancel_dir)
    with pytest.raises(OperationCancelledError):
        run_svp_report(cancel_cfg, cancel_event=cancel_evt)
    assert not list(cancel_dir.glob("*.pdf"))


def test_cli_svp_report_with_project_file_and_preset(tmp_path: Path) -> None:
    svp_file = tmp_path / "005_Cast_CTD-99.unb"
    svp_file.write_text(SAMPLE_UNB, encoding="utf-8")

    proj_file = tmp_path / "campaign.toml"
    proj_cfg = ProjectConfig(
        name="TOML Campaign",
        client="ISPRA",
        vessel="Arctic",
        default_output_folder="cli_proj_out",
    )
    proj_cfg.update_tool_settings("svp_report", {"offline_html": False})
    proj_cfg.save(proj_file)

    runner = CliRunner()
    res = runner.invoke(
        cli_app,
        ["svp-report", str(svp_file), "--project-file", str(proj_file), "--no-png"],
    )
    assert res.exit_code == 0, res.output
    out_dir = tmp_path / "cli_proj_out"
    assert list(out_dir.glob("*_SVP_Report.pdf"))
    assert list(out_dir.glob("*_SVP_Report.html"))
    csv_files = list(out_dir.glob("*_SVP_Statistics.csv"))
    assert len(csv_files) == 1
    csv_content = csv_files[0].read_text(encoding="utf-8")
    assert "TOML Campaign" in csv_content
    assert "ISPRA" in csv_content

    # Legacy JSON preset compatibility
    preset_file = tmp_path / "preset.json"
    preset_file.write_text(
        json.dumps({"vessel": "Fugro Gauss", "offline_html": False}),
        encoding="utf-8",
    )
    out_dir2 = tmp_path / "cli_preset_out"
    res2 = runner.invoke(
        cli_app,
        [
            "svp-report",
            str(svp_file),
            "--out",
            str(out_dir2),
            "--preset",
            str(preset_file),
        ],
    )
    assert res2.exit_code == 0, res2.output


@pytest.mark.skipif(
    not REAL_UNB_DIR.is_dir(), reason="Real test-data folder not present"
)
def test_real_unb_folder_batch(tmp_path: Path) -> None:
    out_dir = tmp_path / "real_out"
    config = SvpReportConfig(
        input_path=REAL_UNB_DIR,
        output_folder=out_dir,
        vessel="Arctic",
        project_name="Real Data Smoke",
        client_name="Fugro",
        company_logo=REAL_LOGO_PATH if REAL_LOGO_PATH.exists() else None,
        save_html=True,
        offline_html=False,
        save_csv=True,
    )
    result = run_svp_report(config)
    assert result.processed_count == 6
    assert not result.skipped_files
    assert len(result.pdf_files) == 1
    assert len(result.html_files) == 1
    assert result.csv_file is not None and result.csv_file.exists()


def test_pyside6_mainwindow_headless(qapp: QApplication, tmp_path: Path) -> None:
    settings = QSettings(str(tmp_path / "settings.ini"), QSettings.Format.IniFormat)
    window = MainWindow(settings=settings)
    assert window.current_form.tool.tool_id == "svp_report"

    values = window.current_form.get_values()
    assert values["vessel"] == "Arctic"
    assert values["save_html"] is True

    window.current_form.set_values(
        {
            "vessel": "Polaris",
            "project_name": "GUI Test",
            "save_png": True,
        }
    )
    window.current_form.save_settings()
    updated = window.current_form.get_values()
    assert updated["vessel"] == "Polaris"
    assert updated["project_name"] == "GUI Test"
    assert updated["save_png"] is True

    window.close()
