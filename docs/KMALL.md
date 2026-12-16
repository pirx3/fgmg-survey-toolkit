# Kongsberg MBES (`.kmall` & Legacy `.all`) Implementation Guide

FGMG Survey Toolkit includes native, high-speed support for both **Kongsberg `.kmall`** (SIS 5) and **Kongsberg legacy `.all`** (EM 120/122/300/302/710/712/1002/2000/2040/2040C/3000/3002, EM Datagram Formats `850-160692/W`) multibeam binary files, both through the unified **Kongsberg MBES Extractor** (`mbes-extract`, alias `kmall-extract`) and via direct `.kmall` / `.all` input in **SVP Report**, **SVP Comparison**, **DGNSS Verification**, and **Heading Verification**.

---

## 1. Architecture & Performance

The binary reader lives in [`src/fgmg_survey_toolkit/core/readers/kmall.py`](../src/fgmg_survey_toolkit/core/readers/kmall.py) and follows the **Kongsberg Maritime KMALL format specification (EMdgmFormat Rev J)**, **Val Schmidt's [`valschmidt/kmall`](https://github.com/valschmidt/kmall)** (BSD-2-Clause) parsing conventions, and **MB-System's [`dwcaress/MB-System`](https://github.com/dwcaress/MB-System)** (`mbsys_kmbes.c` / `.fnv` / `mbview`) practices for dual-swath ping-cycle consolidation, beam-flag filtering, and swath footprint extraction.

- **Zero extra dependencies:** Built purely on Python stdlib `struct` + `numpy` / `pandas` / `pyproj`.
- **Seek-based skipping:** Every KMALL datagram begins with a 20-byte `EMdgmHeader` containing `numBytesDgm` (`uint32`) and `dgmType` (`4s`). By default, large bathymetry (`#MRZ`) and water-column (`#MWC`) packets — typically >95% of file size — are skipped via `file.seek()`.
- **Vectorized `#SKM` & `#MRZ` decoding:** High-rate (100 Hz) `#SKM` motion/heading arrays — and optional `#MRZ` sounding blocks when `--coverage` is enabled — are decoded directly from the binary buffer via strided NumPy structured `dtype`s (`np.frombuffer`) rather than per-sample Python loops.
- **Measured throughput:** Scanning and unpacking `#IIP`, `#SVP`, `#SPO` (9,000+ epochs), and `#SKM` (~180,000 attitude samples) from a **451 MB** EM2040 `.kmall` file completes in **~0.3 s**.

---

## 2. Supported KMALL Datagrams & Sensor Detection

| Datagram | Purpose | Binary Struct / Notes |
| --- | --- | --- |
| **`#IIP`** | Installation Parameters | Extracts `SYSTEM:` model and installed `POSI_1`..`POSI_3` / `ATTI_1`..`ATTI_2` sensor formats and `U=ACTIVE` / `U=PASSIVE` roles. |
| **`#IOP`** | Runtime Parameters | 6-byte header (`numBytesCmnPart`, `info`, `status`) + SIS runtime key/value sections (`Sector coverage`, `Depth settings`, `Transmit Control`, `Filtering`, etc.), correlated with `#MRZ` ping counters (`pingCnt`) into continuous ping/UTC intervals with zero-ping click bursts collapsed. |
| **`#SVP`** | Sound Velocity Profile | 28-byte header (`numBytesCmnPart`, `numSamples`, `sensorFormat` e.g. `S00`/`S01`, `time_sec`, `lat`, `lon`) + 20-byte points (`<ffIff`: Depth, SV, padding, Temp, Salinity). Deduplicated across multi-file runs by `(timestamp, count, first_sv, last_sv, max_depth)`. |
| **`#SPO`** | Position Sensor | 8-byte `EMdgmScommon` (`sensorSystem`, `sensorStatus`) + 40-byte `EMdgmSPOdataBlock` (`timeFromSensor_sec/nanosec`, `posFixQuality`, `correctedLat`, `correctedLong`, `SOG`, `COG`, `ellipsoidHeight`). Uses sensor timestamp when non-zero (falls back to datagram header time). Filters Kongsberg unavailable coordinate sentinels (`200.0°`). |
| **`#SKM`** | Attitude / Heading (`#KMB`) | 12-byte `EMdgmSKMinfo` (`sensorSystem`, `sensorStatus`, `numSamplesArray`, `numBytesPerSample`) + strided 60-byte `KMbinary` headers (`time_sec/nanosec`, `lat`, `lon`, `height`, `roll`, `pitch`, `heading`, `heave`). |
| **`#MRZ`** | MBES Swath Coverage *(optional)* | Reassembles single- or interleaved multi-partition `EMdgmMpartition` packets, reads `EMdgmMbody` (`pingCnt`, `swathAlongPosition`, `rxTransducerInd`), `EMdgmMRZ_pingInfo` (`latitude_deg`, `longitude_deg`, `z_waterLevelReRefPoint_m`), and strided `EMdgmMRZ_sounding` records via NumPy. Filters strictly to clean normal bottom detections (`detectionType == 0`, `detectionMethod > 0`, `rejectionInfo1 == 0`, `realTimeCleanInfo == 0`), trims isolated stray outer detections, consolidates dual-swath sub-pings per ping cycle, and builds both per-RX and combined multi-RX achieved coverage footprints. Disabled by default (`--coverage` / GUI checkbox). |

### Legacy `.all` Datagram Mapping (`core/readers/all_reader.py`, Kongsberg `850-160692/W`)

| Datagram | Purpose | Binary Struct / Notes |
| --- | --- | --- |
| **`I` (`0x49`) / `i` (`0x69`)** | Installation Parameters | Extracts EM model, `STC` configuration, primary & secondary RX system serial numbers (`SMH` / `R1S` / `R2S`), and sensor metadata. Auto-detects little- vs. big-endian byte order. |
| **`R` (`0x52`)** | Runtime Parameters | Decodes the 33-byte binary runtime struct (depth/frequency mode, dual-swath, pulse form/length, max port/starboard angles & swath widths, beam spacing, TX/RX beamwidths, power, absorption, stabilization, and filter bitmasks) into human-readable `Section / Key` pairs for the HTML/Markdown runtime report. |
| **`U` (`0x55`)** | Sound Velocity Profile | Extracts `N × 8 B` `(depth_u32 * depth_res_cm / 100, sv_u32 * 0.1)`, handles pre-Rev-S millisecond timestamp quirks, and attaches the file's active vessel coordinates for SVP mapping. |
| **`P` (`0x50`) + `h` (`0x68`)** | Position & Height | Decodes Position Systems 1–3 (`lat / 2e7`, `lon / 1e7`, active bit `0x80`, NMEA sentence format) and merges active Height (`h`, cm) by timestamp. |
| **`A` (`0x41`), `n` (`0x6E`), `H` (`0x48`)** | Attitude & Heading | Vectorized decoding of Roll/Pitch/Heave/Heading with Kongsberg active-channel bit polarity (`bit 0 = 1` heading active; `bits 1–3 = 0` roll/pitch/heave active); merges active standalone Heading (`H`) when needed or exposes it as an additional heading series. |
| **`X` (`0x58`, XYZ88) + `D` (`0x44`, Depth)** | MBES Swath Coverage *(optional)* | Vectorized beam decoding (`(detInfo & 0x80) == 0` and `rtClean >= 0`), stray outer-beam trimming, dual-head RX separation (including SIS 5 same-serial dual-RX files), dual-swath pair consolidation, and WGS84 georeferencing from interpolated active Position (`P`) + embedded ping heading. |

### Primary vs. Secondary Sensor Resolution
Kongsberg logs multiple position (`#SPO`) and motion/heading (`#SKM`) sensors distinguished by `sensorSystem` (`0` = System 1, `1` = System 2, …):
1. `#IIP` installation parameters (`POSI_1` → ID `0`, `POSI_2` → ID `1`; `ATTI_1` → ID `0`, `ATTI_2` → ID `1`) explicitly mark each configured sensor as `U=ACTIVE` (**Primary**) or `U=PASSIVE` (**Secondary**).
2. If `#IIP` is absent or incomplete, `sensorStatus & 0x0001` (`1` = Active/Primary, `0` = Passive/Secondary) is used as fallback.

Users can select a sensor in DGNSS/Heading Verification by role or explicit ID:
- `Primary (Active)` *(default)*
- `Secondary (Passive)`
- `Position System 1 (ID 0)` / `Position System 2 (ID 1)` (DGNSS)
- `Attitude System 1 (ID 0)` / `Attitude System 2 (ID 1)` (Heading)

---

## 3. Timestamp Resampling (100 Hz / 5 Hz → 1 Hz) & Geodesy

In real EM2040 logs, `#SPO` position records often arrive at 5 Hz with sub-second offsets (e.g., `.044 s`, `.100 s`), while `#SKM` attitude/motion records log at ~100 Hz. Meanwhile, post-processed NRCAN / Inertial Explorer PPP `.pos` files are typically 1 Hz on exact whole seconds (`.00 s`).

Implemented in [`core/readers/kmall.py`](../src/fgmg_survey_toolkit/core/readers/kmall.py) (`_interpolate_to_1hz_grid`, `resample_position_1hz`, `resample_heading_1hz`), the default 1 Hz resampling (`resample_1hz=True`) uses **gap-safe pointwise linear/circular interpolation onto exact whole-second UTC epochs** rather than boxcar averaging or nearest-neighbor snapping:

### Step-by-Step Algorithm
1. **Sort & Deduplicate Timestamps:** Raw sensor epochs (`time_sec + time_nanosec * 1e-9`) are stably sorted and filtered to strictly increasing timestamps (`diff > 0`).
2. **Whole-Second UTC Grid:** Builds an exact 1.0 s grid from `ceil(t_first)` to `floor(t_last)` (e.g., `00:59:42`, `00:59:43`, …) so timestamps match 1 Hz PPP `.pos` epochs directly during inner-join merges.
3. **Gap Guard (`max_gap_sec = 2.0 s`):** For each grid point `g`, locates the immediately bracketing raw samples `t_left <= g <= t_right` via `np.searchsorted`. Any grid point whose bracketing span `t_right - t_left > 2.0 s` is dropped so logging dropouts or line breaks are never fabricated.
4. **Pointwise Linear & Circular Interpolation:**
   - **Linear channels (`Roll`, `Pitch`, `Heave`, `Lat`, `Lon`, `Height`, `SOG`, `FixQuality`):** Evaluated at each exact whole second via `np.interp(grid, t_u, vals)` from the two immediately bracketing samples (at 100 Hz those samples are only **10 ms apart**, e.g., `.991 s` and `.001 s`, yielding the exact instantaneous state at `.000 s`).
   - **Angular channels (`Heading`, `COG`):** Converted to radians, unwrapped across the `0° / 360°` boundary with `np.unwrap(np.deg2rad(vals))`, linearly interpolated with `np.interp`, and wrapped back into `[0°, 360°)` — preventing `~180°` wrap spikes when crossing North.
5. **Automatic UTM Projection:** After interpolating `Lat` and `Lon` to 1 Hz, `wgs84_to_utm()` in [`core/geodesy.py`](../src/fgmg_survey_toolkit/core/geodesy.py) projects the 1 Hz positions into UTM Easting/Northing via `pyproj` (and `meridian_convergence_array()` computes meridian convergence when geographic metadata is requested).

### Why This Method (and When to Use Native Rate)
- **Zero time-skew bias:** Nearest-neighbor rounding shifts sub-second samples (e.g., 100 ms at 2.8 m/s ≈ 28 cm along-track bias in Dynamic DGNSS Verification), while 1-second boxcar averaging smears dynamic turns and roll/pitch peaks. Pointwise interpolation evaluates the exact instantaneous sensor value at `.000 s` to match 1 Hz instantaneous PPP epochs.
- **No anti-aliasing low-pass filter:** Because 1 Hz resampling samples the instantaneous state rather than low-pass filtering, high-frequency motion energy above 0.5 Hz (Nyquist) is not attenuated. This is ideal for epoch-by-epoch comparison of two synchronized sensors (e.g., Primary vs. Secondary MRU or Heading vs. PPP). For full high-frequency wave/roll/heave dynamics or spectral analysis, uncheck **Resample Position, Heading & Motion to 1 Hz** (GUI) or pass `--native-rate` / `--kmall-native-rate` (CLI) to export the raw 5–100 Hz stream untouched with microsecond timestamps.

---

## 4. Two Ways to Work with `.kmall` Files

### Workflow A — Dedicated **KMALL Extractor** (Recommended for Multi-File Sessions)
Implemented in [`src/fgmg_survey_toolkit/core/tools/kmall_extractor.py`](../src/fgmg_survey_toolkit/core/tools/kmall_extractor.py) and registered in the GUI sidebar under **Data Extraction → KMALL Extractor**.

Accepts a **single `.kmall` file** or an **entire folder of `.kmall` files** (searched recursively and merged chronologically) and writes reusable ASCII outputs ready for DGNSS Verification, Heading Verification, SVP Report/Comparison, System Comparison, or Qinsy/SIS:

| Dataset | Output File Pattern | Columns / Format |
| --- | --- | --- |
| **SVP** | `<idx>_<prefix>_<YYYYMMDD_HHMM>.asvp` | Standard Kongsberg `.asvp` (`Depth SV`) |
| **SVP CTD** *(full metadata)* | `<idx>_<prefix>_<YYYYMMDD_HHMM>_ctd.csv` | `Depth,SV,Temp,Salinity` (written when Temp/Salinity are non-zero) |
| **Position (Qinsy-ready)** | `<prefix>_POS_<Primary\|Secondary>_ID<n>_<1Hz\|native>_UTM.txt` | `Datetime,Easting,Northing` (UTC) |
| **Position (Full)** | `<prefix>_POS_<Primary\|Secondary>_ID<n>_<1Hz\|native>_Full.csv` | `Datetime,Lat,Lon,Height,Easting,Northing,SOG,COG,FixQuality` |
| **Heading (Qinsy-ready)** | `<prefix>_HDG_<Primary\|Secondary>_ID<n>_<1Hz\|native>.txt` | `Datetime,Heading` (UTC) |
| **Motion (Roll/Pitch/Heave)** | `<prefix>_MOT_<Primary\|Secondary>_ID<n>_<1Hz\|native>.txt` | `Datetime,Roll,Pitch,Heave` (UTC) |
| **Attitude (Full)** | `<prefix>_ATT_<Primary\|Secondary>_ID<n>_<1Hz\|native>_Full.csv` | `Datetime,Heading,Roll,Pitch,Heave` |
| **Track Map HTML** | `<prefix>_Track_Map.html` | Interactive Canvas-accelerated Leaflet map with Primary/Secondary `#SPO` track polylines, optional `#MRZ` achieved MBES swath coverage limits (Combined All-RX footprint visible by default on dual-RX systems + individually toggleable per-RX layers, along-track smoothed boundary polylines, semi-transparent fill, and median/P5–P95 swath stats popups, `--coverage`), start/end & timestamp markers, extracted `#SVP` casts, and Esri/EMODnet/GEBCO/OpenSeaMap layers (`--map/--no-map`) |
| **Motion Plot HTML** | `<prefix>_Motion_Plot.html` | Interactive WebGL Plotly HTML time-series plot of Roll (°), Pitch (°), and Heave (m) for Primary/Secondary `#SKM` sensors with summary statistics table and sensor visibility buttons (`--motion-html/--no-motion-html`) |
| **Runtime Parameters** | `<prefix>_Runtime_Parameters.html` & `.md` | 3-part MBS `#IOP` report: grouped ping/UTC change intervals (diff-highlighted, zero-ping clicks collapsed, identical states merged across files), constant baseline parameters table, and collapsible full parameter matrix (`--runtime/--no-runtime`) |
| **Summary** | `<prefix>_kmall_summary.txt` | Echo sounder model, sensor inventory, epoch counts, optional per-RX achieved MBES swath coverage statistics (mean/min/max width, port/starboard reach, depth, coverage ratio), and output filenames |

> **Tip — Primary vs. Secondary Comparison:** Run **KMALL Extractor** on a folder of `.kmall` files, then load the exported `POS_Primary_*_UTM.txt` and `POS_Secondary_*_UTM.txt` directly into **DGNSS Verification** (or `HDG_Primary_*.txt` and `HDG_Secondary_*.txt` into **System Comparison**) to compare the vessel's primary and backup sensors directly!

### Workflow B — Direct `.kmall` Input in Existing Tools
For quick single-file checks, `.kmall` files can be selected directly without pre-extraction:
- **SVP Report (`svp-report`) & SVP Comparison (`svp-compare`):** `.kmall` is dispatched automatically in [`core/readers/svp.py`](../src/fgmg_survey_toolkit/core/readers/svp.py) (`SUPPORTED_SVP_EXTENSIONS`). Reads Depth, SV, Temp, Salinity, timestamp, and Lat/Lon from `#SVP`.
- **DGNSS Verification (`dgnss-verify`):** Select a `.kmall` file as Observed (or Reference) GNSS and choose **KMALL Position Sensor** under *Advanced Parameters* (remember to set Observed Time System to `UTC`, matching KMALL timestamps).
- **Heading Verification (`heading-verify`):** Select a `.kmall` file as Observed Heading and choose **KMALL Heading Sensor** under *Advanced Parameters* (Observed Heading Time System = `UTC`).

---

## 5. CLI Quick Reference

```bash
# Batch-extract all .kmall files in a folder at 1 Hz whole-second UTC
fgmg-survey kmall-extract ./raw_kmall_folder --out ./kmall_ascii --1hz

# Include per-RX achieved MBES swath coverage limits (#MRZ) on the Track Map & summary
fgmg-survey kmall-extract ./raw_kmall_folder --out ./kmall_ascii --1hz --coverage

# Extract only Heading at full native 100 Hz sensor rate (minimal Qinsy TXT only)
fgmg-survey kmall-extract ./0189_20260905_005941.kmall \
  --out ./hdg_native --no-svp --no-position --no-motion --native-rate --minimal-csv

# Direct SVP Report from a .kmall file
fgmg-survey svp-report ./0189_20260905_005941.kmall --project-file ./Arctic_ISPRA.toml

# Direct DGNSS Verification using the Secondary (Passive) KMALL position sensor
fgmg-survey dgnss-verify ./0189_20260905_005941.kmall ./ref_ppp.pos \
  --project-file ./Arctic_ISPRA.toml \
  --observed-ts UTC --reference-ts GPS \
  --kmall-sensor "Secondary (Passive)"

# Direct Heading Verification using the Primary (Active) KMALL heading sensor
fgmg-survey heading-verify ./prim.pos ./sec.pos ./0189_20260905_005941.kmall \
  --project-file ./Arctic_ISPRA.toml \
  --baseline "Trimble-Across" \
  --observed-ts UTC --reference-ts GPS \
  --kmall-sensor "Primary (Active)"
```

---

## 6. Verification & Tests

Test coverage lives in [`tests/test_kmall.py`](../tests/test_kmall.py):
- **Synthetic binary KMALL fixture (CI-safe on Linux & Windows):** Packs valid `#IIP`, `#MRZ`, duplicate `#SVP`, 5 Hz sub-second `#SPO` (Primary + Secondary + `200.0°` sentinel), and 10 Hz north-wrapping `#SKM` packets to verify deduplication, Primary/Secondary detection, circular heading interpolation, KMALL Extractor CLI/GUI, and direct ingestion across SVP Report, SVP Comparison, DGNSS Verification, and Heading Verification.
- **Real EM2040 `.kmall` validation:** Verifies real Kongsberg EM2040 Rev J `#IIP`, 199-point `S01` `#SVP`, dual `#SPO`, and dual 100 Hz `#SKM` extraction when local sample data is present.
