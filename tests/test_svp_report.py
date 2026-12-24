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
from fgmg_survey_toolkit.core.mapping import (
    EMODNET_WMS_URL,
    ESRI_OCEAN_TILE_URL,
    ESRI_STREET_TILE_URL,
    GEBCO_WMS_URL,
    LEAFLET_CSS_INTEGRITY,
    LEAFLET_JS_INTEGRITY,
    OPENSEAMAP_TILE_URL,
    build_svp_marker_popup_html,
    make_svp_map_html,
    validate_map_coordinate,
)
from fgmg_survey_toolkit.core.models import (
    OperationCancelledError,
    SvpProfile,
    SvpReportConfig,
    SvpStats,
)
from fgmg_survey_toolkit.core.project import ProjectConfig
from fgmg_survey_toolkit.core.readers import (
    SUPPORTED_SVP_EXTENSIONS,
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
from fgmg_survey_toolkit.gui.tool_specs import ToolRunOutput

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
    assert result.map_html_file is not None and result.map_html_file.exists()
    assert result.map_html_file.name.endswith("_SVP_Map.html")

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
    assert list(out_dir.glob("*_SVP_Map.html"))
    assert "Map HTML:" in res.output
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
            "--no-map",
        ],
    )
    assert res2.exit_code == 0, res2.output
    assert not list(out_dir2.glob("*_SVP_Map.html"))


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
    assert values["save_map"] is True
    assert window._btn_open_map.isEnabled() is False

    dummy_map = tmp_path / "demo_SVP_Map.html"
    dummy_map.write_text("<html></html>", encoding="utf-8")
    window._on_run_succeeded(
        ToolRunOutput(
            output_folder=tmp_path,
            summary="Done",
            primary_map=dummy_map,
        )
    )
    assert window._btn_open_map.isEnabled() is True

    window.current_form.set_values(
        {
            "vessel": "Polaris",
            "project_name": "GUI Test",
            "save_png": True,
            "save_map": False,
        }
    )
    window.current_form.save_settings()
    updated = window.current_form.get_values()
    assert updated["vessel"] == "Polaris"
    assert updated["project_name"] == "GUI Test"
    assert updated["save_png"] is True
    assert updated["save_map"] is False

    window.close()


def test_svp_map_html_layers_popups_sparklines_and_links(tmp_path: Path) -> None:
    in_dir = tmp_path / "casts"
    in_dir.mkdir()
    (in_dir / "001_Cast_CTD-101.unb").write_text(SAMPLE_UNB, encoding="utf-8")
    (in_dir / "002_Cast.asvp").write_text(SAMPLE_ASVP, encoding="utf-8")

    out_dir = tmp_path / "out_map"
    config = SvpReportConfig(
        input_path=in_dir,
        output_folder=out_dir,
        vessel="Arctic",
        project_name="North Sea Survey",
        client_name="Fugro",
        individual_pdfs=True,
        save_png=True,
        save_csv=False,
        save_html=True,
        save_map=True,
        offline_html=False,
    )
    result = run_svp_report(config)
    assert result.map_html_file is not None and result.map_html_file.exists()

    html_text = result.map_html_file.read_text(encoding="utf-8")
    assert ESRI_OCEAN_TILE_URL in html_text
    assert ESRI_STREET_TILE_URL in html_text
    assert EMODNET_WMS_URL in html_text
    assert GEBCO_WMS_URL in html_text
    assert OPENSEAMAP_TILE_URL in html_text
    assert LEAFLET_CSS_INTEGRITY in html_text
    assert LEAFLET_JS_INTEGRITY in html_text
    assert "layers: [esriImageryLayer, openseamapLayer]" in html_text
    assert "tile.openstreetmap.org" not in html_text
    assert "basemaps.cartocdn.com" not in html_text
    assert "leaflet.js" in html_text
    assert "OpenSeaMap Seamarks" in html_text
    assert "Cast Sequence Track" in html_text
    assert "North Sea Survey" in html_text

    # Decode embedded JSON payload and verify popup annotations, sparklines, and links
    import re

    casts_match = re.search(r"const CASTS = (\[.*?\]);", html_text)
    assert casts_match is not None
    casts_data = json.loads(casts_match.group(1))
    assert len(casts_data) == 2
    cast1 = next(c for c in casts_data if c["filename"] == "001_Cast_CTD-101.unb")
    popup1 = cast1["popup_html"]
    assert "svp-sparkline" in popup1
    assert "<polyline" in popup1
    assert "54° 30.000&#x27; N" in popup1
    assert "001_Cast_CTD-101.html" in popup1
    assert "001_Cast_CTD-101.pdf" in popup1
    assert "001_Cast_CTD-101.png" in popup1


def test_svp_map_skips_null_and_invalid_positions_with_warnings(
    tmp_path: Path,
) -> None:
    assert validate_map_coordinate(54.5, 8.25)[0] is True
    assert validate_map_coordinate(0.0, 0.0)[0] is False
    assert validate_map_coordinate(None, 8.25)[0] is False
    assert validate_map_coordinate(float("nan"), 8.25)[0] is False
    assert validate_map_coordinate(95.0, 8.25)[0] is False

    valid_file = tmp_path / "001_Valid.asvp"
    valid_file.write_text(SAMPLE_ASVP, encoding="utf-8")
    null_file = tmp_path / "002_NullIsland.asvp"
    null_file.write_text(
        "( SoundVelocity 1.0 0 20250721120000 0.0 0.0 100 0 0 )\n"
        "2.0 1500.0\n"
        "10.0 1501.0\n",
        encoding="utf-8",
    )

    valid_prof = read_svp_file(valid_file)
    null_prof = read_svp_file(null_file)
    missing_prof = SvpProfile(
        source_path=tmp_path / "003_Missing.unb",
        data=valid_prof.data.copy(),
        stats=SvpStats(
            filename="003_Missing.unb",
            svp_number=3,
            probe_type=None,
            date="21/07/2025",
            time="12:00",
            lat=None,
            lon=None,
            count_samples=3,
            min_depth=5.0,
            max_depth=30.0,
            min_sv=1500.0,
            max_sv=1503.0,
            mean_sv=1501.5,
            surface_sv=1500.2,
            bottom_sv=1503.1,
        ),
    )

    logs: list[tuple[str, str]] = []
    html_doc, plotted, skipped = make_svp_map_html(
        [valid_prof, null_prof, missing_prof],
        log=lambda lvl, msg: logs.append((lvl, msg)),
    )
    assert html_doc is not None
    assert plotted == 1
    assert skipped == 2
    assert "002_NullIsland.asvp" not in html_doc
    assert "003_Missing.unb" not in html_doc
    warn_msgs = [msg for lvl, msg in logs if lvl == "warning"]
    assert any("002_NullIsland.asvp" in m and "0.0, 0.0" in m for m in warn_msgs)
    assert any("003_Missing.unb" in m and "missing" in m for m in warn_msgs)

    # All-null batch: report succeeds, map HTML is skipped cleanly with warning
    null_dir = tmp_path / "all_null"
    null_dir.mkdir()
    (null_dir / "002_NullIsland.asvp").write_text(
        null_file.read_text(encoding="utf-8"), encoding="utf-8"
    )
    out_null = tmp_path / "out_null"
    null_logs: list[tuple[str, str]] = []
    res_null = run_svp_report(
        SvpReportConfig(
            input_path=null_dir,
            output_folder=out_null,
            save_html=False,
            save_csv=False,
            save_map=True,
        ),
        log=lambda lvl, msg: null_logs.append((lvl, msg)),
    )
    assert res_null.processed_count == 1
    assert res_null.map_html_file is None
    assert not list(out_null.glob("*_SVP_Map.html"))
    assert any(
        lvl == "warning" and "skipping map" in msg.lower() for lvl, msg in null_logs
    )


def test_svp_map_escapes_xss_in_popups_and_json(tmp_path: Path) -> None:
    svp_file = tmp_path / "001_Safe.unb"
    svp_file.write_text(SAMPLE_UNB, encoding="utf-8")
    prof = read_svp_file(
        svp_file,
        vessel_name='Arctic"><script>alert(1)</script>',
        project_name="</script><img src=x onerror=alert(2)>",
        client_name="Client & Co",
    )
    prof.stats.filename = '001_"<img src=x onerror=alert(3)>.unb'

    popup = build_svp_marker_popup_html(prof)
    assert "<script>" not in popup
    assert "<img " not in popup
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in popup
    assert "Client &amp; Co" in popup

    html_doc, plotted, _ = make_svp_map_html(
        [prof],
        title='SVP </script><script>alert("x")</script>',
    )
    assert html_doc is not None
    assert plotted == 1
    assert "<script>alert(" not in html_doc
    assert "<img src=x" not in html_doc


def test_read_s01_preserves_blank_temp_column_and_whitespace_inline_header(
    tmp_path: Path,
) -> None:
    """Blank Temp fields in .s01 must not shift Salinity into Temp or drop line-0."""
    s01_text = (
        "$MVS01,00103,0180,150111,01,11,2024,0.50,1529.97,  ,38.2886,\n"
        "10.50,1528.40,,38.2000,\n"
        "25.00,1525.10,16.200,38.1500,\n"
        "4046.12,N,00945.49,E,0.0,AML_CTD_SV*7A\\\n"
    )
    s01_file = tmp_path / "blank_temp.s01"
    s01_file.write_text(s01_text, encoding="utf-8")

    prof = read_svp_file(s01_file, remove_zero_depth=True)
    df = prof.data.reset_index(drop=True)
    assert len(df) == 3
    assert df.loc[0, "Depth"] == pytest.approx(0.50)
    assert df["Temp"].isna().iloc[0]
    assert df.loc[0, "Salinity"] == pytest.approx(38.2886)
    assert df.loc[1, "Depth"] == pytest.approx(10.50)
    assert df["Temp"].isna().iloc[1]
    assert df.loc[1, "Salinity"] == pytest.approx(38.2000)
    assert df.loc[2, "Temp"] == pytest.approx(16.200)
    assert df.loc[2, "Salinity"] == pytest.approx(38.1500)


def test_run_svp_report_progress_caps_skipped_files_at_90_percent(
    tmp_path: Path,
) -> None:
    """Skipped empty/unreadable SVP files must scale to 90% like valid casts, hitting 100% only at completion."""
    in_dir = tmp_path / "batch_skip"
    in_dir.mkdir()
    (in_dir / "01_valid.unb").write_text(SAMPLE_UNB, encoding="utf-8")
    (in_dir / "02_corrupt.unb").write_text("not a valid svp file\n", encoding="utf-8")
    (in_dir / "03_empty.unb").write_text("", encoding="utf-8")

    ticks: list[int] = []
    res = run_svp_report(
        SvpReportConfig(
            input_path=in_dir,
            output_folder=tmp_path / "out_skip",
            save_html=False,
            save_map=False,
        ),
        progress=ticks.append,
    )
    assert res.processed_count == 1
    assert ticks == [30, 60, 90, 100]


def test_run_svp_report_progress_monotonic_when_failed_precedes_valid(
    tmp_path: Path,
) -> None:
    """Progress must remain monotonically non-decreasing when a failed file precedes a valid one."""
    in_dir = tmp_path / "batch_monotonic"
    in_dir.mkdir()
    for i in range(1, 20):
        (in_dir / f"{i:02d}_empty.unb").write_text("", encoding="utf-8")
    (in_dir / "20_valid.unb").write_text(SAMPLE_UNB, encoding="utf-8")

    ticks: list[int] = []
    res = run_svp_report(
        SvpReportConfig(
            input_path=in_dir,
            output_folder=tmp_path / "out_monotonic",
            save_html=False,
            save_map=False,
        ),
        progress=ticks.append,
    )
    assert res.processed_count == 1
    assert ticks == sorted(ticks)
    assert ticks[-3:] == [85, 90, 100]


def test_run_svp_report_disambiguates_same_stem_different_extensions(
    tmp_path: Path,
) -> None:
    """Colliding stems across different extensions get _<ext> suffixes; unique stems stay unchanged."""
    import re

    in_dir = tmp_path / "colliding_ext"
    in_dir.mkdir()
    (in_dir / "119_MVP.s01").write_text(SAMPLE_S01, encoding="utf-8")
    (in_dir / "119_MVP.m1").write_text(SAMPLE_M1, encoding="utf-8")
    (in_dir / "001_Unique.unb").write_text(SAMPLE_UNB, encoding="utf-8")

    res = run_svp_report(
        SvpReportConfig(
            input_path=in_dir,
            output_folder=tmp_path / "out_colliding_ext",
            individual_pdfs=True,
            save_png=True,
            save_csv=False,
            save_html=True,
            save_map=True,
            offline_html=False,
        )
    )
    assert res.processed_count == 3
    assert len(res.png_files) == 3
    assert {p.name for p in res.png_files} == {
        "001_Unique.png",
        "119_MVP_m1.png",
        "119_MVP_s01.png",
    }
    assert len(res.pdf_files) == 4
    assert {
        p.name for p in res.pdf_files if not p.name.endswith("_SVP_Report.pdf")
    } == {
        "001_Unique.pdf",
        "119_MVP_m1.pdf",
        "119_MVP_s01.pdf",
    }
    assert len(res.html_files) == 4
    assert {
        p.name for p in res.html_files if not p.name.endswith("_SVP_Report.html")
    } == {
        "001_Unique.html",
        "119_MVP_m1.html",
        "119_MVP_s01.html",
    }
    assert all(p.exists() for p in (*res.png_files, *res.pdf_files, *res.html_files))

    assert res.map_html_file is not None and res.map_html_file.exists()
    html_text = res.map_html_file.read_text(encoding="utf-8")
    casts_match = re.search(r"const CASTS = (\[.*?\]);", html_text)
    assert casts_match is not None
    casts_by_name = {
        c["filename"]: c["popup_html"] for c in json.loads(casts_match.group(1))
    }

    for ext in ("html", "pdf", "png"):
        assert f"119_MVP_s01.{ext}" in casts_by_name["119_MVP.s01"]
        assert f"119_MVP_m1.{ext}" not in casts_by_name["119_MVP.s01"]
        assert f"119_MVP_m1.{ext}" in casts_by_name["119_MVP.m1"]
        assert f"119_MVP_s01.{ext}" not in casts_by_name["119_MVP.m1"]
        assert f"001_Unique.{ext}" in casts_by_name["001_Unique.unb"]


def test_run_svp_report_disambiguates_same_filename_across_subdirectories(
    tmp_path: Path,
) -> None:
    """Identical filenames discovered in different subdirectories get numeric fallback suffixes and distinct map links."""
    import re

    in_dir = tmp_path / "colliding_subdirs"
    sub_a = in_dir / "sub_a"
    sub_b = in_dir / "sub_b"
    sub_a.mkdir(parents=True)
    sub_b.mkdir(parents=True)
    (sub_a / "001_Cast.unb").write_text(SAMPLE_UNB, encoding="utf-8")
    (sub_b / "001_Cast.unb").write_text(
        SAMPLE_UNB.replace("54.500000 8.250000", "55.500000 9.250000"),
        encoding="utf-8",
    )

    res = run_svp_report(
        SvpReportConfig(
            input_path=in_dir,
            output_folder=tmp_path / "out_colliding_subdirs",
            individual_pdfs=True,
            save_png=True,
            save_csv=False,
            save_html=True,
            save_map=True,
            offline_html=False,
        )
    )
    assert res.processed_count == 2
    assert len(res.png_files) == 2
    assert {p.name for p in res.png_files} == {
        "001_Cast_unb.png",
        "001_Cast_unb_2.png",
    }
    assert len(res.pdf_files) == 3
    assert {
        p.name for p in res.pdf_files if not p.name.endswith("_SVP_Report.pdf")
    } == {
        "001_Cast_unb.pdf",
        "001_Cast_unb_2.pdf",
    }
    assert len(res.html_files) == 3
    assert {
        p.name for p in res.html_files if not p.name.endswith("_SVP_Report.html")
    } == {
        "001_Cast_unb.html",
        "001_Cast_unb_2.html",
    }
    assert all(p.exists() for p in (*res.png_files, *res.pdf_files, *res.html_files))

    assert res.map_html_file is not None and res.map_html_file.exists()
    html_text = res.map_html_file.read_text(encoding="utf-8")
    casts_match = re.search(r"const CASTS = (\[.*?\]);", html_text)
    assert casts_match is not None
    casts_by_lat = {
        round(c["lat"], 1): c["popup_html"] for c in json.loads(casts_match.group(1))
    }

    for ext in ("html", "pdf", "png"):
        assert f"001_Cast_unb.{ext}" in casts_by_lat[54.5]
        assert f"001_Cast_unb_2.{ext}" not in casts_by_lat[54.5]
        assert f"001_Cast_unb_2.{ext}" in casts_by_lat[55.5]
        assert f"001_Cast_unb.{ext}" not in casts_by_lat[55.5]


def test_plotly_subtitle_omits_blank_time_and_utc(tmp_path: Path) -> None:
    """Plotly subtitle omits blank time and 'UTC' when stats.time is absent."""
    unb_file = tmp_path / "001_Cast.unb"
    unb_file.write_text(SAMPLE_UNB, encoding="utf-8")

    prof_with_time = read_svp_file(unb_file)
    assert prof_with_time.stats.date == "29/06/2025"
    assert prof_with_time.stats.time == "14:30"
    fig_with_time = make_svp_plotly_figure([prof_with_time], title="Test SVP")
    title_with_time = fig_with_time.layout.title.text
    assert " | 29/06/2025 14:30 UTC | " in title_with_time

    for missing_time in (None, ""):
        prof_no_time = read_svp_file(unb_file)
        prof_no_time.stats.time = missing_time
        fig_no_time = make_svp_plotly_figure([prof_no_time], title="Test SVP")
        title_no_time = fig_no_time.layout.title.text
        assert " | 29/06/2025 | " in title_no_time
        assert "UTC" not in title_no_time
        assert "  " not in title_no_time


def test_run_svp_report_empty_dir_error_lists_all_supported_extensions(
    tmp_path: Path,
) -> None:
    """Empty-folder FileNotFoundError lists every extension in SUPPORTED_SVP_EXTENSIONS."""
    empty_dir = tmp_path / "empty_casts"
    empty_dir.mkdir()
    out_dir = tmp_path / "out_empty"

    with pytest.raises(FileNotFoundError) as exc_info:
        run_svp_report(SvpReportConfig(input_path=empty_dir, output_folder=out_dir))

    message = str(exc_info.value)
    assert ".all" in SUPPORTED_SVP_EXTENSIONS
    assert ".kmall" in SUPPORTED_SVP_EXTENSIONS
    for ext in SUPPORTED_SVP_EXTENSIONS:
        assert ext in message
    assert ", ".join(sorted(SUPPORTED_SVP_EXTENSIONS)) in message
