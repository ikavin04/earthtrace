"""Run and validate EarthTrace's synthetic raster workload in a fresh Sandcovery sandbox."""

import argparse
import base64
import json
import shlex
import sys
from pathlib import Path
from typing import Any

from satellite.sandcovery_runner import (
    DEFAULT_SLUG,
    SandcoveryError,
    SandcoveryExecutionService,
)
from shared.contracts.phase5 import SandcoverySpendingPolicy

WORKLOAD_PATH = Path(__file__).with_name("change_detection_workload.py")
EXPECTED_METRICS = {
    "dimensions": {"width": 3, "height": 3},
    "resolution": {"x": 30.0, "y": 30.0, "units": "raster_crs_units_per_pixel"},
    "valid_pixel_count": 8,
    "changed_pixel_count": 2,
    "percentage_changed": 25.0,
    "threshold": 0.75,
}


def build_synthetic_command() -> str:
    source = WORKLOAD_PATH.read_text(encoding="utf-8")
    encoded_source = base64.b64encode(source.encode("utf-8")).decode("ascii")
    inline_program = (
        "import base64; "
        f"exec(compile(base64.b64decode({encoded_source!r}), "
        "'change_detection_workload.py', 'exec'))"
    )
    return f"python3 -c {shlex.quote(inline_program)} --synthetic"


def parse_and_validate_stdout(stdout: str) -> dict[str, Any]:
    try:
        result = json.loads(stdout)
    except json.JSONDecodeError as exc:
        raise SandcoveryError("Sandbox stdout did not contain valid JSON.") from exc
    if not isinstance(result, dict) or result.get("status") != "success":
        raise SandcoveryError("Sandbox workload returned no successful structured result.")
    inputs = result.get("inputs")
    if not isinstance(inputs, dict) or inputs.get("dimensions") != EXPECTED_METRICS["dimensions"]:
        raise SandcoveryError("Sandbox workload returned unexpected raster dimensions.")
    if inputs.get("resolution") != EXPECTED_METRICS["resolution"] or inputs.get("crs") != "EPSG:32643":
        raise SandcoveryError("Sandbox workload returned unexpected raster georeferencing.")
    for field in ("valid_pixel_count", "changed_pixel_count", "percentage_changed"):
        expected = EXPECTED_METRICS[field]
        actual = result.get(field)
        if not isinstance(actual, (int, float)) or isinstance(actual, bool) or actual != expected:
            raise SandcoveryError(f"Sandbox workload returned an invalid {field}.")
    if result.get("data_label") != "synthetic":
        raise SandcoveryError("Sandbox workload did not label its input as synthetic.")
    if result.get("method") != "absolute_difference_threshold":
        raise SandcoveryError("Sandbox workload returned an unexpected analysis method.")
    parameters = result.get("analysis_parameters")
    if (
        not isinstance(parameters, dict)
        or parameters.get("threshold") != EXPECTED_METRICS["threshold"]
        or parameters.get("comparison") != "abs(comparison - baseline) > threshold"
    ):
        raise SandcoveryError("Sandbox workload returned unexpected analysis parameters.")
    scope = result.get("validation_scope")
    if not isinstance(scope, str) or "does not validate satellite change detection" not in scope:
        raise SandcoveryError("Sandbox workload omitted the synthetic-data validation disclaimer.")
    return result


def run_synthetic_workload(service: SandcoveryExecutionService | None = None) -> tuple[dict[str, Any], Any]:
    if service is not None and service.spending_policy != SandcoverySpendingPolicy.FREE_ONLY:
        raise SandcoveryError(
            "Legacy synthetic Sandcovery workload permits only FREE_ONLY spending policy."
        )
    owns_service = service is None
    runner = service or SandcoveryExecutionService(
        slug=DEFAULT_SLUG,
        ttl_seconds=300,
        execution_timeout_seconds=240,
        spending_policy=SandcoverySpendingPolicy.FREE_ONLY,
    )
    try:
        execution = runner.run(build_synthetic_command())
    finally:
        if owns_service:
            runner.close()

    if execution.exit_code != 0:
        raise SandcoveryError(
            f"Sandbox workload failed with exit code {execution.exit_code}: {execution.stderr.strip()}"
        )
    return parse_and_validate_stdout(execution.stdout), execution


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Guarded FREE_ONLY synthetic Sandcovery workload CLI.")
    parser.add_argument(
        "--execute",
        action="store_true",
        help="Explicitly opt in to live FREE_ONLY Sandcovery execution (fails closed without verified free capacity).",
    )
    args = parser.parse_args(argv)
    if not args.execute:
        print(
            "Refusing unguarded Sandcovery workload CLI execution without explicit --execute opt-in; "
            "no /estimates or /sandboxes requests were made.",
            file=sys.stderr,
        )
        return 2

    try:
        result, execution = run_synthetic_workload()
    except Exception as exc:
        print(f"Sandcovery workload failed: {exc}")
        return 1

    print("Sandbox workload stdout:")
    print(json.dumps(result, sort_keys=True, separators=(",", ":")))
    print(
        json.dumps(
            {
                "sandbox_id": execution.sandbox_id,
                "provider": execution.provider,
                "duration_seconds": execution.duration_seconds,
                "exit_code": execution.exit_code,
                "cleanup_status": execution.cleanup_status,
            },
            sort_keys=True,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
