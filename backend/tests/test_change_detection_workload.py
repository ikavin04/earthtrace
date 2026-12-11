import json
import tempfile
import unittest
from pathlib import Path

import numpy as np
import rasterio
from rasterio.transform import from_origin

from satellite.change_detection_workload import (
    RasterAnalysisError,
    analyze_rasters,
    create_synthetic_rasters,
    run_synthetic_workload,
)
from satellite.sandcovery_runner import SandcoveryError
from satellite.sandcovery_workload import parse_and_validate_stdout


class ChangeDetectionWorkloadTests(unittest.TestCase):
    def _write_pair(
        self,
        directory: Path,
        baseline_values: np.ndarray,
        comparison_values: np.ndarray,
        *,
        nodata: float = -9999.0,
        comparison_transform=None,
    ) -> tuple[Path, Path]:
        height, width = baseline_values.shape
        profile = {
            "driver": "GTiff",
            "height": height,
            "width": width,
            "count": 1,
            "dtype": "float32",
            "crs": "EPSG:32643",
            "transform": from_origin(500000, 4100000, 30, 30),
            "nodata": nodata,
        }
        baseline_path = directory / "baseline.tif"
        comparison_path = directory / "comparison.tif"
        with rasterio.open(baseline_path, "w", **profile) as dataset:
            dataset.write(baseline_values.astype(np.float32), 1)
        if comparison_transform is not None:
            profile["transform"] = comparison_transform
        with rasterio.open(comparison_path, "w", **profile) as dataset:
            dataset.write(comparison_values.astype(np.float32), 1)
        return baseline_path, comparison_path

    def test_normal_input_and_reproducible_synthetic_workload(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            baseline_path, comparison_path = create_synthetic_rasters(temporary_directory)
            result = analyze_rasters(
                baseline_path,
                comparison_path,
                threshold=0.75,
                data_label="synthetic",
            )
        self.assertEqual(result, run_synthetic_workload())
        self.assertEqual(result["status"], "success")
        self.assertEqual(result["data_label"], "synthetic")
        self.assertEqual(result["inputs"]["dimensions"], {"width": 3, "height": 3})
        self.assertEqual(result["inputs"]["resolution"], {
            "x": 30.0,
            "y": 30.0,
            "units": "raster_crs_units_per_pixel",
        })
        self.assertEqual(result["valid_pixel_count"], 8)
        self.assertEqual(result["changed_pixel_count"], 2)
        self.assertEqual(result["percentage_changed"], 25.0)
        self.assertEqual(result["method"], "absolute_difference_threshold")
        self.assertEqual(result["analysis_parameters"]["threshold"], 0.75)
        self.assertIn("does not validate satellite change detection", result["validation_scope"])

    def test_invalid_input_and_grid_mismatch_are_explicit(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            directory = Path(temporary_directory)
            with self.assertRaisesRegex(RasterAnalysisError, "existing files") as missing:
                analyze_rasters(directory / "missing.tif", directory / "also-missing.tif")
            self.assertEqual(missing.exception.code, "input_not_found")

            baseline = np.ones((2, 2), dtype=np.float32)
            comparison = np.ones((2, 2), dtype=np.float32)
            shifted_transform = from_origin(500030, 4100000, 30, 30)
            baseline_path, comparison_path = self._write_pair(
                directory,
                baseline,
                comparison,
                comparison_transform=shifted_transform,
            )
            with self.assertRaisesRegex(RasterAnalysisError, "geotransforms must match") as mismatch:
                analyze_rasters(baseline_path, comparison_path)
            self.assertEqual(mismatch.exception.code, "transform_mismatch")

            with self.assertRaisesRegex(RasterAnalysisError, "finite non-negative") as invalid_threshold:
                analyze_rasters(baseline_path, comparison_path, threshold=-1)
            self.assertEqual(invalid_threshold.exception.code, "invalid_threshold")

    def test_nodata_in_either_raster_is_excluded(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            nodata = -9999.0
            baseline_values = np.array([[1, nodata], [3, 4]], dtype=np.float32)
            comparison_values = np.array([[2, 20], [3, nodata]], dtype=np.float32)
            baseline_path, comparison_path = self._write_pair(
                Path(temporary_directory), baseline_values, comparison_values, nodata=nodata
            )
            result = analyze_rasters(baseline_path, comparison_path, threshold=0.5)

        self.assertEqual(result["valid_pixel_count"], 2)
        self.assertEqual(result["changed_pixel_count"], 1)
        self.assertEqual(result["percentage_changed"], 50.0)

    def test_zero_valid_pixels_has_explicit_failure_state(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            nodata = -9999.0
            values = np.full((2, 2), nodata, dtype=np.float32)
            baseline_path, comparison_path = self._write_pair(
                Path(temporary_directory), values, values, nodata=nodata
            )
            with self.assertRaisesRegex(RasterAnalysisError, "No cells contain valid data") as failure:
                analyze_rasters(baseline_path, comparison_path)

        self.assertEqual(failure.exception.code, "zero_valid_pixels")

    def test_sandbox_stdout_json_is_validated(self) -> None:
        output = run_synthetic_workload()
        result = parse_and_validate_stdout(json.dumps(output))
        self.assertEqual(result["changed_pixel_count"], 2)

        with self.assertRaisesRegex(SandcoveryError, "invalid changed_pixel_count"):
            altered = dict(output, changed_pixel_count=3)
            parse_and_validate_stdout(json.dumps(altered))
        with self.assertRaisesRegex(SandcoveryError, "unexpected analysis parameters"):
            altered = dict(output, analysis_parameters=dict(output["analysis_parameters"], threshold=1))
            parse_and_validate_stdout(json.dumps(altered))


if __name__ == "__main__":
    unittest.main()
