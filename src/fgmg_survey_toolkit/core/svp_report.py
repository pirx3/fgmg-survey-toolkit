"""Backward-compatible re-export for `fgmg_survey_toolkit.core.tools.svp_report`."""

from fgmg_survey_toolkit.core.tools.svp_report import (
    make_svp_figure,
    make_svp_plotly_figure,
    run_svp_report,
)

__all__ = [
    "make_svp_figure",
    "make_svp_plotly_figure",
    "run_svp_report",
]
