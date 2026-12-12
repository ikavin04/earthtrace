"""Pure Python 3.9+ standard-library EarthTrace evidence-manifest verification workload.

Designed for both local deterministic reference execution and isolated remote execution
inside Sandcovery EC2 microVMs (which ship Python 3.9 without NumPy or Rasterio).
This module performs deterministic manifest threshold verification, NOT satellite raster
processing.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
from pathlib import Path
import platform
import re
import sys
from typing import Any


_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")


class ManifestWorkloadError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(message)


def canonical_json_bytes(payload: Any) -> bytes:
    return json.dumps(
        payload,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
        allow_nan=False,
    ).encode("utf-8")


def evaluate_manifest_bytes(raw_manifest: bytes) -> tuple[dict[str, Any], bytes]:
    """Validate canonical manifest JSON bytes and return (envelope, canonical_output_bytes)."""
    try:
        manifest = json.loads(raw_manifest.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ManifestWorkloadError("invalid_json", "Workload manifest is not valid UTF-8 JSON.") from exc

    if not isinstance(manifest, dict):
        raise ManifestWorkloadError("invalid_schema", "Manifest root must be a JSON object.")

    version = manifest.get("manifest_version")
    if version != "1.0":
        raise ManifestWorkloadError("unsupported_version", "manifest_version must equal '1.0'.")

    run_id = manifest.get("run_id")
    investigation_id = manifest.get("investigation_id")
    if not isinstance(run_id, str) or not run_id.strip():
        raise ManifestWorkloadError("invalid_schema", "run_id must be a non-empty string.")
    if not isinstance(investigation_id, str) or not investigation_id.strip():
        raise ManifestWorkloadError("invalid_schema", "investigation_id must be a non-empty string.")

    designation = manifest.get("data_designation")
    if designation not in {"SYNTHETIC", "REAL"}:
        raise ManifestWorkloadError("invalid_designation", "data_designation must be SYNTHETIC or REAL.")

    threshold = manifest.get("threshold")
    if isinstance(threshold, bool) or not isinstance(threshold, (int, float)):
        raise ManifestWorkloadError("invalid_threshold", "threshold must be a finite number in [0, 2].")
    if not math.isfinite(threshold) or threshold < 0.0 or threshold > 2.0:
        raise ManifestWorkloadError("invalid_threshold", "threshold must be finite and in [0, 2].")

    items = manifest.get("items")
    if not isinstance(items, list) or len(items) == 0 or len(items) > 500:
        raise ManifestWorkloadError("invalid_items", "items must be a list containing 1..500 entries.")

    valid_count = 0
    flagged_count = 0
    valid_metrics: list[float] = []
    item_digests: list[str] = []

    for index, entry in enumerate(items):
        if not isinstance(entry, dict):
            raise ManifestWorkloadError("invalid_item", f"items[{index}] must be an object.")
        item_id = entry.get("item_id")
        evidence_type = entry.get("evidence_type")
        sha256_val = entry.get("sha256")
        byte_size = entry.get("byte_size")
        metric = entry.get("metric_value")
        valid_flag = entry.get("valid", True)

        if not isinstance(item_id, str) or not item_id.strip():
            raise ManifestWorkloadError("invalid_item", f"items[{index}].item_id must be non-empty.")
        if not isinstance(evidence_type, str) or not evidence_type.strip():
            raise ManifestWorkloadError("invalid_item", f"items[{index}].evidence_type must be non-empty.")
        if not isinstance(sha256_val, str) or not _SHA256_RE.match(sha256_val):
            raise ManifestWorkloadError("invalid_item", f"items[{index}].sha256 must be a 64-hex digest.")
        if isinstance(byte_size, bool) or not isinstance(byte_size, int) or byte_size <= 0:
            raise ManifestWorkloadError("invalid_item", f"items[{index}].byte_size must be positive int.")
        if isinstance(metric, bool) or not isinstance(metric, (int, float)) or not math.isfinite(metric):
            raise ManifestWorkloadError("invalid_item", f"items[{index}].metric_value must be finite.")
        if not isinstance(valid_flag, bool):
            raise ManifestWorkloadError("invalid_item", f"items[{index}].valid must be boolean.")

        item_digests.append(f"{item_id}:{sha256_val}")
        if valid_flag:
            valid_count += 1
            metric_float = float(metric)
            valid_metrics.append(metric_float)
            if metric_float >= float(threshold):
                flagged_count += 1

    if valid_count == 0:
        raise ManifestWorkloadError("zero_valid_items", "Manifest contains zero valid items to evaluate.")

    sum_metric = round(sum(valid_metrics), 10)
    mean_metric = round(sum(valid_metrics) / valid_count, 10)
    max_metric = round(max(valid_metrics), 10)
    flagged_ratio = round(flagged_count / valid_count, 10)

    joined_digests = "|".join(sorted(item_digests)).encode("utf-8")
    item_hash_digest = hashlib.sha256(joined_digests).hexdigest()
    input_sha256 = hashlib.sha256(raw_manifest).hexdigest()

    canonical_result = {
        "manifest_version": "1.0",
        "run_id": run_id,
        "investigation_id": investigation_id,
        "data_designation": designation,
        "method": "STDLIB_MANIFEST_THRESHOLD_VERIFICATION",
        "is_geospatial_raster_analysis": False,
        "canonical_input_sha256": input_sha256,
        "threshold": float(threshold),
        "total_items": len(items),
        "valid_items": valid_count,
        "flagged_items": flagged_count,
        "flagged_ratio": flagged_ratio,
        "sum_metric": sum_metric,
        "mean_metric": mean_metric,
        "max_metric": max_metric,
        "item_hash_digest": item_hash_digest,
    }
    output_bytes = canonical_json_bytes(canonical_result)
    output_sha256 = hashlib.sha256(output_bytes).hexdigest()

    envelope = {
        "status": "success",
        "input_sha256": input_sha256,
        "output_sha256": output_sha256,
        "runtime_version": sys.version.split()[0],
        "platform": platform.platform(),
        "result": canonical_result,
    }
    return envelope, output_bytes


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, required=True, help="Path to manifest JSON input.")
    parser.add_argument("--output", type=Path, required=True, help="Path to write canonical output JSON.")
    args = parser.parse_args(argv)

    try:
        raw = args.input.read_bytes()
        envelope, output_bytes = evaluate_manifest_bytes(raw)
        args.output.write_bytes(output_bytes)
    except ManifestWorkloadError as exc:
        print(json.dumps({"status": "failed", "error": {"code": exc.code, "message": str(exc)}}))
        return 2
    except OSError as exc:
        print(json.dumps({"status": "failed", "error": {"code": "io_error", "message": str(exc)}}))
        return 2

    print(json.dumps(envelope, sort_keys=True, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
