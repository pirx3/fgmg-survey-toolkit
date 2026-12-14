"""Shared A4 Matplotlib report layout, Fugro color palette, and logo utilities."""

from __future__ import annotations

import html
from datetime import datetime
from pathlib import Path
from typing import Any

import matplotlib
import numpy as np
from matplotlib.axes import Axes
from matplotlib.figure import Figure
from matplotlib.offsetbox import AnnotationBbox, OffsetImage
from PIL import Image

from fgmg_survey_toolkit import __version__
from fgmg_survey_toolkit.core.models import LogCallback

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402

INCH_CM = 2.54
A4_WIDTH_CM = 21.0
A4_HEIGHT_CM = 29.7
A4_INCHES: tuple[float, float] = (A4_WIDTH_CM / INCH_CM, A4_HEIGHT_CM / INCH_CM)

DPI_DEFAULT = 300
LOGO_FIT_SIZE = 250
LOGO_ZOOM = 0.35
COMPANY_LOGO_LOC: tuple[float, float] = (0.05, 1.525)
CLIENT_LOGO_LOC: tuple[float, float] = (0.91, 1.525)

FACECOLOR_DEFAULT = "#f8f8f8"
COLOR_SV = "#012f66"
COLOR_TEMP = "#ff751b"
COLOR_SAL = "#ed2fed"
GRID_COLOR = "grey"


def make_timestamp_prefix(now: datetime | None = None) -> str:
    """Return standard YYMMDD_HHMMSS output filename prefix."""
    dt = now or datetime.now()
    return dt.strftime("%y%m%d_%H%M%S")


def escape_plotly_html(value: object) -> str:
    """Escape HTML-significant characters for Plotly layout titles and labels."""
    return html.escape(str(value), quote=True)


def escape_plotly_hover(value: object) -> str:
    """Escape HTML entities and `%` tokens for literal display inside Plotly hovertemplates."""
    return html.escape(str(value), quote=True).replace("%", "%%")


def build_pdf_metadata(
    *,
    vessel: str,
    title: str,
    created: datetime | None = None,
) -> dict[str, Any]:
    """Build standard PDF document metadata dictionary."""
    return {
        "Creator": f"FGMG Survey Toolkit v{__version__}",
        "Author": vessel,
        "Title": title,
        "CreationDate": created or datetime.now(),
    }


def create_a4_figure() -> tuple[Figure, Axes]:
    """Create a full A4 portrait Matplotlib Figure and primary Axes."""
    fig, ax = plt.subplots(figsize=A4_INCHES, constrained_layout=False)
    return fig, ax


def resize_logo(image: Image.Image, max_size: int = LOGO_FIT_SIZE) -> Image.Image:
    """Proportionally downscale a logo image to fit within `max_size` pixels."""
    width, height = image.size
    if width <= max_size and height <= max_size:
        return image
    if width > height:
        new_height = max(1, int((max_size / width) * height))
        new_width = max_size
    else:
        new_width = max(1, int((max_size / height) * width))
        new_height = max_size
    return image.resize((new_width, new_height), Image.Resampling.LANCZOS)


def add_logo(
    ax: Axes,
    image_path: Path,
    location: tuple[float, float],
    *,
    zoom: float = LOGO_ZOOM,
    max_size: int = LOGO_FIT_SIZE,
) -> None:
    """Attach a crisp logo image to `ax` matching legacy physical size at 300+ DPI."""
    with Image.open(image_path) as raw_img:
        rgba = raw_img.convert("RGBA")
        orig_max = max(rgba.size)
        # Preserve the exact physical footprint of legacy resize_logo(max_size) * zoom,
        # while retaining up to 4x pixel density so 300 DPI PDFs remain sharp.
        fit_dim = min(orig_max, max_size)
        high_res_cap = max(max_size * 4, 1000)
        resized = resize_logo(rgba, max_size=high_res_cap)
        actual_max = max(resized.size)
        arr = np.asarray(resized)
    effective_zoom = zoom * (fit_dim / actual_max) if actual_max > 0 else zoom
    imagebox = OffsetImage(arr, zoom=effective_zoom)
    ab = AnnotationBbox(imagebox, location, xycoords="axes fraction", frameon=False)
    ax.add_artist(ab)


def add_optional_logos(
    ax: Axes,
    *,
    company_logo: Path | None = None,
    client_logo: Path | None = None,
    company_loc: tuple[float, float] = COMPANY_LOGO_LOC,
    client_loc: tuple[float, float] = CLIENT_LOGO_LOC,
    log: LogCallback | None = None,
) -> None:
    """Place optional company and client logos, warning without failing if missing."""
    for label, logo_path, loc in (
        ("Company logo", company_logo, company_loc),
        ("Client logo", client_logo, client_loc),
    ):
        if logo_path is None:
            continue
        if not logo_path.is_file():
            if log is not None:
                log("warning", f"{label} not found: {logo_path}")
            continue
        try:
            add_logo(ax, logo_path, loc)
        except Exception as exc:
            if log is not None:
                log("warning", f"Could not load {label} ({logo_path}): {exc}")
