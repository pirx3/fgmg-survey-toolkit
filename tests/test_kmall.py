"""Tests for Kongsberg KMALL reader, KMALL Extractor tool/CLI/GUI, and direct tool integration."""

from __future__ import annotations

import struct
from datetime import UTC, datetime
from pathlib import Path

import numpy as np
import pytest
from PySide6.QtCore import QSettings
from PySide6.QtWidgets import QApplication
from typer.testing import CliRunner

from fgmg_survey_toolkit.cli import app as cli_app
from fgmg_survey_toolkit.core.models import SvpReportConfig
from fgmg_survey_toolkit.core.readers.gnss import (
    read_gnss_position_file,
    read_heading_file,
)
from fgmg_survey_toolkit.core.readers.kmall import (
    read_kmall_bundle,
    select_kmall_sensor,
)
from fgmg_survey_toolkit.core.readers.svp import read_svp_file
from fgmg_survey_toolkit.core.tools.dgnss_verification import (
    DgnssVerificationConfig,
    run_dgnss_verification,
)
from fgmg_survey_toolkit.core.tools.heading_verification import (
    HeadingVerificationConfig,
    run_heading_verification,
)
from fgmg_survey_toolkit.core.tools.kmall_extractor import (
    KmallExtractorConfig,
    run_kmall_extractor,
)
from fgmg_survey_toolkit.core.tools.svp_comparison import (
    SvpComparisonConfig,
    run_svp_comparison,
)
from fgmg_survey_toolkit.core.tools.svp_report import run_svp_report
from fgmg_survey_toolkit.gui.app import MainWindow
from fgmg_survey_toolkit.gui.cli_builder import build_cli_command

REAL_KMALL_PATH = Path(
    "/home/paul/Developer/mbsystem/deleted_files/0189_20260905_005941.kmall"
)


def _qapp() -> QApplication:
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    assert isinstance(app, QApplication)
    return app


def _pack_dgm(dgm_type: bytes, body: bytes, sec: int, nsec: int = 0) -> bytes:
    """Wrap payload in valid KMALL EMdgmHeader (20B) + trailing uint32 size (4B)."""
    total = 20 + len(body) + 4
    hdr = struct.pack("<I4sBBHII", total, dgm_type, 1, 1, 2040, sec, nsec)
    return hdr + body + struct.pack("<I", total)


def _write_synthetic_kmall(path: Path) -> Path:
    """Create a realistic binary KMALL file containing #IIP, #MRZ, #SVP, #SPO, and #SKM."""
    t0 = int(datetime(2026, 9, 5, 1, 0, 0, tzinfo=UTC).timestamp())
    chunks: list[bytes] = []

    # 1. #IIP installation parameters (POSI_2 & ATTI_2 are ACTIVE/Primary)
    iip_text = (
        "SYSTEM:EM 2040 - Single Tx dual Rx,"
        "POSI_1:F=GGA;U=PASSIVE,"
        "POSI_2:F=GGK;U=ACTIVE,"
        "POSI_3:U=NOT_SET,"
        "ATTI_1:F=Seapath Binary 26;U=PASSIVE,"
        "ATTI_2:F=KM Binary;U=ACTIVE\x00"
    ).encode("latin1")
    iip_body = struct.pack("<HHHHHH", 12, 0, 0, 0, 0, 0) + iip_text
    chunks.append(_pack_dgm(b"#IIP", iip_body, t0))

    # 2. Dummy #MRZ bathymetry packet (should be skipped cleanly)
    chunks.append(_pack_dgm(b"#MRZ", b"\x00" * 4096, t0))

    # 3. #SVP (S01 format: Depth, SV, Temp, Salinity)
    svp_pts = [
        (0.0, 1526.4, 22.0, 34.7),
        (2.0, 1526.0, 21.8, 34.8),
        (5.0, 1525.2, 21.4, 34.9),
        (10.0, 1523.8, 20.5, 35.1),
    ]
    svp_hdr = struct.pack(
        "<HH4sIdd", 28, len(svp_pts), b"S01\x00", t0 - 300, 45.20, -3.10
    )
    svp_body = svp_hdr + b"".join(
        struct.pack("<ffIff", d, sv, 0, tmp, sal) for d, sv, tmp, sal in svp_pts
    )
    chunks.append(_pack_dgm(b"#SVP", svp_body, t0))
    # Duplicate #SVP packet (tests deduplication)
    chunks.append(_pack_dgm(b"#SVP", svp_body, t0 + 10))

    # 4. #SPO Position packets (5 Hz for 12 seconds)
    # Sensor 0 = Passive/Secondary (.100s offset), Sensor 1 = Active/Primary (.044s offset)
    for k in range(60):
        # Secondary (ID 0, status bit0=0)
        t_sec0 = t0 + (k // 5)
        t_ns0 = ((k % 5) * 200 + 100) * 1_000_000
        if t_ns0 >= 1_000_000_000:
            t_sec0 += 1
            t_ns0 -= 1_000_000_000
        lat0 = 45.23210 + 1e-6 * (k / 5.0)
        lon0 = -3.11200 + 2e-6 * (k / 5.0)
        spo0 = struct.pack("<HHHH", 8, 0, 0x0640, 0) + struct.pack(
            "<IIfddfff", t_sec0, t_ns0, 0.5, lat0, lon0, 2.5, 90.0, 47.0
        )
        chunks.append(_pack_dgm(b"#SPO", spo0, t_sec0, t_ns0))

        # Primary (ID 1, status bit0=1) slightly offset ~0.10 m
        t_sec1 = t0 + (k // 5)
        t_ns1 = ((k % 5) * 200 + 44) * 1_000_000
        lat1 = 45.232101 + 1e-6 * (k / 5.0)
        lon1 = -3.112001 + 2e-6 * (k / 5.0)
        spo1 = struct.pack("<HHHH", 8, 1, 0x0641, 0) + struct.pack(
            "<IIfddfff", t_sec1, t_ns1, 0.3, lat1, lon1, 2.5, 90.0, 47.1
        )
        chunks.append(_pack_dgm(b"#SPO", spo1, t_sec1, t_ns1))

    # Add one unavailable coordinate sentinel (200.0 deg) that must be filtered out
    spo_bad = struct.pack("<HHHH", 8, 1, 0x0641, 0) + struct.pack(
        "<IIfddfff", t0 + 15, 0, 99.0, 200.0, 200.0, 0.0, 0.0, 0.0
    )
    chunks.append(_pack_dgm(b"#SPO", spo_bad, t0 + 15))

    # 5. #SKM Attitude / Heading packets (10 Hz, crossing 359° -> 1° wrap!)
    stride = 68  # 60B KMbinary + 8B padding
    for s_sys, s_stat, base_hdg in ((0, 0x0, 359.0), (1, 0x1, 359.5)):
        n_samp = 120
        info = struct.pack("<HBBHHHBB", 12, s_sys, s_stat, 1, n_samp, stride, 0x7F, 0)
        recs = bytearray()
        for i in range(n_samp):
            ts_f = t0 + i * 0.1 + 0.025
            ts_s = int(ts_f)
            ts_ns = int(round((ts_f - ts_s) * 1e9))
            hdg = (base_hdg + 0.2 * (i * 0.1)) % 360.0
            rec = struct.pack(
                "<4sHHIIIddfffff",
                b"#KMB",
                stride,
                1,
                ts_s,
                ts_ns,
                0,
                45.2321,
                -3.1120,
                47.0,
                1.2,
                -0.5,
                hdg,
                0.05,
            )
            recs.extend(rec + b"\x00" * (stride - len(rec)))
        chunks.append(_pack_dgm(b"#SKM", info + bytes(recs), t0))

    path.write_bytes(b"".join(chunks))
    return path


def test_kmall_reader_svp_spo_skm_and_1hz_resampling(tmp_path: Path) -> None:
    kmall_file = _write_synthetic_kmall(tmp_path / "0001_synthetic.kmall")
    bundle = read_kmall_bundle(kmall_file, resample_1hz=True)

    assert bundle.installation.system_model == "EM 2040 - Single Tx dual Rx"
    assert len(bundle.svp_casts) == 1  # Deduplicated from 2 identical packets!
    cast = bundle.svp_casts[0]
    assert cast.sensor_format == "S01"
    assert len(cast.data) == 4
    assert cast.lat == pytest.approx(45.20)
    assert cast.lon == pytest.approx(-3.10)

    # Verify Primary (ID 1) vs Secondary (ID 0) detection from #IIP & status bits
    pos_prim = select_kmall_sensor(
        bundle.position_series, "Primary (Active)", kind="position"
    )
    pos_sec = select_kmall_sensor(
        bundle.position_series, "Secondary (Passive)", kind="position"
    )
    assert pos_prim.sensor_id == 1 and pos_prim.is_active is True
    assert pos_sec.sensor_id == 0 and pos_sec.is_active is False
    assert len(pos_prim.data) >= 10
    # Whole-second timestamps after 1 Hz resampling
    assert all(dt.microsecond == 0 for dt in pos_prim.data["Datetime"])

    hdg_prim = select_kmall_sensor(
        bundle.heading_series, "Primary (Active)", kind="heading"
    )
    hdg_sec = select_kmall_sensor(
        bundle.heading_series, "Secondary (Passive)", kind="heading"
    )
    assert hdg_prim.sensor_id == 1 and hdg_prim.is_active is True
    assert hdg_sec.sensor_id == 0 and hdg_sec.is_active is False
    # Circular interpolation across 359.5° -> 0.5° should never jump to ~180°!
    hdg_vals = hdg_prim.data["Heading"].to_numpy()
    assert np.all((hdg_vals >= 358.0) | (hdg_vals <= 5.0))


def test_kmall_extractor_tool_and_cli(tmp_path: Path) -> None:
    kmall_file = _write_synthetic_kmall(tmp_path / "line_01.kmall")
    out_dir = tmp_path / "extracted"

    res = run_kmall_extractor(
        KmallExtractorConfig(
            input_path=kmall_file,
            output_folder=out_dir,
            resample_1hz=True,
            export_full_metadata=True,
        )
    )
    assert res.files_scanned == 1
    assert any(p.suffix == ".asvp" for p in res.svp_files)
    assert any(p.name.endswith("_ctd.csv") for p in res.svp_files)
    assert any("POS_Primary_ID1_1Hz_UTM.txt" in p.name for p in res.position_files)
    assert any("POS_Secondary_ID0_1Hz_UTM.txt" in p.name for p in res.position_files)
    assert any("HDG_Primary_ID1_1Hz.txt" in p.name for p in res.heading_files)
    assert any("HDG_Secondary_ID0_1Hz.txt" in p.name for p in res.heading_files)
    assert any("MOT_Primary_ID1_1Hz.txt" in p.name for p in res.motion_files)
    assert any("MOT_Secondary_ID0_1Hz.txt" in p.name for p in res.motion_files)
    assert res.summary_file is not None and res.summary_file.is_file()

    # Verify Motion ASCII output columns & values (Datetime, Roll, Pitch, Heave)
    import pandas as pd

    mot_txt = next(p for p in res.motion_files if "MOT_Primary_ID1_1Hz.txt" in p.name)
    df_mot = pd.read_csv(mot_txt)
    assert list(df_mot.columns) == ["Datetime", "Roll", "Pitch", "Heave"]
    assert len(df_mot) >= 10
    assert df_mot["Roll"].iloc[0] == pytest.approx(1.2, abs=1e-3)
    assert df_mot["Pitch"].iloc[0] == pytest.approx(-0.5, abs=1e-3)
    assert df_mot["Heave"].iloc[0] == pytest.approx(0.05, abs=1e-3)

    # Extracted ASCII files must be directly readable by SVP, GNSS, and Heading readers!
    asvp_path = next(p for p in res.svp_files if p.suffix == ".asvp")
    svp_prof = read_svp_file(asvp_path)
    assert len(svp_prof.data) == 3  # depth 0.0 removed by default

    pos_txt = next(p for p in res.position_files if p.name.endswith("_UTM.txt"))
    df_pos = read_gnss_position_file(pos_txt, role="Observed")
    assert len(df_pos) >= 10
    assert "UTM_EASTING_Observed" in df_pos.columns

    hdg_txt = next(p for p in res.heading_files if "HDG_Primary" in p.name)
    df_hdg = read_heading_file(hdg_txt, role="Observed")
    assert len(df_hdg) >= 10
    assert "HEADING_Observed" in df_hdg.columns

    # CLI test
    cli_out = tmp_path / "cli_out"
    runner = CliRunner()
    cli_res = runner.invoke(
        cli_app,
        ["kmall-extract", str(kmall_file), "--out", str(cli_out), "--1hz"],
    )
    assert cli_res.exit_code == 0, cli_res.output
    assert list(cli_out.glob("*.asvp"))
    assert list(cli_out.glob("*_UTM.txt"))
    assert list(cli_out.glob("*_HDG_*.txt"))
    assert list(cli_out.glob("*_MOT_*.txt"))

    # Motion-only extraction CLI test
    mot_only_out = tmp_path / "cli_mot_only"
    cli_mot = runner.invoke(
        cli_app,
        [
            "kmall-extract",
            str(kmall_file),
            "--out",
            str(mot_only_out),
            "--no-svp",
            "--no-position",
            "--no-heading",
            "--motion",
            "--minimal-csv",
        ],
    )
    assert cli_mot.exit_code == 0, cli_mot.output
    assert not list(mot_only_out.glob("*_HDG_*.txt"))
    assert len(list(mot_only_out.glob("*_MOT_*.txt"))) == 2


def test_direct_kmall_in_svp_dgnss_and_heading_tools(tmp_path: Path) -> None:
    kmall_file = _write_synthetic_kmall(tmp_path / "direct_01.kmall")

    # 1. Direct .kmall -> SVP Report
    svp_out = tmp_path / "svp_out"
    svp_res = run_svp_report(
        SvpReportConfig(
            input_path=kmall_file,
            output_folder=svp_out,
            vessel="Arctic",
            offline_html=False,
        )
    )
    assert svp_res.processed_count == 1
    assert svp_res.pdf_files[0].is_file()

    # 2. Direct .kmall -> SVP Comparison (compare .kmall against exported .asvp)
    ext_dir = tmp_path / "ext"
    ext_res = run_kmall_extractor(
        KmallExtractorConfig(input_path=kmall_file, output_folder=ext_dir)
    )
    asvp_file = next(p for p in ext_res.svp_files if p.suffix == ".asvp")
    cmp_res = run_svp_comparison(
        SvpComparisonConfig(
            primary_path=kmall_file,
            secondary_path=asvp_file,
            output_folder=tmp_path / "svp_cmp",
            offline_html=False,
        )
    )
    assert cmp_res.pdf_file.is_file()
    assert abs(cmp_res.stats.mean_diff) < 0.05

    # 3. Direct .kmall -> DGNSS Verification (KMALL Primary vs extracted Secondary UTM TXT)
    sec_pos_txt = next(
        p for p in ext_res.position_files if "POS_Secondary_ID0_1Hz_UTM.txt" in p.name
    )
    dgnss_res = run_dgnss_verification(
        DgnssVerificationConfig(
            observed_path=kmall_file,
            reference_path=sec_pos_txt,
            output_folder=tmp_path / "dgnss_out",
            observed_time_system="UTC",
            reference_time_system="UTC",
            kmall_position_sensor="Primary (Active)",
            offline_html=False,
        )
    )
    assert dgnss_res.pdf_file.is_file()
    assert dgnss_res.stats.observations_count >= 10

    # 4. Direct .kmall -> Heading Verification (KMALL Observed Heading vs synthetic PosMV-style antennas)
    prim_pos_csv = next(
        p for p in ext_res.position_files if "POS_Primary_ID1_1Hz_Full.csv" in p.name
    )
    import pandas as pd

    df_full = pd.read_csv(prim_pos_csv)
    # Build two POS MV tab-separated antenna files separated by ~10 m North (0° True)
    pos_ant = tmp_path / "ant_pos.txt"
    vec_ant = tmp_path / "ant_vec.txt"
    pos_tab = pd.DataFrame(
        {
            "UTCTime": df_full["Datetime"],
            "Lat": df_full["Lat"],
            "Long": df_full["Lon"],
            "Easting": df_full["Easting"],
            "Northing": df_full["Northing"],
        }
    )
    vec_tab = pd.DataFrame(
        {
            "UTCTime": df_full["Datetime"],
            "Lat": df_full["Lat"] + 0.0001,
            "Long": df_full["Lon"],
            "Easting": df_full["Easting"],
            "Northing": df_full["Northing"] + 10.0,
        }
    )
    pos_tab.to_csv(pos_ant, sep="\t", index=False)
    vec_tab.to_csv(vec_ant, sep="\t", index=False)

    hdg_res = run_heading_verification(
        HeadingVerificationConfig(
            position_antenna_path=pos_ant,
            vector_antenna_path=vec_ant,
            observed_heading_path=kmall_file,
            output_folder=tmp_path / "hdg_out",
            reference_time_system="UTC",
            observed_hdg_time_system="UTC",
            kmall_heading_sensor="Secondary (Passive)",
            offline_html=False,
        )
    )
    assert hdg_res.pdf_file.is_file()
    assert hdg_res.stats.observations_count >= 10


def test_gui_kmall_extractor_and_cli_builder(tmp_path: Path) -> None:
    _qapp()
    settings = QSettings(str(tmp_path / "settings.ini"), QSettings.Format.IniFormat)
    win = MainWindow(settings=settings)
    win._select_tool("kmall_extractor")
    assert win.current_form.tool.tool_id == "kmall_extractor"
    vals = win.current_form.get_values()
    assert vals["extract_svp"] is True
    assert vals["extract_position"] is True
    assert vals["extract_heading"] is True
    assert vals["extract_motion"] is True
    assert vals["resample_1hz"] is True

    cmd = build_cli_command(
        "kmall_extractor",
        {
            "input_path": "/data/raw_kmall",
            "output_folder": "/data/ascii_out",
            "extract_svp": True,
            "extract_position": True,
            "extract_heading": False,
            "extract_motion": False,
            "resample_1hz": False,
            "export_full_metadata": True,
        },
    )
    assert "fgmg-survey kmall-extract" in cmd
    assert "--no-heading" in cmd
    assert "--no-motion" in cmd
    assert "--native-rate" in cmd
    win.close()


@pytest.mark.skipif(
    not REAL_KMALL_PATH.is_file(), reason="Real EM2040 .kmall test file not present"
)
def test_real_em2040_kmall_extraction_and_svp_report(tmp_path: Path) -> None:
    bundle = read_kmall_bundle(REAL_KMALL_PATH, resample_1hz=True)
    assert "EM 2040" in bundle.installation.system_model
    assert len(bundle.svp_casts) >= 1
    assert len(bundle.svp_casts[0].data) == 199
    assert 0 in bundle.position_series and 1 in bundle.position_series
    assert 0 in bundle.heading_series and 1 in bundle.heading_series
    assert bundle.position_series[1].is_active is True
    assert bundle.position_series[0].is_active is False
    assert bundle.heading_series[1].is_active is True
    assert bundle.heading_series[0].is_active is False

    ext_res = run_kmall_extractor(
        KmallExtractorConfig(
            input_path=REAL_KMALL_PATH,
            output_folder=tmp_path / "real_ext",
            resample_1hz=True,
        )
    )
    assert ext_res.svp_files and ext_res.position_files and ext_res.heading_files

    svp_res = run_svp_report(
        SvpReportConfig(
            input_path=REAL_KMALL_PATH,
            output_folder=tmp_path / "real_svp_pdf",
            vessel="Arctic",
            offline_html=False,
        )
    )
    assert svp_res.processed_count == 1
    assert svp_res.pdf_files[0].is_file()
