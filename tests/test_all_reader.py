"""Tests for Kongsberg legacy `.all` binary reader, unified MBES dispatcher, CLI, and direct tools."""

from __future__ import annotations

import json
import re
import struct
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
from typer.testing import CliRunner

from fgmg_survey_toolkit.cli import app as cli_app
from fgmg_survey_toolkit.core.models import SvpReportConfig
from fgmg_survey_toolkit.core.readers.all_reader import read_all_bundle
from fgmg_survey_toolkit.core.readers.kmall import build_combined_coverage_series
from fgmg_survey_toolkit.core.readers.mbes import discover_mbes_files, read_mbes_bundle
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


def _pack_all_dgm(
    dgm_type: int,
    body: bytes,
    *,
    em_model: int = 2045,
    date_yyyymmdd: int = 20250905,
    time_ms: int = 3_600_000,
    counter: int = 1,
    sys_serial: int = 1261,
    endian: str = "<",
) -> bytes:
    """Wrap body bytes in Kongsberg `.all` framing (4U len + 16B header + body + ETX + 2U checksum)."""
    inner = (
        struct.pack(
            endian + "BBHIIHH",
            0x02,
            dgm_type,
            em_model,
            date_yyyymmdd,
            time_ms,
            counter,
            sys_serial,
        )
        + body
        + b"\x03"
    )
    checksum = sum(inner[1:-1]) & 0xFFFF
    payload = inner + struct.pack(endian + "H", checksum)
    return struct.pack(endian + "I", len(payload)) + payload


def _pack_install_i(
    kv_text: str,
    *,
    em_model: int = 2045,
    sys_serial: int = 1261,
    sec_serial: int = 2102,
    date_yyyymmdd: int = 20250905,
    time_ms: int = 3_600_000,
    endian: str = "<",
) -> bytes:
    body = struct.pack(endian + "H", sec_serial) + kv_text.encode("latin1") + b"\x00"
    return _pack_all_dgm(
        0x49,
        body,
        em_model=em_model,
        date_yyyymmdd=date_yyyymmdd,
        time_ms=time_ms,
        sys_serial=sys_serial,
        endian=endian,
    )


def _pack_svp_u(
    points: list[tuple[float, float]],
    *,
    depth_res_cm: int = 10,
    prof_date: int = 20250905,
    prof_time_s: int = 3600,
    em_model: int = 2045,
    sys_serial: int = 1261,
    date_yyyymmdd: int = 20250905,
    time_ms: int = 3_600_000,
    endian: str = "<",
) -> bytes:
    hdr = struct.pack(
        endian + "IIHH", prof_date, prof_time_s, len(points), depth_res_cm
    )
    pts = b"".join(
        struct.pack(
            endian + "II",
            int(round(d * 100.0 / depth_res_cm)),
            int(round(sv * 10.0)),
        )
        for d, sv in points
    )
    return _pack_all_dgm(
        0x55,
        hdr + pts + b"\x00",
        em_model=em_model,
        date_yyyymmdd=date_yyyymmdd,
        time_ms=time_ms,
        sys_serial=sys_serial,
        endian=endian,
    )


def _pack_pos_p(
    lat: float,
    lon: float,
    *,
    sys_desc: int = 0xC3,  # Active + System 3
    sog_mps: float = 3.0,
    cog_deg: float = 90.0,
    fix_q_m: float = 0.25,
    nmea: str = "GPGGA,010000.00,5400.00,N,00800.00,E",
    em_model: int = 2045,
    sys_serial: int = 1261,
    date_yyyymmdd: int = 20250905,
    time_ms: int = 3_600_000,
    counter: int = 1,
    endian: str = "<",
    raw_lat: int | None = None,
    raw_lon: int | None = None,
) -> bytes:
    nmea_b = nmea.encode("latin1")
    lat_i = raw_lat if raw_lat is not None else int(round(lat * 20_000_000.0))
    lon_i = raw_lon if raw_lon is not None else int(round(lon * 10_000_000.0))
    body = (
        struct.pack(
            endian + "iiHHHHBB",
            lat_i,
            lon_i,
            int(round(fix_q_m * 100.0)),
            int(round(sog_mps * 100.0)),
            int(round(cog_deg * 100.0)),
            0,
            sys_desc,
            len(nmea_b),
        )
        + nmea_b
    )
    return _pack_all_dgm(
        0x50,
        body,
        em_model=em_model,
        date_yyyymmdd=date_yyyymmdd,
        time_ms=time_ms,
        counter=counter,
        sys_serial=sys_serial,
        endian=endian,
    )


def _pack_height_h(
    height_m: float,
    *,
    em_model: int = 2045,
    sys_serial: int = 1261,
    date_yyyymmdd: int = 20250905,
    time_ms: int = 3_600_000,
    counter: int = 1,
    endian: str = "<",
) -> bytes:
    body = struct.pack(endian + "iB", int(round(height_m * 100.0)), 0)
    return _pack_all_dgm(
        0x68,
        body,
        em_model=em_model,
        date_yyyymmdd=date_yyyymmdd,
        time_ms=time_ms,
        counter=counter,
        sys_serial=sys_serial,
        endian=endian,
    )


def _pack_att_a(
    entries: list[tuple[int, float, float, float, float]],
    *,
    sensor_desc: int = 0x01,  # Sensor 1, all 4 channels active
    em_model: int = 2045,
    sys_serial: int = 1261,
    date_yyyymmdd: int = 20250905,
    time_ms: int = 3_600_000,
    counter: int = 1,
    endian: str = "<",
) -> bytes:
    buf = bytearray(struct.pack(endian + "H", len(entries)))
    for dt_ms, roll, pitch, heave, hdg in entries:
        buf.extend(
            struct.pack(
                endian + "HHhhhH",
                dt_ms,
                0,
                int(round(roll * 100.0)),
                int(round(pitch * 100.0)),
                int(round(heave * 100.0)),
                int(round((hdg % 360.0) * 100.0)),
            )
        )
    buf.append(sensor_desc)
    return _pack_all_dgm(
        0x41,
        bytes(buf),
        em_model=em_model,
        date_yyyymmdd=date_yyyymmdd,
        time_ms=time_ms,
        counter=counter,
        sys_serial=sys_serial,
        endian=endian,
    )


def _pack_hdg_h(
    entries: list[tuple[int, float]],
    *,
    active: int = 1,
    em_model: int = 2045,
    sys_serial: int = 1261,
    date_yyyymmdd: int = 20250905,
    time_ms: int = 3_600_000,
    counter: int = 1,
    endian: str = "<",
) -> bytes:
    buf = bytearray(struct.pack(endian + "H", len(entries)))
    for dt_ms, hdg in entries:
        buf.extend(struct.pack(endian + "HH", dt_ms, int(round((hdg % 360.0) * 100.0))))
    buf.append(active)
    return _pack_all_dgm(
        0x48,
        bytes(buf),
        em_model=em_model,
        date_yyyymmdd=date_yyyymmdd,
        time_ms=time_ms,
        counter=counter,
        sys_serial=sys_serial,
        endian=endian,
    )


def _pack_runtime_r(
    *,
    mode: int = 0x80 | 0x01,  # Dual swath Dynamic + 300 kHz / 190 kHz
    max_port_ang: int = 65,
    max_stbd_ang: int = 65,
    max_port_w: int = 300,
    max_stbd_w: int = 300,
    em_model: int = 2045,
    sys_serial: int = 1261,
    date_yyyymmdd: int = 20250905,
    time_ms: int = 3_600_000,
    counter: int = 100,
    endian: str = "<",
) -> bytes:
    body = struct.pack(
        endian + "BBBBBBHHHHHbBBBBBHBBBBHhB",
        0,
        0,
        0,
        0,
        mode,
        0x46,  # spike=Medium, slope=On, interference=On
        5,
        400,
        5500,
        150,
        10,
        0,
        15,
        40,
        0x23,
        10,
        0x00,
        max_port_w,
        0x03,
        max_port_ang,
        0x82,
        max_stbd_ang,
        max_stbd_w,
        0,
        0x12,
    )
    return _pack_all_dgm(
        0x52,
        body,
        em_model=em_model,
        date_yyyymmdd=date_yyyymmdd,
        time_ms=time_ms,
        counter=counter,
        sys_serial=sys_serial,
        endian=endian,
    )


def _pack_xyz88_x(
    beams: list[tuple[float, float, float, int, int]],
    *,
    heading_deg: float = 0.0,
    tx_depth_m: float = 3.0,
    em_model: int = 2045,
    sys_serial: int = 1261,
    date_yyyymmdd: int = 20250905,
    time_ms: int = 3_600_000,
    counter: int = 100,
    endian: str = "<",
) -> bytes:
    """Pack XYZ88 (0x58). Each beam is (z_m, y_m, x_m, det_info, rt_clean)."""
    n_valid = sum(1 for b in beams if (b[3] & 0x80) == 0 and b[4] >= 0)
    hdr = struct.pack(
        endian + "HHfHHfB3s",
        int(round((heading_deg % 360.0) * 100.0)),
        15000,
        tx_depth_m,
        len(beams),
        n_valid,
        25000.0,
        0,
        b"\x00\x00\x00",
    )
    buf = bytearray(hdr)
    for z, y, x, det_info, rt_clean in beams:
        buf.extend(
            struct.pack(
                endian + "fffHBbBbH",
                z,
                y,
                x,
                12,
                10,
                0,
                det_info,
                rt_clean,
                0,
            )
        )
    buf.append(0)  # spare byte
    return _pack_all_dgm(
        0x58,
        bytes(buf),
        em_model=em_model,
        date_yyyymmdd=date_yyyymmdd,
        time_ms=time_ms,
        counter=counter,
        sys_serial=sys_serial,
        endian=endian,
    )


def _pack_depth_d(
    beams: list[tuple[float, float, float]],
    *,
    heading_deg: float = 0.0,
    tx_depth_m: float = 5.0,
    z_res_cm: int = 10,
    xy_res_cm: int = 20,
    em_model: int = 300,
    sys_serial: int = 301,
    date_yyyymmdd: int = 20250905,
    time_ms: int = 3_600_000,
    counter: int = 10,
    endian: str = ">",
) -> bytes:
    """Pack legacy Depth D (0x44) datagram (supports big-endian & EM120/300 unsigned z)."""
    hdr = struct.pack(
        endian + "HHHBBBBH",
        int(round((heading_deg % 360.0) * 100.0)),
        15000,
        int(round(tx_depth_m * 100.0)),
        len(beams),
        len(beams),
        z_res_cm,
        xy_res_cm,
        2000,
    )
    z_fmt = "H" if em_model in (120, 300) else "h"
    buf = bytearray(hdr)
    for idx, (z, y, x) in enumerate(beams, start=1):
        buf.extend(
            struct.pack(
                endian + f"{z_fmt}hhhHHBBbB",
                int(round(z * 100.0 / z_res_cm)),
                int(round(y * 100.0 / xy_res_cm)),
                int(round(x * 100.0 / xy_res_cm)),
                4500,
                9000,
                1000,
                10,
                4,
                -20,
                idx,
            )
        )
    buf.extend(struct.pack("b", 0))  # transducer depth offset multiplier
    return _pack_all_dgm(
        0x44,
        bytes(buf),
        em_model=em_model,
        date_yyyymmdd=date_yyyymmdd,
        time_ms=time_ms,
        counter=counter,
        sys_serial=sys_serial,
        endian=endian,
    )


def _write_synthetic_dual_head_all(path: Path) -> Path:
    """Write a complete synthetic Dual-Head EM 2040C `.all` file with all target datagrams."""
    chunks: list[bytes] = []
    t0_ms = 3_600_000  # 01:00:00.000 UTC

    # Installation (Dual-head EM 2040C: RX1=1261, RX2=2102)
    chunks.append(
        _pack_install_i(
            "WLZ=-1.20,SMH=1261,STC=2,R1S=1261,R2S=2102,APS=2,",
            time_ms=t0_ms,
        )
    )
    # SVP cast (+ duplicate that must deduplicate)
    svp_pts = [(0.0, 1500.2), (10.0, 1501.0), (25.0, 1498.5), (50.0, 1495.0)]
    chunks.append(_pack_svp_u(svp_pts, prof_time_s=3600, time_ms=t0_ms))
    chunks.append(_pack_svp_u(svp_pts, prof_time_s=3600 * 1000, time_ms=t0_ms + 500))

    # Runtime interval 1
    chunks.append(
        _pack_runtime_r(max_port_ang=65, max_stbd_ang=65, time_ms=t0_ms, counter=100)
    )

    # 12 seconds of 2 Hz Position (Active System 3 + Passive System 1), 1 Hz Height,
    # 10 Hz Attitude (Sensor 1 active + Sensor 2 passive), and Heading (H)
    for sec in range(12):
        ms = t0_ms + sec * 1000
        lat = 54.0000 + sec * 0.00005
        lon = 8.0000
        for sub in (0, 500):
            lat_sub = lat + (sub / 1000.0) * 0.00005
            # Active System 3 (0xC3)
            chunks.append(
                _pack_pos_p(
                    lat_sub,
                    lon,
                    sys_desc=0xC3,
                    nmea="GPGGA,010000,5400,N,00800,E",
                    time_ms=ms + sub,
                    counter=sec * 2 + (sub // 500),
                )
            )
            # Passive System 1 (0x01) offset slightly East
            chunks.append(
                _pack_pos_p(
                    lat_sub,
                    lon + 0.00002,
                    sys_desc=0x01,
                    nmea="INGGA,010000,5400,N,00800,E",
                    time_ms=ms + sub,
                    counter=sec * 2 + (sub // 500),
                )
            )
        # Invalid sentinel + null island position (must be ignored)
        if sec == 2:
            chunks.append(
                _pack_pos_p(
                    0.0, 0.0, sys_desc=0xC3, time_ms=ms + 250, raw_lat=0x7FFFFFFF
                )
            )
            chunks.append(_pack_pos_p(0.0, 0.0, sys_desc=0xC3, time_ms=ms + 300))

        chunks.append(_pack_height_h(42.5, time_ms=ms, counter=sec))

        # 10 Hz Attitude A: Sensor 1 active (north-wrapping heading 359.5 -> 0.5), Sensor 2 passive
        att_entries = [
            (k * 100, 1.2, -0.5, 0.08, (359.5 + sec * 0.1 + k * 0.01) % 360.0)
            for k in range(10)
        ]
        chunks.append(
            _pack_att_a(att_entries, sensor_desc=0x01, time_ms=ms, counter=sec)
        )
        chunks.append(
            _pack_att_a(att_entries, sensor_desc=0x1E, time_ms=ms, counter=sec)
        )
        # Standalone Heading H (also present like Striker EM2040C)
        chunks.append(
            _pack_hdg_h(
                [(k * 100, (359.6 + sec * 0.1 + k * 0.01) % 360.0) for k in range(10)],
                active=0,
                time_ms=ms,
                counter=sec,
            )
        )

        # Mid-line Runtime change at sec=6
        if sec == 6:
            chunks.append(
                _pack_runtime_r(
                    max_port_ang=70, max_stbd_ang=70, time_ms=ms, counter=100 + sec
                )
            )

        # Dual-Head XYZ88 coverage pings (RX1=1261 Port -80..+2m, RX2=2102 Stbd -2..+85m)
        # Include rejected (det_info=0x81), rt_clean=-1, and stray outer beam (-210m)
        rx1_beams = [
            (47.0, -250.0, 0.0, 0x81, 0),  # Rejected -> excluded
            (47.0, -240.0, 0.0, 0x01, -1),  # Real-time cleaned -> excluded
            (47.0, -210.0, 0.0, 0x01, 0),  # Stray 130m outer beam -> trimmed
        ]
        for yv in np.linspace(-80.0, 2.0, 14):
            rx1_beams.append((47.0, float(yv), 0.0, 0x01, 0))
        chunks.append(
            _pack_xyz88_x(
                rx1_beams,
                heading_deg=0.0,
                tx_depth_m=3.0,
                sys_serial=1261,
                time_ms=ms + 100,
                counter=100 + sec,
            )
        )

        rx2_beams = [
            (47.0, float(yv), 0.0, 0x01, 0) for yv in np.linspace(-2.0, 85.0, 14)
        ]
        rx2_beams.append((47.0, 230.0, 0.0, 0x83, 0))  # Rejected -> excluded
        chunks.append(
            _pack_xyz88_x(
                rx2_beams,
                heading_deg=0.0,
                tx_depth_m=3.0,
                sys_serial=2102,
                time_ms=ms + 110,
                counter=100 + sec,
            )
        )

    path.write_bytes(b"".join(chunks))
    return path


def test_all_reader_dual_head_full_parity(tmp_path: Path) -> None:
    all_file = _write_synthetic_dual_head_all(tmp_path / "001_em2040c.all")
    bundle = read_all_bundle(
        all_file,
        extract_svp=True,
        extract_position=True,
        extract_heading=True,
        extract_runtime=True,
        extract_coverage=True,
        resample_1hz=True,
    )

    assert bundle.installation.system_model == "EM 2040C - Dual head"
    assert bundle.installation.rx_transducers == {
        0: "RX1 (S/N 1261)",
        1: "RX2 (S/N 2102)",
    }

    # SVP deduplicated and inherited vessel lat/lon from active Position P
    assert len(bundle.svp_casts) == 1
    assert len(bundle.svp_casts[0].data) == 4
    assert bundle.svp_casts[0].lat == pytest.approx(54.0, abs=1e-4)
    assert bundle.svp_casts[0].lon == pytest.approx(8.0, abs=1e-4)

    # Position: System 3 (ID 2) Active with merged Height 42.5m + System 1 (ID 0) Passive
    assert 2 in bundle.position_series and 0 in bundle.position_series
    assert bundle.position_series[2].is_active is True
    assert bundle.position_series[0].is_active is False
    assert bundle.position_series[2].data["Height"].mean() == pytest.approx(
        42.5, abs=0.05
    )

    # Attitude & Heading: ATTI_1 Primary + ATTI_2 Secondary + standalone HDG_H
    assert bundle.heading_series[0].is_active is True
    assert bundle.heading_series[1].is_active is False
    assert bundle.heading_series[0].data["Roll"].mean() == pytest.approx(1.2, abs=0.05)

    # Runtime parameters: 2 intervals with Max angle Port/Starboard changing 65 -> 70
    assert bundle.runtime_summary is not None
    assert len(bundle.runtime_summary.intervals) == 2
    assert (
        "Sector coverage / Max angle Port (deg)"
        in bundle.runtime_summary.changing_param_keys
    )
    assert (
        bundle.runtime_summary.intervals[0].params[
            "Sector coverage / Max angle Port (deg)"
        ]
        == "65"
    )
    assert (
        bundle.runtime_summary.intervals[1].params[
            "Sector coverage / Max angle Port (deg)"
        ]
        == "70"
    )

    # Dual-Head Coverage: RX1 (-80..+2m), RX2 (-2..+85m), Combined (-80..+85m = 165m)
    assert sorted(bundle.coverage_series.keys()) == [0, 1]
    assert bundle.coverage_series[0].label == "RX1 (Port)"
    assert bundle.coverage_series[0].serial_number == "1261"
    assert bundle.coverage_series[1].label == "RX2 (Starboard)"
    assert bundle.coverage_series[1].serial_number == "2102"
    assert bundle.coverage_series[0].data["SwathWidthM"].median() == pytest.approx(
        82.0, abs=0.5
    )
    assert bundle.coverage_series[1].data["SwathWidthM"].median() == pytest.approx(
        87.0, abs=0.5
    )
    # Water depth = z (47m) + tx_depth (3m) = 50m
    assert bundle.coverage_series[0].data["MeanDepthM"].median() == pytest.approx(
        50.0, abs=0.2
    )

    combined = build_combined_coverage_series(bundle.coverage_series)
    assert combined is not None
    assert combined.data["SwathWidthM"].median() == pytest.approx(165.0, abs=0.5)


def test_all_reader_legacy_depth_d_and_big_endian(tmp_path: Path) -> None:
    """Verify big-endian byte-order auto-detection and legacy Depth D (0x44) fallback."""
    t0_ms = 7_200_000
    chunks: list[bytes] = [
        _pack_install_i(
            "SMH=301,STC=0,",
            em_model=300,
            sys_serial=301,
            sec_serial=0,
            time_ms=t0_ms,
            endian=">",
        ),
        _pack_pos_p(
            60.0,
            5.0,
            sys_desc=0xC1,
            em_model=300,
            sys_serial=301,
            time_ms=t0_ms,
            endian=">",
        ),
        _pack_pos_p(
            60.001,
            5.0,
            sys_desc=0xC1,
            em_model=300,
            sys_serial=301,
            time_ms=t0_ms + 2000,
            endian=">",
        ),
        _pack_depth_d(
            [(100.0, -120.0, 0.0), (100.0, 0.0, 0.0), (100.0, 130.0, 0.0)],
            heading_deg=0.0,
            tx_depth_m=5.0,
            em_model=300,
            sys_serial=301,
            time_ms=t0_ms + 1000,
            counter=50,
            endian=">",
        ),
    ]
    all_file = tmp_path / "legacy_em300_be.all"
    all_file.write_bytes(b"".join(chunks))

    bundle = read_all_bundle(
        all_file,
        extract_svp=False,
        extract_position=True,
        extract_heading=False,
        extract_coverage=True,
        resample_1hz=False,
    )
    assert bundle.installation.system_model == "EM 300"
    assert 0 in bundle.coverage_series
    df_cov = bundle.coverage_series[0].data
    assert len(df_cov) == 1
    assert df_cov["SwathWidthM"].iloc[0] == pytest.approx(250.0, abs=0.5)
    assert df_cov["MeanDepthM"].iloc[0] == pytest.approx(105.0, abs=0.5)
    # Heading = 0° (North): Port (-120m) is West of lon 5.0, Stbd (+130m) is East of lon 5.0
    assert df_cov["PortLon"].iloc[0] < 5.0
    assert df_cov["StbdLon"].iloc[0] > 5.0


def test_all_reader_sis5_same_serial_dual_rx_and_dual_swath(tmp_path: Path) -> None:
    """Verify SIS 5 converted .all where RX1 & RX2 share sys_serial and dual-swath pairs are 1ms apart."""
    t0_ms = 3_600_000
    chunks: list[bytes] = [
        _pack_install_i(
            "SMH=140,STC=3,R1S=140,R2S=1140,",
            em_model=2040,
            sys_serial=140,
            sec_serial=1140,
            time_ms=t0_ms,
        ),
    ]
    for sec in range(6):
        chunks.append(
            _pack_pos_p(
                37.8 + sec * 0.0001,
                12.3,
                sys_desc=0xC1,
                em_model=2040,
                sys_serial=140,
                time_ms=t0_ms + sec * 1000,
                counter=sec,
            )
        )
    # 5 ping cycles (every 500 ms), each with Fore (0 ms) + Aft (1 ms) x Port & Stbd heads sharing ser=140
    ping_cnt = 1000
    for cyc in range(5):
        base_ms = t0_ms + cyc * 500 + 100
        for sub_ms in (0, 1):
            chunks.append(
                _pack_xyz88_x(
                    [
                        (30.0, float(y), 0.0, 0x01, 0)
                        for y in np.linspace(-45.0, 2.0, 10)
                    ],
                    em_model=2040,
                    sys_serial=140,
                    time_ms=base_ms + sub_ms,
                    counter=ping_cnt,
                )
            )
            chunks.append(
                _pack_xyz88_x(
                    [
                        (30.0, float(y), 0.0, 0x01, 0)
                        for y in np.linspace(-2.0, 48.0, 10)
                    ],
                    em_model=2040,
                    sys_serial=140,
                    time_ms=base_ms + sub_ms,
                    counter=ping_cnt,
                )
            )
            ping_cnt += 1

    all_file = tmp_path / "sis5_dual_rx.all"
    all_file.write_bytes(b"".join(chunks))

    bundle = read_all_bundle(
        all_file,
        extract_svp=False,
        extract_position=False,
        extract_heading=False,
        extract_coverage=True,
    )
    assert sorted(bundle.coverage_series.keys()) == [0, 1]
    assert bundle.coverage_series[0].label == "RX1 (Port)"
    assert bundle.coverage_series[1].label == "RX2 (Starboard)"
    # 10 Fore+Aft sub-pings consolidated into 5 ping cycles per head
    assert len(bundle.coverage_series[0].data) == 5
    assert len(bundle.coverage_series[1].data) == 5
    combined = build_combined_coverage_series(bundle.coverage_series)
    assert combined is not None
    assert len(combined.data) == 5
    assert combined.data["SwathWidthM"].median() == pytest.approx(93.0, abs=0.5)


def test_mbes_extractor_cli_direct_tools_and_mixed_folder(tmp_path: Path) -> None:
    """Verify mbes-extract & kmall-extract CLI, mixed .all/.kmall folders, and direct QC tools."""
    all_file = _write_synthetic_dual_head_all(tmp_path / "line_01.all")

    # 1. Full extractor via mbes-extract CLI (including coverage & runtime)
    out_cli = tmp_path / "mbes_out"
    runner = CliRunner()
    res_cli = runner.invoke(
        cli_app,
        [
            "mbes-extract",
            str(all_file),
            "--out",
            str(out_cli),
            "--coverage",
            "--cdn-html",
        ],
    )
    assert res_cli.exit_code == 0, res_cli.output
    assert "MBES Coverage:" in res_cli.output
    assert list(out_cli.glob("*.asvp"))
    assert list(out_cli.glob("*_POS_*.txt"))
    assert list(out_cli.glob("*_HDG_*.txt"))
    assert list(out_cli.glob("*_MOT_*.txt"))
    assert list(out_cli.glob("*_Runtime_Parameters.html"))
    assert list(out_cli.glob("*_Runtime_Parameters.md"))
    maps = list(out_cli.glob("*_Track_Map.html"))
    assert len(maps) == 1
    m = re.search(r"const DATA = (\{.*?\});", maps[0].read_text(encoding="utf-8"))
    assert m is not None
    map_data = json.loads(m.group(1))
    assert len(map_data["coverages"]) == 3  # Combined + RX1 + RX2
    assert map_data["coverages"][0]["name"] == "MBES Coverage — Combined (All RX)"

    # Backwards-compatible kmall-extract alias also works on .all
    alias_out = tmp_path / "alias_out"
    res_alias = runner.invoke(
        cli_app,
        [
            "kmall-extract",
            str(all_file),
            "--out",
            str(alias_out),
            "--no-map",
            "--no-motion-html",
            "--no-runtime",
        ],
    )
    assert res_alias.exit_code == 0, res_alias.output

    # 2. Direct .all in SVP Report & SVP Comparison
    svp_res = run_svp_report(
        SvpReportConfig(
            input_path=all_file,
            output_folder=tmp_path / "svp_out",
            vessel="Striker",
            offline_html=False,
        )
    )
    assert svp_res.processed_count == 1
    assert svp_res.pdf_files[0].is_file()

    asvp_file = next(out_cli.glob("*.asvp"))
    cmp_res = run_svp_comparison(
        SvpComparisonConfig(
            primary_path=all_file,
            secondary_path=asvp_file,
            output_folder=tmp_path / "svp_cmp",
            offline_html=False,
        )
    )
    assert cmp_res.pdf_file.is_file()
    assert abs(cmp_res.stats.mean_diff) < 0.05

    # 3. Direct .all in DGNSS Verification (Primary System 3 vs extracted Secondary System 1 UTM)
    sec_pos_txt = next(out_cli.glob("*_POS_Secondary_ID0_1Hz_UTM.txt"))
    dgnss_res = run_dgnss_verification(
        DgnssVerificationConfig(
            observed_path=all_file,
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

    # 4. Direct .all in Heading Verification
    prim_csv = next(out_cli.glob("*_POS_Primary_ID2_1Hz_Full.csv"))
    df_full = pd.read_csv(prim_csv)
    pos_ant = tmp_path / "ant_pos.txt"
    vec_ant = tmp_path / "ant_vec.txt"
    pd.DataFrame(
        {
            "UTCTime": df_full["Datetime"],
            "Lat": df_full["Lat"],
            "Long": df_full["Lon"],
            "Easting": df_full["Easting"],
            "Northing": df_full["Northing"],
        }
    ).to_csv(pos_ant, sep="\t", index=False)
    pd.DataFrame(
        {
            "UTCTime": df_full["Datetime"],
            "Lat": df_full["Lat"] + 0.0001,
            "Long": df_full["Lon"],
            "Easting": df_full["Easting"],
            "Northing": df_full["Northing"] + 10.0,
        }
    ).to_csv(vec_ant, sep="\t", index=False)

    hdg_res = run_heading_verification(
        HeadingVerificationConfig(
            position_antenna_path=pos_ant,
            vector_antenna_path=vec_ant,
            observed_heading_path=all_file,
            output_folder=tmp_path / "hdg_out",
            reference_time_system="UTC",
            observed_hdg_time_system="UTC",
            kmall_heading_sensor="Primary (Active)",
            offline_html=False,
        )
    )
    assert hdg_res.pdf_file.is_file()
    assert hdg_res.stats.observations_count >= 10

    # 5. Mixed .kmall + .all folder discovery & merge
    mixed_dir = tmp_path / "mixed_mbes"
    mixed_dir.mkdir()
    _write_synthetic_dual_head_all(mixed_dir / "001_legacy.all")
    # Build a minimal valid .kmall file with #IIP + #SVP + #SPO + #SKM
    t_km = 1_757_038_000  # 2025-09-05T02:06:40Z (after the .all file)

    def _km_dgm(tag: bytes, body: bytes, sec: int) -> bytes:
        tot = 20 + len(body) + 4
        return (
            struct.pack("<I4sBBHII", tot, tag, 1, 1, 2040, sec, 0)
            + body
            + struct.pack("<I", tot)
        )

    iip_b = (
        struct.pack("<HHHHHH", 12, 0, 0, 0, 0, 0)
        + b"SYSTEM:EM 2040,POSI_1:F=GGA;U=ACTIVE,ATTI_1:F=KM Binary;U=ACTIVE\x00"
    )
    svp_pts_b = b"".join(
        struct.pack("<ffIff", d, sv, 0, 12.0, 35.0)
        for d, sv in [(0.0, 1502.0), (20.0, 1500.0)]
    )
    svp_b = struct.pack("<HH4sIdd", 28, 2, b"S01\x00", t_km, 54.01, 8.01) + svp_pts_b
    spo_b1 = struct.pack("<HHHH", 8, 0, 0x0641, 0) + struct.pack(
        "<IIfddfff", t_km, 0, 0.2, 54.01, 8.01, 3.0, 0.0, 40.0
    )
    spo_b2 = struct.pack("<HHHH", 8, 0, 0x0641, 0) + struct.pack(
        "<IIfddfff", t_km + 2, 0, 0.2, 54.011, 8.01, 3.0, 0.0, 40.0
    )
    kmb = b"".join(
        struct.pack(
            "<4sHHIIIddfffff",
            b"#KMB",
            60,
            1,
            t_km + k,
            0,
            0,
            54.01,
            8.01,
            40.0,
            0.5,
            -0.2,
            15.0,
            0.01,
        )
        for k in range(3)
    )
    skm_b = struct.pack("<HBBHHHBB", 12, 0, 0x01, 1, 3, 60, 0, 0) + kmb
    (mixed_dir / "002_modern.kmall").write_bytes(
        _km_dgm(b"#IIP", iip_b, t_km)
        + _km_dgm(b"#SVP", svp_b, t_km)
        + _km_dgm(b"#SPO", spo_b1, t_km)
        + _km_dgm(b"#SPO", spo_b2, t_km + 2)
        + _km_dgm(b"#SKM", skm_b, t_km)
    )

    found = discover_mbes_files(mixed_dir)
    assert [p.name for p in found] == ["001_legacy.all", "002_modern.kmall"]

    mixed_bundle = read_mbes_bundle(mixed_dir, extract_runtime=True)
    assert len(mixed_bundle.source_files) == 2
    assert len(mixed_bundle.svp_casts) >= 2
    assert mixed_bundle.position_series
    assert mixed_bundle.heading_series
    ext_mixed = run_kmall_extractor(
        KmallExtractorConfig(
            input_path=mixed_dir,
            output_folder=tmp_path / "mixed_out",
            offline_html=False,
        )
    )
    assert ext_mixed.files_scanned == 2
    assert ext_mixed.map_html_file is not None and ext_mixed.map_html_file.is_file()


def test_all_partial_invalid_attitude_heading_preserves_nan_without_north_spikes(
    tmp_path: Path,
) -> None:
    """Partial invalid Attitude heading sentinels must remain NaN, never 0.0° spikes."""
    chunks: list[bytes] = [_pack_install_i("STC=0")]
    for sec in range(10):
        # Epochs 3..6 have invalid Kongsberg heading sentinel 0xFFFF (>= 36000)
        hdg_raw = 0xFFFF if 3 <= sec <= 6 else 18_000  # 180.00° South
        body = (
            struct.pack(
                "<HHHhhhH",
                1,  # n_entries
                0,  # dt_ms
                0,  # status
                100,  # roll = +1.00°
                -50,  # pitch = -0.50°
                20,  # heave = +0.20 m
                hdg_raw,
            )
            + bytes([0x01])  # sensor 1, all channels active
        )
        chunks.append(_pack_all_dgm(0x41, body, time_ms=3_600_000 + sec * 1000))

    all_file = tmp_path / "partial_invalid_hdg.all"
    all_file.write_bytes(b"".join(chunks))

    raw_bundle = read_all_bundle(
        all_file,
        extract_svp=False,
        extract_position=False,
        extract_heading=True,
        extract_runtime=False,
        resample_1hz=False,
    )
    raw_df = raw_bundle.heading_series[0].data
    assert len(raw_df) == 10
    assert np.all(np.isnan(raw_df["Heading"].iloc[3:7].to_numpy(dtype=float)))
    assert np.allclose(raw_df["Heading"].iloc[[0, 1, 2, 7, 8, 9]], 180.0)
    assert np.all(np.isfinite(raw_df["Roll"].to_numpy(dtype=float)))

    hz_bundle = read_all_bundle(
        all_file,
        extract_svp=False,
        extract_position=False,
        extract_heading=True,
        extract_runtime=False,
        resample_1hz=True,
    )
    hz_df = hz_bundle.heading_series[0].data
    assert len(hz_df) == 10
    assert np.all(np.isnan(hz_df["Heading"].iloc[3:7].to_numpy(dtype=float)))
    assert np.allclose(hz_df["Heading"].iloc[[0, 1, 2, 7, 8, 9]], 180.0)
    assert np.allclose(hz_df["Roll"].to_numpy(dtype=float), 1.0)
    assert np.allclose(hz_df["Pitch"].to_numpy(dtype=float), -0.5)
    assert np.allclose(hz_df["Heave"].to_numpy(dtype=float), 0.2)


def test_all_heading_merge_preserves_exact_hit_after_gap_and_all_invalid_nan(
    tmp_path: Path,
) -> None:
    """Public read_all_bundle seam: exact-hit 0x48 heading after a >2s gap stays valid, and all-invalid headings stay NaN."""
    # 1. Exact-hit 0x48 heading merged into 0x41 attitude across a >2s gap (seconds 0, 1, 5, 10, 11)
    chunks: list[bytes] = [_pack_install_i("STC=0")]
    for sec in (0, 1, 5, 10, 11):
        body = struct.pack("<HHHhhhH", 1, 0, 0, 100, -50, 20, 0xFFFF) + bytes([0x01])
        chunks.append(_pack_all_dgm(0x41, body, time_ms=3_600_000 + sec * 1000))
    chunks.append(_pack_hdg_h([(0, 10.0), (1000, 11.0)], time_ms=3_600_000))
    chunks.append(_pack_hdg_h([(0, 20.0), (1000, 21.0)], time_ms=3_610_000))

    gap_file = tmp_path / "hdg_gap_exact_hit.all"
    gap_file.write_bytes(b"".join(chunks))

    bundle = read_all_bundle(
        gap_file,
        extract_svp=False,
        extract_position=False,
        extract_heading=True,
        extract_runtime=False,
        resample_1hz=False,
    )
    df = bundle.heading_series[0].data
    assert len(df) == 5
    assert np.isnan(df["Heading"].iloc[2])
    assert np.allclose(df["Heading"].iloc[[0, 1, 3, 4]], [10.0, 11.0, 20.0, 21.0])

    # 2. All-invalid attitude headings with no 0x48 must stay NaN, never coerced to 0.0°
    all_inv_chunks: list[bytes] = [_pack_install_i("STC=0")]
    for sec in range(4):
        body = struct.pack("<HHHhhhH", 1, 0, 0, 100, -50, 20, 0xFFFF) + bytes([0x01])
        all_inv_chunks.append(_pack_all_dgm(0x41, body, time_ms=3_600_000 + sec * 1000))

    inv_file = tmp_path / "all_invalid_hdg.all"
    inv_file.write_bytes(b"".join(all_inv_chunks))
    inv_bundle = read_all_bundle(
        inv_file,
        extract_svp=False,
        extract_position=False,
        extract_heading=True,
        extract_runtime=False,
        resample_1hz=True,
    )
    inv_df = inv_bundle.heading_series[0].data
    assert len(inv_df) == 4
    assert np.all(np.isnan(inv_df["Heading"].to_numpy(dtype=float)))
    assert np.allclose(inv_df["Roll"].to_numpy(dtype=float), 1.0)


def test_read_mbes_bundle_rejects_unsupported_file_list(tmp_path: Path) -> None:
    """Passing a list of non-MBES files must raise ValueError instead of falling through."""
    notes = tmp_path / "notes.txt"
    notes.write_text("not an mbes file", encoding="utf-8")
    with pytest.raises(ValueError, match="Unsupported"):
        read_mbes_bundle([notes])


def test_read_mbes_bundle_rejects_mixed_list_with_unsupported_file(
    tmp_path: Path,
) -> None:
    """Explicit lists mixing supported MBES files with unsupported files must raise ValueError."""
    valid_all = _write_synthetic_dual_head_all(tmp_path / "line1.all")
    notes = tmp_path / "notes.txt"
    notes.write_text("not an mbes file", encoding="utf-8")
    with pytest.raises(ValueError, match="notes.txt"):
        read_mbes_bundle([valid_all, notes])
