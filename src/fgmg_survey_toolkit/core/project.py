"""File-based TOML project configuration shared across GUI and CLI tools."""

from __future__ import annotations

import os
import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from fgmg_survey_toolkit.core.models import VESSEL_LIST

SCHEMA_VERSION = 1

_FLOAT_RE = re.compile(r"[-+]?\d+(?:\.\d+)?")
_BASELINE_LINE_RE = re.compile(
    r"^Baseline\s+(.+?)\s+HDG\s+adjustment.*?:(.*)$",
    re.IGNORECASE,
)


@dataclass(slots=True)
class BaselineSpec:
    """Named vessel GNSS antenna baseline and heading adjustment angle."""

    name: str
    hdg_adjustment_deg: float = 0.0


@dataclass(slots=True)
class TimeSystemDefaults:
    """Default time systems for observed GNSS and Heading input files."""

    observed_gnss: str = "UTC"
    observed_hdg: str = "UTC"


@dataclass(slots=True)
class SensorCatalog:
    """Installed vessel GNSS and Heading system names for quick selection."""

    gnss_systems: list[str] = field(default_factory=list)
    hdg_systems: list[str] = field(default_factory=list)


@dataclass(slots=True)
class ProjectConfig:
    """Shared vessel/project configuration persisted in a portable TOML file."""

    name: str = ""
    client: str = ""
    vessel: str = VESSEL_LIST[0]
    location: str = ""
    company_logo: str = ""
    client_logo: str = ""
    default_output_folder: str = ""
    leap_seconds: int = 18
    time_systems: TimeSystemDefaults = field(default_factory=TimeSystemDefaults)
    sensors: SensorCatalog = field(default_factory=SensorCatalog)
    baselines: list[BaselineSpec] = field(default_factory=list)
    tool_settings: dict[str, dict[str, Any]] = field(default_factory=dict)
    source_path: Path | None = None

    def resolve_path(self, raw: str | Path | None) -> Path | None:
        """Resolve a stored path relative to the project TOML directory if not absolute."""
        if raw is None:
            return None
        text = str(raw).strip()
        if not text:
            return None
        path = Path(text).expanduser()
        if path.is_absolute():
            return path
        if self.source_path is not None:
            return (self.source_path.parent / path).resolve()
        return path.resolve()

    def make_portable_path(self, raw: str | Path | None) -> str:
        """Store path relative to the project directory when under the same drive/root."""
        if raw is None:
            return ""
        text = str(raw).strip()
        if not text:
            return ""
        path = Path(text).expanduser()
        if self.source_path is None or not path.is_absolute():
            return text
        base = self.source_path.parent.resolve()
        try:
            rel = Path(os.path.relpath(path.resolve(), base))
            # Only use relative path if it stays reasonably close (<= 2 parent hops)
            if rel.parts.count("..") <= 2:
                return rel.as_posix()
        except ValueError:
            # Different drive letters on Windows
            pass
        return str(path)

    def shared_tool_defaults(self) -> dict[str, Any]:
        """Return project-level parameter defaults mapped to common tool param names."""
        company_logo = self.resolve_path(self.company_logo)
        client_logo = self.resolve_path(self.client_logo)
        out_folder = self.resolve_path(self.default_output_folder)
        defaults: dict[str, Any] = {
            "vessel": self.vessel,
            "project_name": self.name,
            "client_name": self.client,
            "location": self.location,
            "leap_seconds": self.leap_seconds,
            "observed_time_system": self.time_systems.observed_gnss,
            "observed_hdg_time_system": self.time_systems.observed_hdg,
            "company_logo": str(company_logo) if company_logo else "",
            "client_logo": str(client_logo) if client_logo else "",
        }
        if self.sensors.gnss_systems:
            defaults["observed_name"] = self.sensors.gnss_systems[0]
        if self.sensors.hdg_systems:
            defaults["hdg_system_name"] = self.sensors.hdg_systems[0]
        if out_folder is not None:
            defaults["output_folder"] = str(out_folder)
        return defaults

    def get_tool_settings(self, tool_id: str) -> dict[str, Any]:
        """Return merged shared project defaults + saved per-tool overrides."""
        merged = self.shared_tool_defaults()
        saved = self.tool_settings.get(tool_id, {})
        for key, value in saved.items():
            # Shared metadata comes from [project] unless blank there
            if key in {"vessel", "project_name", "client_name", "location"}:
                if not merged.get(key) and value:
                    merged[key] = value
                continue
            merged[key] = value
        return merged

    def update_tool_settings(
        self,
        tool_id: str,
        values: dict[str, Any],
        *,
        exclude: frozenset[str] = frozenset(),
    ) -> None:
        """Persist tool-specific settings into `[tools.<tool_id>]`."""
        cleaned: dict[str, Any] = {}
        for key, val in values.items():
            if key in exclude or val is None:
                continue
            if isinstance(val, Path):
                cleaned[key] = str(val)
            elif isinstance(val, (str, bool, int, float, list)):
                cleaned[key] = val
        self.tool_settings[tool_id] = cleaned

    def find_baseline(self, name: str) -> BaselineSpec | None:
        """Look up a configured baseline by exact or case-insensitive substring match."""
        needle = name.strip().lower()
        if not needle:
            return None
        for baseline in self.baselines:
            if baseline.name.strip().lower() == needle:
                return baseline
        for baseline in self.baselines:
            if needle in baseline.name.strip().lower():
                return baseline
        return None

    def to_toml(self) -> str:
        """Serialize this project configuration into a clean, human-readable TOML document."""
        lines: list[str] = [
            f"schema_version = {SCHEMA_VERSION}",
            "",
            "[project]",
            f"name = {_toml_value(self.name)}",
            f"client = {_toml_value(self.client)}",
            f"vessel = {_toml_value(self.vessel)}",
            f"location = {_toml_value(self.location)}",
            f"company_logo = {_toml_value(self.company_logo)}",
            f"client_logo = {_toml_value(self.client_logo)}",
            f"default_output_folder = {_toml_value(self.default_output_folder)}",
            f"leap_seconds = {int(self.leap_seconds)}",
            "",
            "[time_systems]",
            f"observed_gnss = {_toml_value(self.time_systems.observed_gnss)}",
            f"observed_hdg = {_toml_value(self.time_systems.observed_hdg)}",
            "",
            "[sensors]",
            f"gnss_systems = {_toml_value(self.sensors.gnss_systems)}",
            f"hdg_systems = {_toml_value(self.sensors.hdg_systems)}",
        ]

        for baseline in self.baselines:
            lines.extend(
                [
                    "",
                    "[[baselines]]",
                    f"name = {_toml_value(baseline.name)}",
                    f"hdg_adjustment_deg = {_toml_value(float(baseline.hdg_adjustment_deg))}",
                ]
            )

        for tool_id in sorted(self.tool_settings):
            settings = self.tool_settings[tool_id]
            if not settings:
                continue
            lines.extend(["", f"[tools.{tool_id}]"])
            for key, val in settings.items():
                if val is None:
                    continue
                lines.append(f"{key} = {_toml_value(val)}")

        lines.append("")
        return "\n".join(lines)

    def save(self, path: Path | None = None) -> Path:
        """Write this project configuration to disk and update `source_path`."""
        target = Path(path) if path is not None else self.source_path
        if target is None:
            raise ValueError("Cannot save project without a target file path.")
        target = target.resolve()
        target.parent.mkdir(parents=True, exist_ok=True)
        self.source_path = target
        target.write_text(self.to_toml(), encoding="utf-8")
        return target

    @classmethod
    def load(cls, path: Path) -> ProjectConfig:
        """Load a `ProjectConfig` from a `.toml` file."""
        resolved = Path(path).resolve()
        raw = tomllib.loads(resolved.read_text(encoding="utf-8"))
        proj = raw.get("project", {})
        ts = raw.get("time_systems", {})
        sensors = raw.get("sensors", {})

        baselines = [
            BaselineSpec(
                name=str(item.get("name", "")).strip(),
                hdg_adjustment_deg=float(item.get("hdg_adjustment_deg", 0.0)),
            )
            for item in raw.get("baselines", [])
            if isinstance(item, dict) and str(item.get("name", "")).strip()
        ]

        raw_tools = raw.get("tools", {})
        tool_settings: dict[str, dict[str, Any]] = {}
        if isinstance(raw_tools, dict):
            for tool_id, cfg in raw_tools.items():
                if isinstance(cfg, dict):
                    tool_settings[str(tool_id)] = dict(cfg)

        return cls(
            name=str(proj.get("name", "")),
            client=str(proj.get("client", "")),
            vessel=str(proj.get("vessel", VESSEL_LIST[0])),
            location=str(proj.get("location", "")),
            company_logo=str(proj.get("company_logo", "")),
            client_logo=str(proj.get("client_logo", "")),
            default_output_folder=str(proj.get("default_output_folder", "")),
            leap_seconds=int(proj.get("leap_seconds", 18)),
            time_systems=TimeSystemDefaults(
                observed_gnss=str(ts.get("observed_gnss", "UTC")),
                observed_hdg=str(ts.get("observed_hdg", "UTC")),
            ),
            sensors=SensorCatalog(
                gnss_systems=[
                    str(s).strip()
                    for s in sensors.get("gnss_systems", [])
                    if str(s).strip()
                ],
                hdg_systems=[
                    str(s).strip()
                    for s in sensors.get("hdg_systems", [])
                    if str(s).strip()
                ],
            ),
            baselines=baselines,
            tool_settings=tool_settings,
            source_path=resolved,
        )

    @classmethod
    def import_setup_txt(cls, setup_path: Path) -> ProjectConfig:
        """Import mobilization settings from a legacy `*_Setup.txt` note file."""
        lines = (
            Path(setup_path).read_text(encoding="utf-8", errors="replace").splitlines()
        )
        config = cls()

        for raw_line in lines:
            line = raw_line.strip()
            if not line or ":" not in line:
                continue

            baseline_match = _BASELINE_LINE_RE.match(line)
            if baseline_match:
                base_name = baseline_match.group(1).strip()
                num_match = _FLOAT_RE.search(baseline_match.group(2))
                if base_name and num_match:
                    config.baselines.append(
                        BaselineSpec(
                            name=base_name,
                            hdg_adjustment_deg=float(num_match.group(0)),
                        )
                    )
                continue

            key_raw, val_raw = line.rsplit(":", 1)
            key = key_raw.strip().lower()
            val = val_raw.strip()
            if not val:
                continue

            if key == "vessel":
                config.vessel = val
            elif key == "location":
                config.location = val
            elif key in {"client", "client name"}:
                config.client = val
            elif key in {"project", "project name"}:
                config.name = val
            elif key.startswith("leap seconds"):
                num_match = _FLOAT_RE.search(val)
                if num_match:
                    config.leap_seconds = int(float(num_match.group(0)))
            elif key.startswith("observed gnss time system"):
                config.time_systems.observed_gnss = _normalize_time_system(val)
            elif key.startswith("observed hdg time system"):
                config.time_systems.observed_hdg = _normalize_time_system(val)
            elif "gnss name" in key:
                if val not in config.sensors.gnss_systems:
                    config.sensors.gnss_systems.append(val)
            elif "hdg name" in key:
                if val not in config.sensors.hdg_systems:
                    config.sensors.hdg_systems.append(val)

        return config


def _normalize_time_system(raw: str) -> str:
    upper = raw.upper()
    if "GPS" in upper:
        return "GPS"
    return "UTC"


def _toml_escape(text: str) -> str:
    escaped = (
        text.replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("\n", "\\n")
        .replace("\r", "\\r")
        .replace("\t", "\\t")
    )
    return f'"{escaped}"'


def _toml_value(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        return repr(value)
    if isinstance(value, str):
        return _toml_escape(value)
    if isinstance(value, (list, tuple)):
        if not value:
            return "[]"
        inner = ", ".join(_toml_value(item) for item in value)
        return f"[{inner}]"
    return _toml_escape(str(value))
