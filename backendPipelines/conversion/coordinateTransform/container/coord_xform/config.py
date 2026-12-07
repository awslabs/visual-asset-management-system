"""Pipeline configuration models."""

from enum import Enum
from pathlib import Path

import yaml
from pydantic import BaseModel, Field


class OnMismatch(str, Enum):
    """Action to take when CRS mismatch is detected."""

    ERROR = "error"
    WARN = "warn"
    SKIP = "skip"


class OutputFormat(str, Enum):
    """Supported output formats."""

    E57 = "e57"
    LAS = "las"
    LAZ = "laz"
    PLY = "ply"


class ColorDepth(str, Enum):
    """Bit depth of the colour values a LAS/LAZ file stores in its 16-bit colour fields (#1406).

    ``AUTO`` reads the whole file: colour is 8-bit when no channel of any point is above 255, else
    16-bit. A very dark 16-bit file (every value at most 255) also reads as 8-bit under ``AUTO``;
    ``SIXTEEN`` fixes it. ``EIGHT`` always treats the values as 8-bit and ``SIXTEEN`` never does.
    """

    AUTO = "auto"
    EIGHT = "8"
    SIXTEEN = "16"

    @classmethod
    def parse(cls, value) -> "ColorDepth":
        """The depth a parameter value names: ``auto``, ``8`` or ``16`` (a number or a string, any
        case). An absent or blank value is ``auto``; anything else raises ``ValueError``."""
        if value is None:
            return cls.AUTO
        if not isinstance(value, bool):
            text = str(value).strip().lower()
            if text == "":
                return cls.AUTO
            for member in cls:
                if text == member.value:
                    return member
        raise ValueError(f"colorDepth must be auto, 8 or 16, but {value!r} was supplied")


class SourceConfig(BaseModel):
    """Source dataset CRS configuration."""

    crs: str = Field(description="EPSG code, WKT, or PROJ string for source CRS")
    scale_factor: float = Field(
        default=1.0, description="Source grid scale factor"
    )


class TargetConfig(BaseModel):
    """Target CRS configuration."""

    crs: str = Field(description="EPSG code, named custom grid, or PROJ string")
    scale_factor: float = Field(
        default=1.0, description="Target grid scale factor"
    )


class TransformConfig(BaseModel):
    """Transformation parameters."""

    apply_scale_correction: bool = Field(
        default=True,
        description="Whether to apply scale factor correction",
    )
    combined_scale_factor: float | None = Field(
        default=None,
        description="Override: apply a single combined scale factor directly",
    )
    chunk_size: int = Field(
        default=1_000_000,
        description=(
            "Points transformed and written at a time. Bounds the transform's peak memory for LAS/LAZ "
            "input; an E57 or PLY input is read a whole scan at a time by its own library, so a scan "
            "stays resident whatever this is set to."
        ),
    )
    parallel_scans: bool = Field(
        default=True,
        description="Process scan positions in parallel",
    )
    color_depth: ColorDepth = Field(
        default=ColorDepth.AUTO,
        description=(
            "Bit depth of a LAS/LAZ file's colour values: auto (read the whole file), 8 (always "
            "8-bit values in the 16-bit fields) or 16 (never). Other formats ignore it."
        ),
    )


class ValidationConfig(BaseModel):
    """CRS validation settings."""

    enforce_source_crs: bool = Field(
        default=True,
        description="Block if detected CRS != configured source CRS",
    )
    on_mismatch: OnMismatch = Field(
        default=OnMismatch.ERROR,
        description="Action on CRS mismatch",
    )


class OutputConfig(BaseModel):
    """Output configuration.

    ``compress_laz`` and a ``LAZ`` entry in ``formats`` control the same property: LAZ is the
    compressed LAS format. The two must agree — ``compress_laz=False`` with ``LAZ`` in ``formats`` is
    refused by ``coord_xform.pipeline.run_pipeline``, which is the single entry both routes into the
    container pass through. Uncompressed output is requested as ``LAS``.
    """

    formats: list[OutputFormat] = Field(
        default=[OutputFormat.E57, OutputFormat.LAZ, OutputFormat.PLY]
    )
    directory: Path = Field(default=Path("./output"))
    naming: str = Field(
        default="{input_stem}_{target_crs}",
        description="Output filename template",
    )
    compress_laz: bool = Field(default=True)


class CustomGrid(BaseModel):
    """Custom coordinate grid definition."""

    name: str = Field(description="Grid identifier (e.g., 'local+sizewell')")
    definition: str = Field(description="PROJ string defining the grid")


class PipelineConfig(BaseModel):
    """Top-level pipeline configuration."""

    name: str = Field(default="coordinate-transform")
    version: str = Field(default="1.0")
    source: SourceConfig
    target: TargetConfig
    transform: TransformConfig = Field(default_factory=TransformConfig)
    validation: ValidationConfig = Field(default_factory=ValidationConfig)
    output: OutputConfig = Field(default_factory=OutputConfig)
    custom_grids: list[CustomGrid] = Field(default_factory=list)

    @classmethod
    def from_yaml(cls, path: Path) -> "PipelineConfig":
        """Load configuration from a YAML file."""
        with open(path) as f:
            data = yaml.safe_load(f)
        pipeline_data = data.get("pipeline", {})
        config_data = {k: v for k, v in data.items() if k != "pipeline"}
        config_data.update(pipeline_data)
        return cls(**config_data)
