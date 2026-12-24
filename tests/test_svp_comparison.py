"""Tests for SVP Comparison core engine, CLI command, real data, and PySide6 GUI switching."""

from __future__ import annotations

from pathlib import Path

import pandas as pd
import pytest
from PySide6.QtCore import QSettings
from PySide6.QtWidgets import QApplication
from typer.testing import CliRunner

from fgmg_survey_toolkit.cli import app as cli_app
from fgmg_survey_toolkit.core.project import ProjectConfig
from fgmg_survey_toolkit.core.tools.svp_comparison import (
    SvpComparisonConfig,
    compare_sv_profiles,
    run_svp_comparison,
)
from fgmg_survey_toolkit.gui.app import MainWindow

REAL_UNB_DIR = Path("/home/paul/Developer/QGIS-Processing-Scripts/test-data/svp/unb")
REAL_MVP_DIR = Path("/home/paul/Developer/Dataplotter/test-data/input/comparison")
REAL_LOGO_PATH = Path("/home/paul/Developer/Dataplotter/resources/fugro_logo.png")


@pytest.fixture(scope="session")
def qapp() -> QApplication:
    existing = QApplication.instance()
    if isinstance(existing, QApplication):
        return existing
    return QApplication([])


def test_compare_sv_profiles_depth_interpolation_and_guards() -> None:
    # Linear SV(d) = 1500 + 0.5 * d for primary; SV(d) = 1499.5 + 0.5 * d for secondary
    # Exact constant residual should be +0.5 m/s even with different depth grids & unsorted rows
    df_prim = pd.DataFrame({"Depth": [20.0, 2.0, 10.0], "SV": [1510.0, 1501.0, 1505.0]})
    df_sec = pd.DataFrame({"Depth": [5.0, 15.0, 30.0], "SV": [1502.0, 1507.0, 1514.5]})

    comp_df, stats = compare_sv_profiles(df_prim, df_sec, depth_step=0.1)
    assert stats.overlap_min_depth == pytest.approx(5.0)
    assert stats.overlap_max_depth == pytest.approx(20.0)
    assert stats.mean_diff == pytest.approx(0.5, abs=1e-6)
    assert stats.std_diff == pytest.approx(0.0, abs=1e-6)
    assert stats.rms_diff == pytest.approx(0.5, abs=1e-6)
    assert comp_df["Depth"].iloc[-1] == pytest.approx(20.0)

    # Non-overlapping casts must raise a clear ValueError
    df_shallow = pd.DataFrame({"Depth": [1.0, 5.0], "SV": [1500.0, 1501.0]})
    df_deep = pd.DataFrame({"Depth": [10.0, 20.0], "SV": [1502.0, 1503.0]})
    with pytest.raises(ValueError, match="No overlapping depth range"):
        compare_sv_profiles(df_shallow, df_deep)


@pytest.mark.parametrize(
    "invalid_step",
    [float("nan"), float("inf"), float("-inf"), 0.0, -0.1],
)
def test_compare_sv_profiles_rejects_non_finite_or_non_positive_depth_step(
    invalid_step: float,
) -> None:
    df_prim = pd.DataFrame({"Depth": [0.0, 10.0], "SV": [1500.0, 1505.0]})
    df_sec = pd.DataFrame({"Depth": [0.0, 10.0], "SV": [1499.5, 1504.5]})

    with pytest.raises(ValueError, match="depth_step must be a finite positive number"):
        compare_sv_profiles(df_prim, df_sec, depth_step=invalid_step)


@pytest.mark.skipif(not REAL_UNB_DIR.is_dir(), reason="Real UNB test data not present")
def test_real_unb_pair_comparison_and_cli(tmp_path: Path) -> None:
    prim = REAL_UNB_DIR / "001_Aramis_12112022_0750_CTD-45051.unb"
    sec = REAL_UNB_DIR / "002_Aramis_12112022_0750_CTD-73132.unb"

    out_dir = tmp_path / "comp_out"
    config = SvpComparisonConfig(
        primary_path=prim,
        secondary_path=sec,
        output_folder=out_dir,
        vessel="Arctic",
        project_name="Aramis Cal",
        client_name="Fugro",
        company_logo=REAL_LOGO_PATH if REAL_LOGO_PATH.exists() else None,
        plot_residuals=True,
        save_png=True,
        save_csv=True,
        save_html=True,
        offline_html=False,
    )
    result = run_svp_comparison(config)
    assert result.pdf_file.is_file() and result.pdf_file.stat().st_size > 1000
    assert result.png_file is not None and result.png_file.is_file()
    assert result.csv_file is not None and result.csv_file.is_file()
    assert result.html_file is not None and result.html_file.is_file()
    assert result.stats.count_points > 100
    assert abs(result.stats.mean_diff) < 5.0

    # CLI test with TOML project file
    proj_file = tmp_path / "proj.toml"
    ProjectConfig(
        name="CLI Comp Proj",
        client="ISPRA",
        vessel="Arctic",
        default_output_folder="cli_comp_out",
    ).save(proj_file)

    runner = CliRunner()
    res = runner.invoke(
        cli_app,
        [
            "svp-compare",
            str(prim),
            str(sec),
            "--project-file",
            str(proj_file),
            "--cdn-html",
        ],
    )
    assert res.exit_code == 0, res.output
    cli_out = tmp_path / "cli_comp_out"
    assert list(cli_out.glob("*_SVP_Comparison_Report.pdf"))
    assert list(cli_out.glob("*_SVP_Comparison_Report.html"))
    assert list(cli_out.glob("*_SVP_Comparison.csv"))


@pytest.mark.skipif(not REAL_MVP_DIR.is_dir(), reason="Real MVP test data not present")
def test_cross_format_asvp_vs_m1_comparison(tmp_path: Path) -> None:
    asvp = REAL_MVP_DIR / "119_20241107_0118_AML-CTD.asvp"
    m1 = REAL_MVP_DIR / "119_20241107_0118_AML-CTD.m1"
    if not (asvp.is_file() and m1.is_file()):
        pytest.skip("Cross-format sample pair not found")

    result = run_svp_comparison(
        SvpComparisonConfig(
            primary_path=asvp,
            secondary_path=m1,
            output_folder=tmp_path / "xformat",
            max_depth=50.0,
            offline_html=False,
        )
    )
    assert result.pdf_file.is_file()
    assert result.stats.overlap_max_depth <= 50.0
    # Same cast in two formats should agree very closely
    assert abs(result.stats.mean_diff) < 1.0


def test_gui_sidebar_switches_to_svp_comparison_with_project(
    qapp: QApplication, tmp_path: Path
) -> None:
    proj_file = tmp_path / "vessel.toml"
    ProjectConfig(
        name="Shared Campaign",
        client="ASN",
        vessel="Fugro Discovery",
    ).save(proj_file)

    settings = QSettings(str(tmp_path / "settings.ini"), QSettings.Format.IniFormat)
    window = MainWindow(settings=settings)
    window.set_active_project(ProjectConfig.load(proj_file))

    # Switch sidebar to second tool (SVP Comparison)
    window._tool_list.setCurrentRow(1)
    assert window.current_form.tool.tool_id == "svp_comparison"
    vals = window.current_form.get_values()
    assert vals["vessel"] == "Fugro Discovery"
    assert vals["project_name"] == "Shared Campaign"
    assert vals["client_name"] == "ASN"
    assert vals["plot_residuals"] is True
    window.close()
