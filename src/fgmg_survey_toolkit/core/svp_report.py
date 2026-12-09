"""Backward-compatible re-export for `fgmg_survey_toolkit.core.tools.svp_report`."""

from fgmg_survey_toolkit.core.mapping import make_svp_map_html, write_svp_map_html
from fgmg_survey_toolkit.core.tools.svp_report import (
    make_svp_figure,
    make_svp_plotly_figure,
    run_svp_report,
)

__all__ = [
    "make_svp_figure",
    "make_svp_map_html",
    "make_svp_plotly_figure",
    "run_svp_report",
    "write_svp_map_html",
]
