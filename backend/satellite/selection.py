"""Deterministic selection of temporally separated Sentinel-2 observations."""

from datetime import timedelta
import math

from pydantic import JsonValue

from shared.contracts import (
    SatelliteObservation,
    SatelliteObservationPair,
    SatelliteSearchRequest,
)

from .errors import SatelliteServiceError


def select_observation_pair(
    observations: tuple[SatelliteObservation, ...],
    request: SatelliteSearchRequest,
) -> SatelliteObservationPair:
    required_assets = {"red", "nir"}
    if request.require_cloud_mask:
        required_assets.add("scl")
    rejection_counts = {
        "outside_date_window": 0,
        "missing_required_assets": 0,
        "invalid_required_assets": 0,
        "cloud_cover_unavailable": 0,
        "cloud_cover_above_limit": 0,
        "provider_or_collection_mismatch": 0,
        "below_minimum_temporal_separation": 0,
    }
    eligible = []
    for observation in observations:
        if not request.start_date <= observation.acquired_at <= request.end_date:
            rejection_counts["outside_date_window"] += 1
            continue
        if not required_assets.issubset(observation.assets):
            rejection_counts["missing_required_assets"] += 1
            continue
        if any(
            "tiff" not in observation.assets[band].media_type.lower()
            for band in required_assets
        ):
            rejection_counts["invalid_required_assets"] += 1
            continue
        if observation.cloud_cover_percent is None or not math.isfinite(
            observation.cloud_cover_percent
        ):
            rejection_counts["cloud_cover_unavailable"] += 1
            continue
        if observation.cloud_cover_percent > request.maximum_cloud_cover_percent:
            rejection_counts["cloud_cover_above_limit"] += 1
            continue
        eligible.append(observation)

    candidates: list[tuple[tuple[float, int, str, str], SatelliteObservation, SatelliteObservation]] = []
    minimum_separation = timedelta(days=request.minimum_temporal_separation_days)
    for index, first in enumerate(eligible):
        for second in eligible[index + 1 :]:
            if first.provider != second.provider or first.collection != second.collection:
                rejection_counts["provider_or_collection_mismatch"] += 1
                continue
            earlier, later = sorted((first, second), key=lambda item: (item.acquired_at, item.product_id))
            separation = later.acquired_at - earlier.acquired_at
            if separation < minimum_separation:
                rejection_counts["below_minimum_temporal_separation"] += 1
                continue
            days = separation.days
            cloud_total = float(earlier.cloud_cover_percent or 0) + float(later.cloud_cover_percent or 0)
            score = (
                cloud_total,
                abs(days - 365),
                earlier.product_id,
                later.product_id,
            )
            candidates.append((score, earlier, later))

    if not candidates:
        raise SatelliteServiceError(
            "SATELLITE.OBSERVATION_PAIR_UNAVAILABLE",
            "No pair of matching Sentinel-2 observations meets the cloud and temporal constraints.",
            investigation_id=request.investigation_id,
            details={
                "observations_found": len(observations),
                "eligible_observations": len(eligible),
                "rejected_observations_outside_date_window": rejection_counts[
                    "outside_date_window"
                ],
                "rejected_observations_missing_required_assets": rejection_counts[
                    "missing_required_assets"
                ],
                "rejected_observations_invalid_required_assets": rejection_counts[
                    "invalid_required_assets"
                ],
                "rejected_observations_cloud_cover_unavailable": rejection_counts[
                    "cloud_cover_unavailable"
                ],
                "rejected_observations_cloud_cover_above_limit": rejection_counts[
                    "cloud_cover_above_limit"
                ],
                "rejected_pairs_provider_or_collection_mismatch": rejection_counts[
                    "provider_or_collection_mismatch"
                ],
                "rejected_pairs_below_minimum_temporal_separation": rejection_counts[
                    "below_minimum_temporal_separation"
                ],
                "minimum_separation_days": request.minimum_temporal_separation_days,
                "maximum_cloud_cover_percent": request.maximum_cloud_cover_percent,
            },
        )

    best_score, earlier, later = min(candidates, key=lambda item: item[0])
    combined_cloud, _, _, _ = best_score
    separation_days = (later.acquired_at - earlier.acquired_at).days
    paired_scl_available = "scl" in earlier.assets and "scl" in later.assets
    verified_bands = sorted(required_assets)
    selection_reasons = (
        (
            f"Evaluated {len(observations)} observation(s); {len(eligible)} passed date-window, "
            f"required-asset ({', '.join(verified_bands)}), and scene-cloud "
            f"(<= {request.maximum_cloud_cover_percent:.2f}%) filters."
        ),
        (
            f"Selected {earlier.product_id} ({earlier.acquired_at.date().isoformat()}, "
            f"scene cloud {float(earlier.cloud_cover_percent):.4f}%) and "
            f"{later.product_id} ({later.acquired_at.date().isoformat()}, "
            f"scene cloud {float(later.cloud_cover_percent):.4f}%) from {len(candidates)} candidate pair(s)."
        ),
        (
            f"Selection minimized combined scene-level cloud cover ({combined_cloud:.4f}%), "
            f"then proximity to 365 days ({separation_days} days vs "
            f"{request.minimum_temporal_separation_days}-day minimum), then deterministic product ID order."
        ),
    )
    limitations = [
        (
            "Catalogue eo:cloud_cover measures whole-scene cloud cover, not AOI-level valid-pixel "
            "coverage; usable AOI coverage is verified only after pixel-level masking."
        ),
        (
            "Temporal gaps and seasonal differences between selected dates can produce phenological "
            "or agricultural NDVI changes unrelated to permanent land-cover clearing."
        ),
    ]
    if paired_scl_available:
        limitations.append(
            "Scene Classification Layer (SCL) cloud masking is automated and can miss thin cirrus, "
            "cloud edges, or terrain shadows."
        )
    else:
        limitations.append(
            "Paired Scene Classification Layer (SCL) assets are unavailable for both dates; "
            "automated cloud masking cannot be applied."
        )
    selection_metrics: dict[str, JsonValue] = {
        "observations_evaluated": len(observations),
        "eligible_observations": len(eligible),
        "candidate_pairs": len(candidates),
        "rejected_counts": dict(rejection_counts),
        "combined_scene_cloud_cover_percent": combined_cloud,
        "earlier_scene_cloud_cover_percent": float(earlier.cloud_cover_percent or 0.0),
        "later_scene_cloud_cover_percent": float(later.cloud_cover_percent or 0.0),
        "temporal_separation_days": separation_days,
        "target_separation_days": 365,
        "paired_scl_available": paired_scl_available,
        "required_bands": verified_bands,
        "earlier_available_bands": sorted(earlier.assets),
        "later_available_bands": sorted(later.assets),
        "aoi_valid_pixel_coverage_verified": False,
    }
    return SatelliteObservationPair(
        earlier=earlier,
        later=later,
        temporal_separation_days=separation_days,
        selection_reasons=selection_reasons,
        limitations=tuple(limitations),
        selection_metrics=selection_metrics,
    )
