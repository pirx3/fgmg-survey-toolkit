"""Tests for Kongsberg KMALL reader, KMALL Extractor tool/CLI/GUI, and direct tool integration."""

from __future__ import annotations

import json
import re
import struct
import threading
from datetime import UTC, datetime
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
from PySide6.QtCore import QSettings
from PySide6.QtWidgets import QApplication
from typer.testing import CliRunner

from fgmg_survey_toolkit.cli import app as cli_app
from fgmg_survey_toolkit.core.mapping import (
    EMODNET_WMS_URL,
    ESRI_OCEAN_TILE_URL,
    GEBCO_WMS_URL,
    LEAFLET_CSS_INTEGRITY,
    LEAFLET_JS_INTEGRITY,
    OPENSEAMAP_TILE_URL,
    make_kmall_track_map_html,
)
from fgmg_survey_toolkit.core.models import OperationCancelledError, SvpReportConfig
from fgmg_survey_toolkit.core.readers.gnss import (
    read_gnss_position_file,
    read_heading_file,
)
from fgmg_survey_toolkit.core.readers.kmall import (
    KmallCoverageSeries,
    KmallSensorSeries,
    parse_iop_text,
    read_kmall_bundle,
    resample_heading_1hz,
    resample_position_1hz,
    select_kmall_sensor,
)
from fgmg_survey_toolkit.core.readers.svp import read_svp_file
from fgmg_survey_toolkit.core.runtime_report import (
    render_runtime_parameters_html,
    render_runtime_parameters_markdown,
)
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
    make_kmall_motion_plotly_figure,
    run_kmall_extractor,
)
from fgmg_survey_toolkit.core.tools.svp_comparison import (
    SvpComparisonConfig,
    run_svp_comparison,
)
from fgmg_survey_toolkit.core.tools.svp_report import run_svp_report
from fgmg_survey_toolkit.gui.app import MainWindow
from fgmg_survey_toolkit.gui.cli_builder import build_cli_command
from fgmg_survey_toolkit.gui.tool_specs import ToolRunOutput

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


def _pack_iop(runtime_text: str, sec: int, nsec: int = 0) -> bytes:
    """Pack a Kongsberg `#IOP` runtime parameter datagram."""
    payload = runtime_text.encode("latin1") + b"\x00"
    body = struct.pack("<HHH", 6 + len(payload), 0, 0) + payload
    return _pack_dgm(b"#IOP", body, sec, nsec)


def _pack_mrz_ping(ping_cnt: int, sec: int, nsec: int = 0) -> bytes:
    """Pack a minimal `#MRZ` datagram carrying partition + cmnPart pingCnt."""
    body = struct.pack("<HHHH", 1, 1, 12, ping_cnt) + b"\x00" * 128
    return _pack_dgm(b"#MRZ", body, sec, nsec)


def _pack_mrz_coverage_parts(
    ping_cnt: int,
    sec: int,
    *,
    rx_ind: int,
    num_rx: int,
    ping_lat: float,
    ping_lon: float,
    soundings: list[tuple[int, int, float, float, float, float]],
    z_waterline: float = -5.0,
    swath_pos: int = 0,
    swaths_per_ping: int = 1,
    nsec: int = 0,
    split_parts: int = 1,
    rej1_by_idx: dict[int, int] | None = None,
    rt_clean_by_idx: dict[int, int] | None = None,
) -> list[bytes]:
    """Pack a spec-compliant `#MRZ` datagram into one or more partition datagrams.

    Each tuple in ``soundings`` is ``(det_type, det_method, dlat, dlon, z_m, y_m)``.
    """
    mbody = struct.pack(
        "<HHBBBBBBBB",
        12,
        ping_cnt,
        num_rx * swaths_per_ping,
        rx_ind + swath_pos * num_rx,
        swaths_per_ping,
        swath_pos,
        0,
        rx_ind,
        num_rx,
        0,
    )
    pinfo = bytearray(144)
    struct.pack_into("<H", pinfo, 0, 144)
    struct.pack_into("<HH", pinfo, 92, 1, 48)
    struct.pack_into("<f", pinfo, 108, z_waterline)
    struct.pack_into("<dd", pinfo, 124, ping_lat, ping_lon)
    tx_sector = b"\x00" * 48

    num_extra = sum(1 for s in soundings if s[0] == 1)
    num_main = len(soundings) - num_extra
    num_valid_main = sum(1 for s in soundings if s[0] == 0 and s[1] > 0)
    rxinfo = struct.pack(
        "<HHHHffffHHHH",
        32,
        num_main,
        num_valid_main,
        120,
        0.0,
        0.0,
        0.0,
        0.0,
        0,
        num_extra,
        0,
        0,
    )

    rej1_map = rej1_by_idx or {}
    rt_map = rt_clean_by_idx or {}
    snd_buf = bytearray()
    for idx, (det_type, det_method, dlat, dlon, z_val, y_val) in enumerate(soundings):
        rec = bytearray(120)
        struct.pack_into(
            "<HBBBB", rec, 0, idx, 0, det_type, det_method, rej1_map.get(idx, 0)
        )
        struct.pack_into("<ffff", rec, 88, dlat, dlon, z_val, y_val)
        struct.pack_into("<b", rec, 112, rt_map.get(idx, 0))
        snd_buf.extend(rec)

    full_payload = mbody + bytes(pinfo) + tx_sector + rxinfo + bytes(snd_buf)
    if split_parts <= 1:
        return [_pack_dgm(b"#MRZ", struct.pack("<HH", 1, 1) + full_payload, sec, nsec)]

    chunk_size = max(1, (len(full_payload) + split_parts - 1) // split_parts)
    parts: list[bytes] = []
    for part_idx in range(split_parts):
        frag = full_payload[part_idx * chunk_size : (part_idx + 1) * chunk_size]
        part_hdr = struct.pack("<HH", split_parts, part_idx + 1)
        parts.append(_pack_dgm(b"#MRZ", part_hdr + frag, sec, nsec))
    return parts


def _pack_mrz_coverage_ping(
    ping_cnt: int,
    sec: int,
    *,
    rx_ind: int,
    num_rx: int,
    ping_lat: float,
    ping_lon: float,
    soundings: list[tuple[int, int, float, float, float, float]],
    z_waterline: float = -5.0,
    swath_pos: int = 0,
    swaths_per_ping: int = 1,
    nsec: int = 0,
    split_parts: int = 1,
    rej1_by_idx: dict[int, int] | None = None,
    rt_clean_by_idx: dict[int, int] | None = None,
) -> bytes:
    """Pack a spec-compliant `#MRZ` datagram (single or multi-partition) with soundings."""
    return b"".join(
        _pack_mrz_coverage_parts(
            ping_cnt,
            sec,
            rx_ind=rx_ind,
            num_rx=num_rx,
            ping_lat=ping_lat,
            ping_lon=ping_lon,
            soundings=soundings,
            z_waterline=z_waterline,
            swath_pos=swath_pos,
            swaths_per_ping=swaths_per_ping,
            nsec=nsec,
            split_parts=split_parts,
            rej1_by_idx=rej1_by_idx,
            rt_clean_by_idx=rt_clean_by_idx,
        )
    )


def _sample_iop_text(port_angle: str = "55.0", freq: str = "200kHz") -> str:
    return (
        "\nSector coverage\n"
        f"Max angle RX_1 Port:      {port_angle}\n"
        "Max angle RX_2 Starboard: 55.0\n"
        "Beam spacing: High density\n\n"
        "Depth settings\n"
        f"Frequency: {freq}\n"
        "Dual swath: Dynamic\n\n"
        "Transmit Control\n"
        "Pitch stabilisation: On\n\n"
        "Yaw Stabilisation Mode: Off\n\n"
        "TX Power\n"
        "Transmit power level: Normal\n\n"
        "Water Column: Off\n"
    )


def _write_synthetic_kmall(path: Path) -> Path:
    """Create a realistic binary KMALL file containing #IIP, #IOP, #MRZ, #SVP, #SPO, and #SKM."""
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

    # 2. #IOP runtime parameters + #MRZ pings (including dual-swath duplicate & 0-ping click burst)
    chunks.append(_pack_iop(_sample_iop_text("55.0"), t0))
    for p_idx, ping_no in enumerate(range(100, 105)):
        # Two sub-swath #MRZ packets per ping to test unique ping counting
        chunks.append(_pack_mrz_ping(ping_no, t0 + p_idx))
        chunks.append(_pack_mrz_ping(ping_no, t0 + p_idx, 100_000_000))

    # Transient zero-ping click (56.0) immediately followed by effective state (60.0)
    chunks.append(_pack_iop(_sample_iop_text("56.0"), t0 + 5))
    chunks.append(_pack_iop(_sample_iop_text("60.0"), t0 + 5, 200_000_000))
    for p_idx, ping_no in enumerate(range(105, 110)):
        chunks.append(_pack_mrz_ping(ping_no, t0 + 6 + p_idx))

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

    # Add one unavailable coordinate sentinel (200.0 deg) and one null-island (0.0, 0.0) packet
    # that must both be filtered out before UTM projection and 1 Hz resampling
    spo_bad = struct.pack("<HHHH", 8, 1, 0x0641, 0) + struct.pack(
        "<IIfddfff", t0 + 15, 0, 99.0, 200.0, 200.0, 0.0, 0.0, 0.0
    )
    chunks.append(_pack_dgm(b"#SPO", spo_bad, t0 + 15))
    spo_null = struct.pack("<HHHH", 8, 1, 0x0641, 0) + struct.pack(
        "<IIfddfff", t0 + 16, 0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0
    )
    chunks.append(_pack_dgm(b"#SPO", spo_null, t0 + 16))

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
    logs: list[tuple[str, str]] = []
    bundle = read_kmall_bundle(
        kmall_file,
        resample_1hz=True,
        log=lambda lvl, msg: logs.append((lvl, msg)),
    )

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
    # Null-island (0.0, 0.0) epoch must be filtered with warning and never corrupt lat/UTM
    assert (pos_prim.data["Lat"] > 40.0).all()
    assert any(lvl == "warning" and "0.0, 0.0" in msg for lvl, msg in logs)
    # Whole-second timestamps after 1 Hz resampling
    assert all(dt.microsecond == 0 for dt in pos_prim.data["Datetime"])

    # Verify geographic column schema matches core.readers.gnss (Lat_*/Lon_*)
    from fgmg_survey_toolkit.core.readers.kmall import read_kmall_position_df

    df_geo = read_kmall_position_df(kmall_file, role="Observed", include_geo=True)
    assert "Lat_Observed" in df_geo.columns and "Lon_Observed" in df_geo.columns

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
            offline_html=False,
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
    assert res.map_html_file is not None and res.map_html_file.is_file()
    assert res.map_html_file.name == "line_01_Track_Map.html"
    assert res.motion_html_file is not None and res.motion_html_file.is_file()
    assert res.motion_html_file.name == "line_01_Motion_Plot.html"
    assert res.runtime_html_file is not None and res.runtime_html_file.is_file()
    assert res.runtime_html_file.name == "line_01_Runtime_Parameters.html"
    assert res.runtime_md_file is not None and res.runtime_md_file.is_file()
    assert res.runtime_md_file.name == "line_01_Runtime_Parameters.md"
    assert res.summary_file is not None and res.summary_file.is_file()

    # Verify 3-part MBS Runtime Parameters HTML & Markdown reports
    rt_html = res.runtime_html_file.read_text(encoding="utf-8")
    rt_md = res.runtime_md_file.read_text(encoding="utf-8")
    assert "1. Runtime Parameter Intervals" in rt_html
    assert "2. Baseline Parameters" in rt_html
    assert "3. Full Parameter Snapshot Matrix" in rt_html
    assert "100 – 104" in rt_html
    assert "105 – 109" in rt_html
    assert "cell-changed" in rt_html
    assert "1 transient 0-ping click(s) collapsed" in rt_html
    assert "100 – 104" in rt_md
    assert "105 – 109" in rt_md
    assert "**60.0**" in rt_md
    assert "200kHz" in rt_md

    motion_html = res.motion_html_file.read_text(encoding="utf-8")
    assert "Roll (\\u00b0)" in motion_html or "Roll (°)" in motion_html
    assert "Pitch (\\u00b0)" in motion_html or "Pitch (°)" in motion_html
    assert "Heave (m)" in motion_html
    assert "Motion Summary Statistics" in motion_html

    # Verify interactive navigation track map HTML layers, polylines, endpoints, and SVP cast
    map_html = res.map_html_file.read_text(encoding="utf-8")
    assert ESRI_OCEAN_TILE_URL in map_html
    assert EMODNET_WMS_URL in map_html
    assert GEBCO_WMS_URL in map_html
    assert OPENSEAMAP_TILE_URL in map_html
    assert LEAFLET_CSS_INTEGRITY in map_html
    assert LEAFLET_JS_INTEGRITY in map_html
    assert "layers: [esriImageryLayer, openseamapLayer]" in map_html
    assert "tile.openstreetmap.org" not in map_html
    data_match = re.search(r"const DATA = (\{.*?\});", map_html)
    assert data_match is not None
    map_data = json.loads(data_match.group(1))
    assert len(map_data["tracks"]) == 2
    assert map_data["tracks"][0]["visible_by_default"] is True
    assert map_data["tracks"][1]["visible_by_default"] is False
    assert len(map_data["tracks"][0]["segments"][0]) >= 10
    assert len(map_data["endpoints"]) == 2
    assert len(map_data["svp_casts"]) == 1
    assert "svp-sparkline" in map_data["svp_casts"][0]["popup_html"]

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
        [
            "kmall-extract",
            str(kmall_file),
            "--out",
            str(cli_out),
            "--1hz",
            "--cdn-html",
        ],
    )
    assert cli_res.exit_code == 0, cli_res.output
    assert list(cli_out.glob("*.asvp"))
    assert list(cli_out.glob("*_UTM.txt"))
    assert list(cli_out.glob("*_HDG_*.txt"))
    assert list(cli_out.glob("*_MOT_*.txt"))
    assert list(cli_out.glob("*_Track_Map.html"))
    assert list(cli_out.glob("*_Motion_Plot.html"))
    assert list(cli_out.glob("*_Runtime_Parameters.html"))
    assert list(cli_out.glob("*_Runtime_Parameters.md"))
    assert "Map HTML:" in cli_res.output
    assert "Motion HTML:" in cli_res.output
    assert "Runtime HTML:" in cli_res.output
    assert "Runtime MD:" in cli_res.output

    # --no-map, --no-motion-html, and --no-runtime suppress those deliverables
    cli_nomap_out = tmp_path / "cli_nomap"
    cli_nomap = runner.invoke(
        cli_app,
        [
            "kmall-extract",
            str(kmall_file),
            "--out",
            str(cli_nomap_out),
            "--no-map",
            "--no-motion-html",
            "--no-runtime",
        ],
    )
    assert cli_nomap.exit_code == 0, cli_nomap.output
    assert not list(cli_nomap_out.glob("*_Track_Map.html"))
    assert not list(cli_nomap_out.glob("*_Motion_Plot.html"))
    assert not list(cli_nomap_out.glob("*_Runtime_Parameters.html"))
    assert not list(cli_nomap_out.glob("*_Runtime_Parameters.md"))

    # Runtime-only extraction CLI test
    rt_only_out = tmp_path / "cli_rt_only"
    cli_rt = runner.invoke(
        cli_app,
        [
            "kmall-extract",
            str(kmall_file),
            "--out",
            str(rt_only_out),
            "--no-svp",
            "--no-position",
            "--no-heading",
            "--no-motion",
            "--no-map",
            "--no-motion-html",
            "--runtime",
        ],
    )
    assert cli_rt.exit_code == 0, cli_rt.output
    assert list(rt_only_out.glob("*_Runtime_Parameters.html"))
    assert list(rt_only_out.glob("*_Runtime_Parameters.md"))
    assert not list(rt_only_out.glob("*_MOT_*.txt"))
    assert not list(rt_only_out.glob("*_Track_Map.html"))
    assert not list(rt_only_out.glob("*_Motion_Plot.html"))

    # Map-only extraction CLI test (Track Map HTML without exporting Position ASCII or Coverage)
    map_only_out = tmp_path / "cli_map_only"
    cli_map_only = runner.invoke(
        cli_app,
        [
            "kmall-extract",
            str(kmall_file),
            "--out",
            str(map_only_out),
            "--no-svp",
            "--no-position",
            "--no-heading",
            "--no-motion",
            "--no-runtime",
            "--no-coverage",
            "--no-motion-html",
            "--map",
        ],
    )
    assert cli_map_only.exit_code == 0, cli_map_only.output
    assert list(map_only_out.glob("*_Track_Map.html"))
    assert not list(map_only_out.glob("*_POS_*"))
    assert not list(map_only_out.glob("*_Motion_Plot.html"))

    # Motion-plot-only extraction CLI test (Motion HTML without exporting Motion ASCII)
    mot_html_only_out = tmp_path / "cli_mot_html_only"
    cli_mot_html_only = runner.invoke(
        cli_app,
        [
            "kmall-extract",
            str(kmall_file),
            "--out",
            str(mot_html_only_out),
            "--no-svp",
            "--no-position",
            "--no-heading",
            "--no-motion",
            "--no-runtime",
            "--no-coverage",
            "--no-map",
            "--motion-html",
            "--cdn-html",
        ],
    )
    assert cli_mot_html_only.exit_code == 0, cli_mot_html_only.output
    assert list(mot_html_only_out.glob("*_Motion_Plot.html"))
    assert not list(mot_html_only_out.glob("*_MOT_*.txt"))
    assert not list(mot_html_only_out.glob("*_Track_Map.html"))

    # Motion-only extraction CLI test still generates Motion Plot HTML (and skips Track Map)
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
            "--no-runtime",
            "--no-map",
            "--motion",
            "--minimal-csv",
            "--cdn-html",
        ],
    )
    assert cli_mot.exit_code == 0, cli_mot.output
    assert not list(mot_only_out.glob("*_HDG_*.txt"))
    assert not list(mot_only_out.glob("*_Track_Map.html"))
    assert list(mot_only_out.glob("*_Motion_Plot.html"))
    assert len(list(mot_only_out.glob("*_MOT_*.txt"))) == 2


def test_make_kmall_motion_plotly_figure_structure_and_stats(tmp_path: Path) -> None:
    kmall_file = _write_synthetic_kmall(tmp_path / "motion_fig.kmall")
    bundle = read_kmall_bundle(kmall_file, extract_svp=False, extract_position=False)
    fig = make_kmall_motion_plotly_figure(
        bundle.heading_series,
        title="Motion QC",
        system_model=bundle.installation.system_model,
        source_name=kmall_file.name,
        resample_1hz=True,
    )
    # 2 sensors * 3 channels (Roll, Pitch, Heave) Scattergl + 1 summary Table
    scatter_traces = [t for t in fig.data if t.type == "scattergl"]
    table_traces = [t for t in fig.data if t.type == "table"]
    assert len(scatter_traces) == 6
    assert len(table_traces) == 1
    means_col = table_traces[0].cells.values[2]
    assert "+1.200" in means_col
    assert "-0.500" in means_col
    assert "+0.050" in means_col

    # Verify Primary / Secondary visibility toggle buttons
    assert len(fig.layout.updatemenus) == 1
    buttons = fig.layout.updatemenus[0].buttons
    labels = [b.label for b in buttons]
    assert labels == ["All Sensors", "Primary Only (ID 1)", "Secondary Only (ID 0)"]
    assert buttons[0].args[0]["visible"] == [True] * 7
    assert buttons[1].args[0]["visible"] == [
        True,
        True,
        True,
        False,
        False,
        False,
        True,
    ]
    assert buttons[2].args[0]["visible"] == [
        False,
        False,
        False,
        True,
        True,
        True,
        True,
    ]


def test_kmall_runtime_parameters_parsing_merging_and_xss(tmp_path: Path) -> None:
    parsed = parse_iop_text(_sample_iop_text("55.0", "200kHz"))
    assert parsed["Sector coverage / Max angle RX_1 Port"] == "55.0"
    assert parsed["Depth settings / Frequency"] == "200kHz"
    # Standalone lines after blank lines must NOT inherit previous section name
    assert parsed["Yaw Stabilisation Mode"] == "Off"
    assert parsed["Water Column"] == "Off"

    # Two consecutive KMALL files with identical parameters (plus a 0-ping bounce 55 -> 54 -> 55)
    # must merge cleanly into ONE continuous interval spanning both files!
    t0 = int(datetime(2026, 9, 5, 2, 0, 0, tzinfo=UTC).timestamp())
    f1 = tmp_path / "001_line.kmall"
    f2 = tmp_path / "002_line.kmall"
    f1.write_bytes(
        b"".join(
            [
                _pack_iop(_sample_iop_text("55.0"), t0),
                _pack_mrz_ping(200, t0 + 1),
                _pack_mrz_ping(201, t0 + 2),
                _pack_iop(_sample_iop_text("54.0"), t0 + 3),  # 0-ping bounce
                _pack_iop(_sample_iop_text("55.0"), t0 + 3, 500_000_000),
            ]
        )
    )
    f2.write_bytes(
        b"".join(
            [
                _pack_iop(_sample_iop_text("55.0"), t0 + 10),
                _pack_mrz_ping(202, t0 + 11),
                _pack_mrz_ping(203, t0 + 12),
            ]
        )
    )

    bundle = read_kmall_bundle(
        tmp_path,
        extract_svp=False,
        extract_position=False,
        extract_heading=False,
        extract_runtime=True,
    )
    rt = bundle.runtime_summary
    assert rt is not None
    assert len(rt.intervals) == 1
    assert rt.intervals[0].first_ping == 200
    assert rt.intervals[0].last_ping == 203
    assert rt.intervals[0].ping_count == 4
    assert rt.intervals[0].source_files == ["001_line.kmall", "002_line.kmall"]
    assert rt.collapsed_zero_ping_states == 1
    assert not rt.changing_param_keys

    # XSS escaping in HTML report
    html_doc = render_runtime_parameters_html(
        rt,
        title='<script>alert("xss")</script>',
        system_model='EM2040"><img src=x onerror=alert(1)>',
    )
    assert "<script>alert(" not in html_doc
    assert "<img src=x" not in html_doc
    assert "No runtime parameter changes were detected" in html_doc

    md_doc = render_runtime_parameters_markdown(rt, title="Runtime Test")
    assert "200 – 203" in md_doc
    assert "No runtime parameter changes were detected" in md_doc


def test_kmall_track_map_gap_splitting_null_filtering_and_xss() -> None:
    df = pd.DataFrame(
        {
            "Datetime": pd.to_datetime(
                [
                    "2026-09-05 01:00:00",
                    "2026-09-05 01:00:05",
                    "2026-09-05 01:00:10",  # null (0,0) -> skipped
                    "2026-09-05 01:05:00",  # >60s gap -> new segment
                    "2026-09-05 01:05:05",
                ]
            ),
            "Lat": [54.10, 54.11, 0.0, 54.20, 54.21],
            "Lon": [8.10, 8.11, 0.0, 8.20, 8.21],
            "Easting": [441000.0, 441600.0, 0.0, 447000.0, 447600.0],
            "Northing": [5995000.0, 5996000.0, 0.0, 6006000.0, 6007000.0],
            "SOG": [2.5, 2.6, 0.0, 3.0, 3.1],
            "COG": [45.0, 46.0, 0.0, 47.0, 48.0],
        }
    )
    series = KmallSensorSeries(
        sensor_id=1,
        role="primary",
        is_active=True,
        label='PosMV"><script>alert(1)</script>',
        data=df,
    )
    cov_df = pd.DataFrame(
        {
            "Datetime": pd.to_datetime(
                [
                    "2026-09-05 01:00:00",
                    "2026-09-05 01:00:05",
                    "2026-09-05 01:00:10",  # null (0,0) -> skipped
                    "2026-09-05 01:05:00",  # >60s gap -> new segment
                    "2026-09-05 01:05:05",
                ]
            ),
            "PortLat": [54.100, 54.110, 0.0, 54.200, 54.210],
            "PortLon": [8.098, 8.108, 0.0, 8.198, 8.208],
            "StbdLat": [54.100, 54.110, 0.0, 54.200, 54.210],
            "StbdLon": [8.102, 8.112, 0.0, 8.202, 8.212],
            "PortReachM": [60.0, 62.0, 0.0, 65.0, 66.0],
            "StbdReachM": [60.0, 62.0, 0.0, 65.0, 66.0],
            "SwathWidthM": [120.0, 124.0, 0.0, 130.0, 132.0],
            "MeanDepthM": [30.0, 31.0, 0.0, 32.0, 33.0],
            "ValidSoundings": [256, 256, 0, 256, 256],
        }
    )
    cov_series = KmallCoverageSeries(
        rx_id=0,
        label='RX1"><script>alert(3)</script>',
        data=cov_df,
    )
    logs: list[tuple[str, str]] = []
    html_doc, track_count = make_kmall_track_map_html(
        {1: series},
        coverage_series={0: cov_series},
        title="Track </script><img src=x onerror=alert(2)>",
        log=lambda lvl, msg: logs.append((lvl, msg)),
    )
    assert html_doc is not None
    assert track_count == 1
    assert "<script>alert(" not in html_doc
    assert "<img src=x" not in html_doc
    assert any(lvl == "warning" and "null/invalid" in msg for lvl, msg in logs)

    data_match = re.search(r"const DATA = (\{.*?\});", html_doc)
    assert data_match is not None
    payload = json.loads(data_match.group(1))
    assert len(payload["tracks"][0]["segments"]) == 2
    assert len(payload["tracks"][0]["segments"][0]) == 2
    assert len(payload["tracks"][0]["segments"][1]) == 2
    assert len(payload["coverages"]) == 1
    assert len(payload["coverages"][0]["segments"]) == 2
    assert len(payload["coverages"][0]["segments"][0]["polygon"]) == 4
    assert "<script>" not in payload["tracks"][0]["name"]
    assert "&lt;script&gt;" in payload["tracks"][0]["name"]
    assert "<script>" not in payload["coverages"][0]["name"]
    assert "&lt;script&gt;" in payload["coverages"][0]["name"]


def test_kmall_mrz_coverage_dual_rx_filtering_and_multipartition(
    tmp_path: Path,
) -> None:
    t0 = int(datetime(2026, 9, 5, 3, 0, 0, tzinfo=UTC).timestamp())
    chunks: list[bytes] = []

    iip_text = (
        "SYSTEM:EM 2040 - Single Tx dual Rx,"
        "TRAI_RX1:S=101,"
        "TRAI_RX2:S=102,"
        "POSI_1:F=GGK;U=ACTIVE\x00"
    ).encode("latin1")
    chunks.append(
        _pack_dgm(b"#IIP", struct.pack("<HHHHHH", 12, 0, 0, 0, 0, 0) + iip_text, t0)
    )

    for k in range(4):
        ts = t0 + k * 2
        lat = 54.0000 + k * 0.0010
        lon = 8.0000
        spo = struct.pack("<HHHH", 8, 0, 0x0641, 0) + struct.pack(
            "<IIfddfff", ts, 0, 0.3, lat, lon, 3.0, 0.0, 45.0
        )
        chunks.append(_pack_dgm(b"#SPO", spo, ts))

        # RX1 (Port head): valid normal detections span y = -80 m .. +2 m
        # Include rejected (det_type=2), extra (det_type=1), and no-detection (det_method=0)
        # outliers that MUST be ignored!
        rx0_soundings = [
            (2, 1, 0.0, -0.0500, 45.0, -200.0),  # Rejected -> excluded
            (0, 0, 0.0, -0.0600, 45.0, -300.0),  # No detection -> excluded
            (0, 2, 0.0, -0.0012, 45.0, -80.0),  # Valid outer Port
            (0, 2, 0.0, -0.0006, 45.0, -40.0),  # Valid mid Port
            (0, 1, 0.0, 0.00003, 45.0, 2.0),  # Valid inner Starboard overlap
            (1, 1, 0.0, 0.0500, 45.0, 250.0),  # Extra -> excluded
        ]
        chunks.append(
            _pack_mrz_coverage_ping(
                1000 + k,
                ts,
                rx_ind=0,
                num_rx=2,
                ping_lat=lat,
                ping_lon=lon,
                soundings=rx0_soundings,
                z_waterline=-5.0,
                split_parts=2 if k == 2 else 1,  # Exercise 2-partition reassembly!
            )
        )

        # RX2 (Starboard head): valid normal detections span y = -2 m .. +85 m
        rx1_soundings = [
            (0, 1, 0.0, -0.00003, 45.0, -2.0),  # Valid inner Port overlap
            (0, 2, 0.0, 0.0006, 45.0, 40.0),  # Valid mid Starboard
            (0, 2, 0.0, 0.0013, 45.0, 85.0),  # Valid outer Starboard
            (2, 2, 0.0, 0.0400, 45.0, 220.0),  # Rejected -> excluded
        ]
        chunks.append(
            _pack_mrz_coverage_ping(
                1000 + k,
                ts,
                rx_ind=1,
                num_rx=2,
                ping_lat=lat,
                ping_lon=lon,
                soundings=rx1_soundings,
                z_waterline=-5.0,
                nsec=10_000_000,
            )
        )

    kmall_file = tmp_path / "dual_rx_cov.kmall"
    kmall_file.write_bytes(b"".join(chunks))

    # Default scan leaves extract_coverage=False (fast path)
    fast_bundle = read_kmall_bundle(kmall_file)
    assert fast_bundle.coverage_series == {}

    # Enabled coverage scan decodes both RX heads and excludes rejected/extra/no-det beams
    bundle = read_kmall_bundle(kmall_file, extract_coverage=True)
    assert bundle.installation.rx_transducers == {
        0: "RX1 (S/N 101)",
        1: "RX2 (S/N 102)",
    }
    assert sorted(bundle.coverage_series.keys()) == [0, 1]
    rx0 = bundle.coverage_series[0]
    rx1 = bundle.coverage_series[1]
    assert rx0.label == "RX1 (Port)"
    assert rx0.serial_number == "101"
    assert rx1.label == "RX2 (Starboard)"
    assert rx1.serial_number == "102"
    assert len(rx0.data) == 4  # Includes the 2-partition reassembled ping!
    assert len(rx1.data) == 4
    assert rx0.data["SwathWidthM"].mean() == pytest.approx(82.0, abs=1e-3)
    assert rx0.data["PortReachM"].mean() == pytest.approx(80.0, abs=1e-3)
    assert rx0.data["StbdReachM"].mean() == pytest.approx(2.0, abs=1e-3)
    assert rx0.data["MeanDepthM"].mean() == pytest.approx(50.0, abs=1e-3)
    assert rx0.data["PortLon"].iloc[0] == pytest.approx(8.0 - 0.0012, abs=1e-6)
    assert rx1.data["SwathWidthM"].mean() == pytest.approx(87.0, abs=1e-3)
    assert rx1.data["StbdReachM"].mean() == pytest.approx(85.0, abs=1e-3)
    assert rx1.data["StbdLon"].iloc[0] == pytest.approx(8.0 + 0.0013, abs=1e-6)

    # Full KMALL Extractor run with extract_coverage=True
    out_dir = tmp_path / "cov_out"
    res = run_kmall_extractor(
        KmallExtractorConfig(
            input_path=kmall_file,
            output_folder=out_dir,
            extract_svp=False,
            extract_position=True,
            extract_heading=False,
            extract_motion=False,
            extract_runtime=False,
            extract_coverage=True,
            save_map=True,
            save_motion_html=False,
        )
    )
    # Combined (All RX) + RX1 + RX2
    assert len(res.coverage_stats) == 3
    assert res.coverage_stats[0].rx_id == -1
    assert res.coverage_stats[0].mean_width_m == pytest.approx(165.0, abs=1e-3)
    assert res.map_html_file is not None and res.map_html_file.is_file()
    assert res.summary_file is not None and res.summary_file.is_file()

    summary_txt = res.summary_file.read_text(encoding="utf-8")
    assert (
        "MBES Coverage [Combined (All RX), All RX]: 4 pings | width median 165.0 m"
        in summary_txt
    )
    assert (
        "MBES Coverage [RX1 (Port), RX ID 0]: 4 pings | width median 82.0 m"
        in summary_txt
    )
    assert (
        "MBES Coverage [RX2 (Starboard), RX ID 1]: 4 pings | width median 87.0 m"
        in summary_txt
    )

    map_html = res.map_html_file.read_text(encoding="utf-8")
    assert "preferCanvas: true" in map_html
    data_match = re.search(r"const DATA = (\{.*?\});", map_html)
    assert data_match is not None
    map_data = json.loads(data_match.group(1))
    assert len(map_data["coverages"]) == 3
    assert map_data["coverages"][0]["name"] == "MBES Coverage — Combined (All RX)"
    assert map_data["coverages"][0]["visible_by_default"] is True
    assert map_data["coverages"][1]["name"] == "MBES Coverage — RX1 (Port)"
    assert map_data["coverages"][1]["visible_by_default"] is False
    assert map_data["coverages"][2]["name"] == "MBES Coverage — RX2 (Starboard)"
    assert map_data["coverages"][2]["visible_by_default"] is False
    assert len({c["color"] for c in map_data["coverages"]}) == 3
    assert len(map_data["coverages"][0]["segments"][0]["port"]) == 4
    assert len(map_data["coverages"][0]["segments"][0]["stbd"]) == 4
    assert len(map_data["coverages"][0]["segments"][0]["polygon"]) == 8
    assert "S/N 101" in map_data["coverages"][1]["popup_html"]
    assert "mean 165.0 m" in map_data["coverages"][0]["popup_html"]
    assert "mean 82.0 m" in map_data["coverages"][1]["popup_html"]
    assert "mean 87.0 m" in map_data["coverages"][2]["popup_html"]

    # Map + coverage CLI run without exporting Position ASCII files
    cov_only_out = tmp_path / "cov_only_cli"
    runner = CliRunner()
    cli_res = runner.invoke(
        cli_app,
        [
            "kmall-extract",
            str(kmall_file),
            "--out",
            str(cov_only_out),
            "--no-svp",
            "--no-position",
            "--no-heading",
            "--no-motion",
            "--no-runtime",
            "--no-motion-html",
            "--coverage",
            "--map",
        ],
    )
    assert cli_res.exit_code == 0, cli_res.output
    assert "MBES Coverage:" in cli_res.output
    cov_maps = list(cov_only_out.glob("*_Track_Map.html"))
    assert len(cov_maps) == 1
    assert not list(cov_only_out.glob("*_POS_*"))
    cov_map_match = re.search(
        r"const DATA = (\{.*?\});", cov_maps[0].read_text(encoding="utf-8")
    )
    assert cov_map_match is not None
    cov_map_data = json.loads(cov_map_match.group(1))
    assert len(cov_map_data["tracks"]) == 1
    assert len(cov_map_data["coverages"]) == 3

    # Coverage-only map rendering when a file has no #SPO records at all
    cov_only_html, cov_only_count = make_kmall_track_map_html(
        {}, coverage_series=bundle.coverage_series
    )
    assert cov_only_html is not None
    assert cov_only_count == 3


def test_kmall_mrz_dual_swath_consolidation_stray_trim_flags_and_interleaved_parts(
    tmp_path: Path,
) -> None:
    """Verify MB-System-aligned #MRZ handling: dual-swath merging, flags, stray trim, and interleaved parts."""
    t0 = int(datetime(2026, 9, 5, 4, 0, 0, tzinfo=UTC).timestamp())
    chunks: list[bytes] = []

    # 1. Build a 14-beam coherent swath (-100..-20 m) plus:
    #    - isolated stray beam at -210 m (110 m gap -> trimmed)
    #    - rejectionInfo1 != 0 beam at -250 m (-> excluded)
    #    - realTimeCleanInfo != 0 beam at +180 m (-> excluded)
    base_y = np.linspace(-100.0, -20.0, 14)
    swath0_snd = [
        (0, 2, 0.0, -0.0040, 80.0, -250.0),  # idx 0: rej1=4 -> excluded
        (0, 2, 0.0, -0.0033, 80.0, -210.0),  # idx 1: stray 110m gap -> trimmed
    ]
    for yv in base_y:
        swath0_snd.append((0, 2, 0.0, float(yv) * 1.5e-5, 80.0, float(yv)))
    swath0_snd.append(
        (0, 2, 0.0, 0.0028, 80.0, 180.0)
    )  # idx 16: rt_clean=1 -> excluded

    # Dual-swath Fore (SwathPos=0) and Aft (SwathPos=1) across PingCnt wraparound (65535 -> 0)
    for step, ping_cnt in enumerate((65535, 0)):
        ts = t0 + step * 2
        lat = 54.0 + step * 0.0005
        lon = 8.0
        # Interleave 2-partition packets of SwathPos=0 (nsec=0) and SwathPos=1 (nsec=5_000_000)
        parts_sp0 = _pack_mrz_coverage_parts(
            ping_cnt,
            ts,
            rx_ind=0,
            num_rx=1,
            ping_lat=lat,
            ping_lon=lon,
            soundings=swath0_snd,
            swath_pos=0,
            swaths_per_ping=2,
            nsec=0,
            split_parts=2,
            rej1_by_idx={0: 4},
            rt_clean_by_idx={len(swath0_snd) - 1: 1},
        )
        # Aft swath reaches slightly wider (-108..-15 m) cleanly
        aft_y = np.linspace(-108.0, -15.0, 14)
        swath1_snd = [(0, 2, 0.0, float(yv) * 1.5e-5, 80.0, float(yv)) for yv in aft_y]
        parts_sp1 = _pack_mrz_coverage_parts(
            ping_cnt,
            ts,
            rx_ind=0,
            num_rx=1,
            ping_lat=lat,
            ping_lon=lon,
            soundings=swath1_snd,
            swath_pos=1,
            swaths_per_ping=2,
            nsec=5_000_000,
            split_parts=2,
        )
        # Interleave: sp0 part 1, sp1 part 1, sp0 part 2, sp1 part 2
        chunks.extend([parts_sp0[0], parts_sp1[0], parts_sp0[1], parts_sp1[1]])

    kmall_file = tmp_path / "dual_swath_interleaved.kmall"
    kmall_file.write_bytes(b"".join(chunks))

    bundle = read_kmall_bundle(
        kmall_file,
        extract_svp=False,
        extract_position=False,
        extract_heading=False,
        extract_coverage=True,
    )
    assert list(bundle.coverage_series.keys()) == [0]
    df = bundle.coverage_series[0].data
    # 4 #MRZ packets (2 ping cycles x 2 swaths) consolidated into exactly 2 ping cycles
    assert len(df) == 2
    assert list(df["PingCnt"]) == [65535, 0]
    # Outer bounds reflect merged Fore/Aft (-108..-15 m), with -250/-210/+180 all excluded
    assert df["PortY_m"].iloc[0] == pytest.approx(-108.0, abs=1e-3)
    assert df["StbdY_m"].iloc[0] == pytest.approx(-15.0, abs=1e-3)
    assert df["SwathWidthM"].iloc[0] == pytest.approx(93.0, abs=1e-3)

    # Verify rolling-median smoothing in mapping.py damps a single-ping 100m spike
    n_pts = 15
    spike_lons = np.full(n_pts, 7.9980, dtype=float)
    spike_lons[7] = 7.9900  # Single-ping outlier spike
    cov_df = pd.DataFrame(
        {
            "Datetime": pd.date_range("2026-09-05 04:00:00", periods=n_pts, freq="1s"),
            "PortLat": np.linspace(54.0, 54.014, n_pts),
            "PortLon": spike_lons,
            "StbdLat": np.linspace(54.0, 54.014, n_pts),
            "StbdLon": np.full(n_pts, 8.0020, dtype=float),
            "PortReachM": np.full(n_pts, 120.0),
            "StbdReachM": np.full(n_pts, 120.0),
            "SwathWidthM": np.full(n_pts, 240.0),
            "MeanDepthM": np.full(n_pts, 80.0),
            "ValidSoundings": np.full(n_pts, 300),
        }
    )
    html_doc, count = make_kmall_track_map_html(
        {},
        coverage_series={0: KmallCoverageSeries(rx_id=0, label="RX1", data=cov_df)},
    )
    assert html_doc is not None and count == 1
    m = re.search(r"const DATA = (\{.*?\});", html_doc)
    assert m is not None
    plotted_port = json.loads(m.group(1))["coverages"][0]["segments"][0]["port"]
    # The single-ping 7.9900 spike must be smoothed back to 7.9980 by rolling median
    assert all(abs(pt[1] - 7.9980) < 1e-4 for pt in plotted_port)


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
    assert vals["extract_runtime"] is True
    assert vals["extract_coverage"] is False
    assert vals["resample_1hz"] is True
    assert vals["save_map"] is True
    assert vals["save_motion_html"] is True
    assert vals["offline_html"] is True

    dummy_motion_html = tmp_path / "demo_Motion_Plot.html"
    dummy_motion_html.write_text("<html></html>", encoding="utf-8")
    dummy_map_html = tmp_path / "demo_Track_Map.html"
    dummy_map_html.write_text("<html></html>", encoding="utf-8")
    dummy_rt_html = tmp_path / "demo_Runtime_Parameters.html"
    dummy_rt_html.write_text("<html></html>", encoding="utf-8")
    win._on_run_succeeded(
        ToolRunOutput(
            output_folder=tmp_path,
            summary="Done",
            primary_html=dummy_motion_html,
            primary_map=dummy_map_html,
            primary_runtime_html=dummy_rt_html,
        )
    )
    assert win._btn_open_html.isEnabled() is True
    assert win._btn_open_map.isEnabled() is True
    assert win._btn_open_runtime.isEnabled() is True
    assert win._btn_open_runtime.isHidden() is False

    cmd = build_cli_command(
        "kmall_extractor",
        {
            "input_path": "/data/raw_kmall",
            "output_folder": "/data/ascii_out",
            "extract_svp": True,
            "extract_position": True,
            "extract_heading": False,
            "extract_motion": False,
            "extract_runtime": False,
            "extract_coverage": True,
            "resample_1hz": False,
            "export_full_metadata": True,
            "save_map": False,
            "save_motion_html": False,
            "offline_html": False,
        },
    )
    assert "fgmg-survey mbes-extract" in cmd
    assert "--no-heading" in cmd
    assert "--no-motion" in cmd
    assert "--no-runtime" in cmd
    assert "--coverage" in cmd
    assert "--native-rate" in cmd
    assert "--no-map" in cmd
    assert "--no-motion-html" in cmd
    assert "--cdn-html" in cmd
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
            offline_html=False,
        )
    )
    assert ext_res.svp_files and ext_res.position_files and ext_res.heading_files
    assert ext_res.map_html_file is not None and ext_res.map_html_file.is_file()
    assert ext_res.motion_html_file is not None and ext_res.motion_html_file.is_file()
    assert ext_res.runtime_html_file is not None and ext_res.runtime_html_file.is_file()
    assert ext_res.runtime_md_file is not None and ext_res.runtime_md_file.is_file()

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

    cov_bundle = read_kmall_bundle(
        REAL_KMALL_PATH,
        extract_svp=False,
        extract_position=False,
        extract_heading=False,
        extract_coverage=True,
    )
    assert 0 in cov_bundle.coverage_series and 1 in cov_bundle.coverage_series
    assert len(cov_bundle.coverage_series[0].data) > 50
    assert len(cov_bundle.coverage_series[1].data) > 50
    assert cov_bundle.coverage_series[0].data["SwathWidthM"].mean() > 1.0
    assert cov_bundle.coverage_series[1].data["SwathWidthM"].mean() > 1.0


def test_kmall_multipartition_mrz_runtime_fast_path_ping_count(tmp_path: Path) -> None:
    """Multi-partition #MRZ continuation packets must not inflate runtime ping_count."""
    t0 = int(datetime(2026, 9, 5, 4, 0, 0, tzinfo=UTC).timestamp())
    iop_txt = "Sector coverage:\n  Max angle Port: 60 deg\n\x00".encode("latin1")
    iop_body = struct.pack("<HHH", 6, 0, 0) + iop_txt
    soundings = [
        (0, 2, 0.0, -0.0010, 45.0, -50.0),
        (0, 2, 0.0, 0.0010, 45.0, 50.0),
    ]
    chunks = [
        _pack_dgm(b"#IOP", iop_body, t0),
        _pack_mrz_coverage_ping(
            200,
            t0 + 1,
            rx_ind=0,
            num_rx=1,
            ping_lat=54.0,
            ping_lon=8.0,
            soundings=soundings,
            split_parts=2,
        ),
        _pack_mrz_coverage_ping(
            201,
            t0 + 2,
            rx_ind=0,
            num_rx=1,
            ping_lat=54.0,
            ping_lon=8.0,
            soundings=soundings,
            split_parts=2,
        ),
    ]
    kmall_file = tmp_path / "multipart_rt.kmall"
    kmall_file.write_bytes(b"".join(chunks))

    fast_bundle = read_kmall_bundle(
        kmall_file,
        extract_svp=False,
        extract_position=False,
        extract_heading=False,
        extract_runtime=True,
        extract_coverage=False,
    )
    assert fast_bundle.runtime_summary is not None
    assert fast_bundle.runtime_summary.total_pings == 2
    assert fast_bundle.runtime_summary.first_ping == 200
    assert fast_bundle.runtime_summary.last_ping == 201


def test_kmall_1hz_resampler_preserves_exact_hit_epochs_after_gap() -> None:
    """Exact-hit whole-second epochs adjacent to a data gap must not be dropped."""
    t_vals = np.array([100.0, 101.0, 110.0, 111.0], dtype=np.float64)
    pos_df = pd.DataFrame(
        {
            "Datetime": pd.to_datetime(t_vals, unit="s"),
            "EpochSec": t_vals,
            "Lat": [54.0, 54.001, 54.010, 54.011],
            "Lon": [8.0, 8.001, 8.010, 8.011],
            "Height": [10.0, 10.1, 10.2, 10.3],
            "SOG": [3.0, 3.0, 3.0, 3.0],
            "COG": [90.0, 90.0, 90.0, 90.0],
        }
    )
    res_pos = resample_position_1hz(pos_df, max_gap_sec=2.0)
    assert list(res_pos["EpochSec"]) == [100.0, 101.0, 110.0, 111.0]

    t_lead_gap = np.array([100.0, 110.0, 111.0], dtype=np.float64)
    hdg_df = pd.DataFrame(
        {
            "Datetime": pd.to_datetime(t_lead_gap, unit="s"),
            "EpochSec": t_lead_gap,
            "Heading": [180.0, 181.0, 182.0],
            "Roll": [0.1, 0.2, 0.3],
            "Pitch": [0.0, 0.0, 0.0],
            "Heave": [0.0, 0.0, 0.0],
        }
    )
    res_hdg = resample_heading_1hz(hdg_df, max_gap_sec=2.0)
    assert list(res_hdg["EpochSec"]) == [100.0, 110.0, 111.0]
    assert np.allclose(res_hdg["Heading"], [180.0, 181.0, 182.0])


def test_kmall_extractor_respects_cancel_event(tmp_path: Path) -> None:
    """run_kmall_extractor must honor cancel_event before mkdir and before post-read exports."""
    kmall_file = _write_synthetic_kmall(tmp_path / "cancel_case.kmall")

    # (1) Pre-set cancel_event raises OperationCancelledError without creating output_folder
    out_preset = tmp_path / "out_preset"
    preset_event = threading.Event()
    preset_event.set()
    with pytest.raises(OperationCancelledError):
        run_kmall_extractor(
            KmallExtractorConfig(
                input_path=kmall_file,
                output_folder=out_preset,
                offline_html=False,
            ),
            cancel_event=preset_event,
        )
    assert not out_preset.exists()

    # (2) Cancelling right as read_mbes_bundle finishes (progress >= 80) aborts before any exports
    out_post_read = tmp_path / "out_post_read"
    post_read_event = threading.Event()

    def _on_progress(pct: int) -> None:
        if pct >= 80:
            post_read_event.set()

    with pytest.raises(OperationCancelledError):
        run_kmall_extractor(
            KmallExtractorConfig(
                input_path=kmall_file,
                output_folder=out_post_read,
                offline_html=False,
            ),
            progress=_on_progress,
            cancel_event=post_read_event,
        )
    assert post_read_event.is_set()
    assert list(out_post_read.iterdir()) == []


def test_kmall_extractor_skips_ctd_csv_for_nan_temp_salinity(tmp_path: Path) -> None:
    """SVP casts with NaN Temp and Salinity must export .asvp without a bogus _ctd.csv."""
    t0 = int(datetime(2026, 9, 5, 5, 0, 0, tzinfo=UTC).timestamp())
    svp_pts = [
        (0.0, 1526.4, float("nan"), float("nan")),
        (5.0, 1525.2, float("nan"), float("nan")),
        (10.0, 1523.8, 0.0, float("nan")),
    ]
    svp_hdr = struct.pack("<HH4sIdd", 28, len(svp_pts), b"S00\x00", t0, 45.20, -3.10)
    svp_body = svp_hdr + b"".join(
        struct.pack("<ffIff", d, sv, 0, tmp, sal) for d, sv, tmp, sal in svp_pts
    )
    kmall_file = tmp_path / "svp_nan_ctd.kmall"
    kmall_file.write_bytes(_pack_dgm(b"#SVP", svp_body, t0))

    out_dir = tmp_path / "svp_nan_out"
    res = run_kmall_extractor(
        KmallExtractorConfig(
            input_path=kmall_file,
            output_folder=out_dir,
            extract_svp=True,
            extract_position=False,
            extract_heading=False,
            extract_motion=False,
            extract_runtime=False,
            extract_coverage=False,
            export_full_metadata=True,
            save_map=False,
            save_motion_html=False,
        )
    )

    assert len(res.svp_files) == 1
    assert res.svp_files[0].suffix == ".asvp"
    assert res.svp_files[0].is_file()
    assert not any(p.name.endswith("_ctd.csv") for p in res.svp_files)
    assert list(out_dir.glob("*_ctd.csv")) == []
