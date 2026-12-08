"""Pure-Python data readers for hydrographic SVP and GNSS/time-series file formats."""

from dataplotter_qt.core.readers.gnss import (
    read_gnss_position_file,
    read_heading_file,
    read_ie_epochs_txt,
    read_nrcan_pos,
    read_posmv_txt,
    read_qinsy_gnss_txt,
)
from dataplotter_qt.core.readers.svp import (
    SUPPORTED_SVP_EXTENSIONS,
    compute_svp_stats,
    decimal_degrees_to_ddm,
    discover_svp_files,
    extract_probe_type,
    extract_profile_number,
    read_asvp_file,
    read_m1_file,
    read_s01_file,
    read_svp_file,
    read_unb_file,
)
from dataplotter_qt.core.readers.timeseries import (
    GenericSeriesData,
    read_generic_timeseries,
)
from dataplotter_qt.core.readers.weather import (
    COMPASS_16_DEGREES,
    COMPASS_16_LABELS,
    read_bol_weather_excel,
)

__all__ = [
    "COMPASS_16_DEGREES",
    "COMPASS_16_LABELS",
    "GenericSeriesData",
    "SUPPORTED_SVP_EXTENSIONS",
    "compute_svp_stats",
    "decimal_degrees_to_ddm",
    "discover_svp_files",
    "extract_probe_type",
    "extract_profile_number",
    "read_asvp_file",
    "read_bol_weather_excel",
    "read_generic_timeseries",
    "read_gnss_position_file",
    "read_heading_file",
    "read_ie_epochs_txt",
    "read_m1_file",
    "read_nrcan_pos",
    "read_posmv_txt",
    "read_qinsy_gnss_txt",
    "read_s01_file",
    "read_svp_file",
    "read_unb_file",
]
