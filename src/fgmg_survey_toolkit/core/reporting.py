"""Shared A4 Matplotlib report layout, Fugro color palette, and logo utilities."""

from __future__ import annotations

import html
from collections.abc import Sequence
from datetime import datetime
from pathlib import Path
from typing import Any, Literal

import matplotlib
import numpy as np
import plotly.graph_objects as go
from matplotlib.axes import Axes
from matplotlib.backends.backend_pdf import PdfPages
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


def format_duration_seconds(seconds: float) -> str:
    """Format a duration in seconds as compact human-readable `Xh YYm ZZs` text."""
    total = max(0, int(round(seconds)))
    hours, rem = divmod(total, 3600)
    minutes, secs = divmod(rem, 60)
    if hours > 0:
        return f"{hours}h {minutes:02d}m {secs:02d}s"
    if minutes > 0:
        return f"{minutes}m {secs:02d}s"
    return f"{secs}s"


def slugify(text: str, default: str = "item") -> str:
    """Normalize text into a filesystem-safe ASCII slug."""
    parts: list[str] = []
    prev_sep = False
    for ch in text.strip():
        if ch.isascii() and (ch.isalnum() or ch in ("_", "-")):
            parts.append(ch)
            prev_sep = False
        elif not prev_sep:
            parts.append("_")
            prev_sep = True
    return "".join(parts).strip("_") or default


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


def build_report_suptitle(
    title: str,
    *,
    project_name: str = "",
    client_name: str = "",
) -> str:
    """Build standard 1–3 line Matplotlib figure suptitle from title, project, and client."""
    parts = [title]
    if project_name.strip():
        parts.append(project_name.strip())
    if client_name.strip():
        parts.append(client_name.strip())
    return "\n\n".join(parts)


def save_matplotlib_figure_outputs(
    fig: Figure,
    pdf_path: Path,
    *,
    pdf_metadata: dict[str, Any],
    save_png: bool = False,
    dpi: int = DPI_DEFAULT,
) -> Path | None:
    """Save an A4 Matplotlib figure to PDF (and optional PNG) and always close it."""
    png_path: Path | None = None
    try:
        if save_png:
            png_path = pdf_path.with_suffix(".png")
            fig.savefig(png_path, dpi=dpi)
        with PdfPages(pdf_path, metadata=pdf_metadata) as pdf:
            pdf.savefig(fig, dpi=dpi)
    finally:
        plt.close(fig)
    return png_path


def add_styled_mpl_table(
    ax: Axes,
    *,
    cell_text: list[list[str]],
    col_labels: Sequence[str],
    col_widths: Sequence[float],
    bbox: Any,
    header_color: str = "#6788b1",
    row_loc: Literal["left", "center", "right"] = "right",
    font_size: int = 7,
) -> Any:
    """Attach a consistently styled summary table below a Matplotlib Axes."""
    tbl = ax.table(
        cellText=cell_text,
        colLabels=list(col_labels),
        loc="bottom",
        colColours=[header_color] * len(col_labels),
        cellLoc="center",
        rowLoc=row_loc,
        colWidths=list(col_widths),
        bbox=bbox,
    )
    tbl.auto_set_font_size(False)
    tbl.set_fontsize(font_size)
    return tbl


def build_styled_plotly_table(
    headers: Sequence[str],
    cells: Sequence[Sequence[str]],
    *,
    header_color: str = COLOR_SV,
    cell_fill_color: str = "#f8f9fa",
    font_size: int = 11,
) -> go.Table:
    """Build a consistently styled Plotly summary `go.Table` trace."""
    return go.Table(
        header={
            "values": list(headers),
            "fill_color": header_color,
            "font": {"color": "white", "size": font_size},
            "align": "center",
        },
        cells={
            "values": [list(col) for col in cells],
            "fill_color": cell_fill_color,
            "font": {"size": font_size},
            "align": "center",
        },
    )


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
