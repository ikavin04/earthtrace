"""Deterministic raster change metrics for real or synthetic single-band inputs."""

from __future__ import annotations

import argparse
import json
import math
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any


class RasterAnalysisError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(message)


@dataclass(frozen=True)
class RasterGrid:
    values: list[list[float]]
    nodata_mask: list[list[bool]]
    width: int
    height: int
    resolution_x: float
    resolution_y: float
    crs: str | None


def _validate_parameters(threshold: float, data_label: str) -> None:
    if isinstance(threshold, bool) or not isinstance(threshold, (int, float)):
        raise RasterAnalysisError("invalid_threshold", "Threshold must be a finite non-negative number.")
    if not math.isfinite(threshold) or threshold < 0:
        raise RasterAnalysisError("invalid_threshold", "Threshold must be a finite non-negative number.")
    if data_label not in {"raster", "synthetic"}:
        raise RasterAnalysisError("invalid_data_label", "Data label must be 'raster' or 'synthetic'.")


def _analyze_grid(
    baseline: RasterGrid,
    comparison: RasterGrid,
    *,
    threshold: float,
    data_label: str,
) -> dict[str, Any]:
    valid_count = 0
    changed_count = 0
    for row in range(baseline.height):
        for column in range(baseline.width):
            if baseline.nodata_mask[row][column] or comparison.nodata_mask[row][column]:
                continue
            before = baseline.values[row][column]
            after = comparison.values[row][column]
            if not math.isfinite(before) or not math.isfinite(after):
                continue
            valid_count += 1
            if abs(after - before) > threshold:
                changed_count += 1

    if valid_count == 0:
        raise RasterAnalysisError("zero_valid_pixels", "No cells contain valid data in both rasters.")

    return {
        "status": "success",
        "data_label": data_label,
        "validation_scope": (
            "Synthetic test data only; this result does not validate satellite change detection."
            if data_label == "synthetic"
            else "Raster inputs processed; satellite-domain accuracy was not assessed."
        ),
        "method": "absolute_difference_threshold",
        "analysis_parameters": {
            "threshold": float(threshold),
            "comparison": "abs(comparison - baseline) > threshold",
            "nodata_policy": "exclude cells masked as NoData or non-finite in either input",
        },
        "inputs": {
            "dimensions": {"width": baseline.width, "height": baseline.height},
            "resolution": {
                "x": baseline.resolution_x,
                "y": baseline.resolution_y,
                "units": "raster_crs_units_per_pixel",
            },
            "crs": baseline.crs,
        },
        "valid_pixel_count": valid_count,
        "changed_pixel_count": changed_count,
        "percentage_changed": changed_count / valid_count * 100.0,
    }


def analyze_rasters(
    baseline_path: str | Path,
    comparison_path: str | Path,
    *,
    threshold: float = 0.75,
    data_label: str = "raster",
) -> dict[str, Any]:
    """Compare corresponding raster cells using an absolute-difference threshold."""
    _validate_parameters(threshold, data_label)
    import numpy as np
    import rasterio

    baseline_file = Path(baseline_path)
    comparison_file = Path(comparison_path)
    if not baseline_file.is_file() or not comparison_file.is_file():
        raise RasterAnalysisError("input_not_found", "Both input raster paths must refer to existing files.")

    try:
        with rasterio.open(baseline_file) as baseline, rasterio.open(comparison_file) as comparison:
            if baseline.count != 1 or comparison.count != 1:
                raise RasterAnalysisError("invalid_band_count", "Both input rasters must contain exactly one band.")
            if (baseline.width, baseline.height) != (comparison.width, comparison.height):
                raise RasterAnalysisError("dimension_mismatch", "Input raster dimensions must match.")
            if baseline.transform != comparison.transform:
                raise RasterAnalysisError("transform_mismatch", "Input raster geotransforms must match.")
            if baseline.crs != comparison.crs:
                raise RasterAnalysisError("crs_mismatch", "Input raster coordinate reference systems must match.")

            baseline_data = baseline.read(1, masked=True)
            comparison_data = comparison.read(1, masked=True)
            resolution_x = math.hypot(baseline.transform.a, baseline.transform.d)
            resolution_y = math.hypot(baseline.transform.b, baseline.transform.e)
            crs = baseline.crs.to_string() if baseline.crs else None
            baseline_grid = RasterGrid(
                values=np.asarray(baseline_data.data, dtype=np.float64).tolist(),
                nodata_mask=np.ma.getmaskarray(baseline_data).tolist(),
                width=baseline.width,
                height=baseline.height,
                resolution_x=resolution_x,
                resolution_y=resolution_y,
                crs=crs,
            )
            comparison_grid = RasterGrid(
                values=np.asarray(comparison_data.data, dtype=np.float64).tolist(),
                nodata_mask=np.ma.getmaskarray(comparison_data).tolist(),
                width=comparison.width,
                height=comparison.height,
                resolution_x=math.hypot(comparison.transform.a, comparison.transform.d),
                resolution_y=math.hypot(comparison.transform.b, comparison.transform.e),
                crs=comparison.crs.to_string() if comparison.crs else None,
            )
    except RasterAnalysisError:
        raise
    except (OSError, rasterio.errors.RasterioError, ValueError) as exc:
        raise RasterAnalysisError("invalid_raster", f"Could not read a valid single-band raster: {exc}") from exc

    return _analyze_grid(baseline_grid, comparison_grid, threshold=threshold, data_label=data_label)


def create_synthetic_rasters(directory: str | Path) -> tuple[Path, Path]:
    """Create a reproducible 3x3 georeferenced raster pair with one NoData cell."""
    import numpy as np
    import rasterio
    from rasterio.transform import from_origin

    output_directory = Path(directory)
    output_directory.mkdir(parents=True, exist_ok=True)
    baseline_path = output_directory / "baseline.tif"
    comparison_path = output_directory / "comparison.tif"
    nodata = -9999.0
    baseline_values = np.array(
        [[10, 10, 10], [20, 20, nodata], [30, 30, 30]], dtype=np.float32
    )
    comparison_values = np.array(
        [[10, 10.5, 10], [20, 22, nodata], [30, 29, 30]], dtype=np.float32
    )
    profile = {
        "driver": "GTiff",
        "height": 3,
        "width": 3,
        "count": 1,
        "dtype": "float32",
        "crs": "EPSG:32643",
        "transform": from_origin(500000, 4100000, 30, 30),
        "nodata": nodata,
    }
    for path, values in ((baseline_path, baseline_values), (comparison_path, comparison_values)):
        with rasterio.open(path, "w", **profile) as dataset:
            dataset.write(values, 1)
    return baseline_path, comparison_path


def run_synthetic_workload() -> dict[str, Any]:
    threshold = 0.75
    _validate_parameters(threshold, "synthetic")
    nodata = -9999.0
    baseline = RasterGrid(
        values=[[10, 10, 10], [20, 20, nodata], [30, 30, 30]],
        nodata_mask=[[False, False, False], [False, False, True], [False, False, False]],
        width=3,
        height=3,
        resolution_x=30.0,
        resolution_y=30.0,
        crs="EPSG:32643",
    )
    comparison = RasterGrid(
        values=[[10, 10.5, 10], [20, 22, nodata], [30, 29, 30]],
        nodata_mask=[[False, False, False], [False, False, True], [False, False, False]],
        width=3,
        height=3,
        resolution_x=30.0,
        resolution_y=30.0,
        crs="EPSG:32643",
    )
    return _analyze_grid(baseline, comparison, threshold=threshold, data_label="synthetic")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--synthetic", action="store_true", help="Generate and analyze the synthetic raster pair.")
    source.add_argument("--baseline", type=Path, help="Path to the baseline single-band raster.")
    parser.add_argument("--comparison", type=Path, help="Path to the comparison single-band raster.")
    parser.add_argument("--threshold", type=float, default=0.75)
    args = parser.parse_args(argv)

    try:
        if args.synthetic:
            if args.comparison is not None:
                parser.error("--comparison cannot be used with --synthetic.")
            result = run_synthetic_workload()
        else:
            if args.comparison is None:
                parser.error("--comparison is required with --baseline.")
            result = analyze_rasters(args.baseline, args.comparison, threshold=args.threshold)
    except RasterAnalysisError as exc:
        print(json.dumps({"status": "failed", "error": {"code": exc.code, "message": str(exc)}}))
        return 2

    print(json.dumps(result, sort_keys=True, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    sys.exit(main())
