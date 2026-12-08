"""Shared A4 Matplotlib report layout, Fugro color palette, and logo utilities."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any

import matplotlib
import numpy as np
from matplotlib.axes import Axes
from matplotlib.figure import Figure
from matplotlib.offsetbox import AnnotationBbox, OffsetImage
from PIL import Image

from dataplotter_qt import __version__
from dataplotter_qt.core.models import LogCallback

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


def build_pdf_metadata(
    *,
    vessel: str,
    title: str,
    created: datetime | None = None,
) -> dict[str, Any]:
    """Build standard PDF document metadata dictionary."""
    return {
        "Creator": f"DataPlotter Qt v{__version__}",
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
    """Attach a resized logo image to `ax` using axes-fraction coordinates."""
    with Image.open(image_path) as raw_img:
        resized = resize_logo(raw_img.convert("RGBA"), max_size=max_size)
        arr = np.asarray(resized)
    imagebox = OffsetImage(arr, zoom=zoom)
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
