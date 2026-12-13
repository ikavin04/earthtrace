"""Authoritative backend data provenance resolution and multi-layer source authenticity verification."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime, timezone
from enum import Enum
import hashlib
import ipaddress
from pathlib import Path
import re
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict

from shared.contracts import DataDesignation, EvidenceRecord, EvidenceType

TRUSTED_PROVIDER_NAME = "Earth Search by Element84"
TRUSTED_STAC_ENDPOINT = "https://earth-search.aws.element84.com/v1/search"
TRUSTED_COLLECTION = "sentinel-2-l2a"
TRUSTED_ASSET_HOST = "sentinel-cogs.s3.us-west-2.amazonaws.com"
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")


class AuthoritativeProvenanceStatus(str, Enum):
    REAL = "REAL"
    SYNTHETIC = "SYNTHETIC"
    CONFLICTING = "CONFLICTING"
    UNKNOWN = "UNKNOWN"
    UNAVAILABLE = "UNAVAILABLE"


class AuthoritativeProvenanceSummary(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    status: AuthoritativeProvenanceStatus
    reason: str
    url_safety_verified: bool = False
    provider_identity_verified: bool = False
    metadata_consistency_verified: bool = False
    asset_retrieval_verified: bool = False
    sha256_integrity_verified: bool = False
    cryptographic_signature_verified: bool = False
    verified_source_urls: tuple[str, ...] = ()
    acquisition_dates: tuple[str, ...] = ()
    conflict_details: tuple[str, ...] = ()


def is_verified_external_https_url(url: object | None) -> bool:
    """URL safety validation only: checks public HTTPS syntax & blocks local/private/SSRF targets.

    A passing URL safety check alone is NEVER sufficient for REAL provenance.
    """
    if url is None:
        return False
    url_str = str(url).strip()
    if not url_str:
        return False
    try:
        parsed = urlsplit(url_str)
    except ValueError:
        return False
    if parsed.scheme.lower() != "https" or not parsed.hostname:
        return False
    if parsed.username or parsed.password:
        return False
    host = parsed.hostname.lower().rstrip(".")
    if (
        not host
        or host == "localhost"
        or host.endswith(".localhost")
        or host.endswith(".local")
        or host.endswith(".internal")
        or host.endswith(".arpa")
    ):
        return False
    try:
        ip = ipaddress.ip_address(host)
        if not ip.is_global or ip.is_multicast or ip.is_reserved or ip.is_loopback or ip.is_link_local or ip.is_private:
            return False
        return True
    except ValueError:
        return "." in host


def is_trusted_provider_asset_url(url: object | None) -> bool:
    """Provider endpoint validation for public Earth Search Sentinel-2 COG assets."""
    if not is_verified_external_https_url(url):
        return False
    parsed = urlsplit(str(url).strip())
    return (
        parsed.scheme.lower() == "https"
        and (parsed.hostname or "").lower() == TRUSTED_ASSET_HOST
        and not parsed.query
        and not parsed.fragment
        and bool(parsed.path.strip("/"))
    )


def _parse_iso_utc(value: object) -> datetime | None:
    if isinstance(value, datetime):
        dt = value
    elif isinstance(value, str) and value.strip():
        try:
            dt = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
        except ValueError:
            return None
    else:
        return None
    if dt.tzinfo is None or dt.utcoffset() is None:
        return None
    return dt.astimezone(timezone.utc)


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def build_observation_provenance_payload(
    observation: object,
    retrieved_assets: Sequence[object],
    *,
    data_designation: DataDesignation,
    stac_endpoint: str | None = None,
) -> dict[str, object]:
    """Build structured STAC item consistency & retrieved-asset provenance metadata for OBS records."""
    catalogue_item = getattr(observation, "catalogue_item", {}) or {}
    props = catalogue_item.get("properties") if isinstance(catalogue_item, dict) else {}
    raw_assets = catalogue_item.get("assets") if isinstance(catalogue_item, dict) else {}

    stac_asset_hrefs: dict[str, str] = {}
    if isinstance(raw_assets, dict):
        for band in ("red", "nir", "scl", "blue", "green"):
            entry = raw_assets.get(band)
            if isinstance(entry, dict) and isinstance(entry.get("href"), str):
                stac_asset_hrefs[band] = entry["href"]

    resolved_endpoint = stac_endpoint
    if resolved_endpoint is None and getattr(observation, "provider", None) == TRUSTED_PROVIDER_NAME:
        resolved_endpoint = TRUSTED_STAC_ENDPOINT

    obs_assets_map = getattr(observation, "assets", {}) or {}
    asset_records = []
    for asset in retrieved_assets:
        band = str(getattr(asset, "band"))
        obs_asset = obs_assets_map.get(band)
        href = str(obs_asset.href) if obs_asset is not None else ""
        retrieved_at = getattr(asset, "retrieved_at")
        asset_records.append(
            {
                "band": band,
                "asset_href": href,
                "sha256": str(getattr(asset, "sha256")),
                "byte_size": int(getattr(asset, "byte_size")),
                "path": str(getattr(asset, "path")),
                "retrieved_at": retrieved_at.isoformat() if isinstance(retrieved_at, datetime) else str(retrieved_at),
            }
        )

    return {
        "data_designation": data_designation.value,
        "stac_endpoint": resolved_endpoint,
        "stac_item_id": catalogue_item.get("id") if isinstance(catalogue_item, dict) else None,
        "stac_collection": catalogue_item.get("collection") if isinstance(catalogue_item, dict) else None,
        "stac_datetime": props.get("datetime") if isinstance(props, dict) else None,
        "stac_asset_hrefs": stac_asset_hrefs,
        "retrieved_assets": asset_records,
    }


def validate_real_observation_authenticity(
    observation: object,
    retrieved_assets: Sequence[object],
    *,
    stac_endpoint: str = TRUSTED_STAC_ENDPOINT,
) -> tuple[bool, str]:
    """Validate provider identity, STAC item consistency, asset origin, and retrieved file hashes before recording REAL."""
    provider = getattr(observation, "provider", None)
    collection = getattr(observation, "collection", None)
    product_id = getattr(observation, "product_id", None)
    acquired_at = _parse_iso_utc(getattr(observation, "acquired_at", None))
    catalogue_item = getattr(observation, "catalogue_item", None)
    obs_assets_map = getattr(observation, "assets", {}) or {}

    if provider != TRUSTED_PROVIDER_NAME or collection != TRUSTED_COLLECTION:
        return False, f"Unrecognized satellite provider or collection ({provider}/{collection}) for REAL provenance."
    if stac_endpoint != TRUSTED_STAC_ENDPOINT:
        return False, "Untrusted STAC endpoint for REAL provenance."
    if not isinstance(catalogue_item, dict) or catalogue_item.get("type") != "Feature":
        return False, "Missing retrieved STAC Feature catalogue_item metadata."
    if catalogue_item.get("id") != product_id or not isinstance(product_id, str) or not product_id.strip():
        return False, "Retrieved STAC item identifier does not match observation product_id."
    if catalogue_item.get("collection") != collection:
        return False, "Retrieved STAC item collection does not match observation collection."

    props = catalogue_item.get("properties")
    stac_dt = _parse_iso_utc(props.get("datetime") if isinstance(props, dict) else None)
    if acquired_at is None or stac_dt is None or stac_dt != acquired_at:
        return False, "STAC item acquisition timestamp is missing or inconsistent with observation timestamp."

    raw_assets = catalogue_item.get("assets")
    if not isinstance(raw_assets, dict) or not {"red", "nir"}.issubset(obs_assets_map.keys()):
        return False, "STAC item assets are incomplete for required Sentinel-2 bands."

    retrieved_by_band = {str(getattr(a, "band")): a for a in retrieved_assets}
    if not {"red", "nir"}.issubset(retrieved_by_band.keys()):
        return False, "Actual asset retrieval for required red and nir bands was not recorded."

    for band, asset_obj in retrieved_by_band.items():
        obs_asset = obs_assets_map.get(band)
        stac_asset = raw_assets.get(band)
        if obs_asset is None or not isinstance(stac_asset, dict):
            return False, f"Retrieved band '{band}' is not present in retrieved STAC item assets."
        expected_href = str(obs_asset.href)
        if stac_asset.get("href") != expected_href:
            return False, f"Asset URL for band '{band}' does not originate from the retrieved STAC item."
        if not is_trusted_provider_asset_url(expected_href):
            return False, f"Asset URL for band '{band}' is not hosted on trusted Sentinel-2 COG host."
        sha = getattr(asset_obj, "sha256", "")
        byte_size = getattr(asset_obj, "byte_size", 0)
        path_val = Path(str(getattr(asset_obj, "path", "")))
        if not isinstance(sha, str) or not _SHA256_RE.match(sha) or not isinstance(byte_size, int) or byte_size <= 0:
            return False, f"Retrieved asset '{band}' lacks valid SHA-256 digest or positive byte size."
        if path_val.is_file() and _sha256_file(path_val) != sha:
            return False, f"On-disk asset '{band}' SHA-256 digest mismatch."

    return True, "Verified provider identity, STAC consistency, asset origin, and SHA-256 retrieval integrity."


def _extract_designation(record: EvidenceRecord) -> DataDesignation | None:
    sr = record.structured_result or {}
    mp = record.method_and_parameters or {}
    candidates = [sr.get("data_designation"), mp.get("data_designation")]
    wp = mp.get("workload_provenance")
    if isinstance(wp, dict):
        wk = wp.get("workload")
        if isinstance(wk, dict):
            candidates.append(wk.get("data_designation"))
    for raw in candidates:
        if isinstance(raw, str):
            upper = raw.strip().upper()
            if upper == DataDesignation.REAL.value:
                return DataDesignation.REAL
            if upper == DataDesignation.SYNTHETIC.value:
                return DataDesignation.SYNTHETIC
    return None


def _evaluate_obs_authenticity(obs: EvidenceRecord) -> tuple[bool, bool, bool, bool, bool, set[str], list[str], list[str]]:
    """Evaluate (url_safe, provider_ok, metadata_ok, retrieval_ok, sha256_ok, hashes, conflicts, unknown_reasons)."""
    sr = obs.structured_result or {}
    mp = obs.method_and_parameters or {}
    stac_prov = sr.get("stac_provenance") if isinstance(sr.get("stac_provenance"), dict) else mp.get("stac_provenance")

    url_safe = is_verified_external_https_url(obs.provenance.source_url)
    provider = sr.get("provider") or obs.provenance.source
    collection = sr.get("collection") or mp.get("collection")
    product_id = sr.get("product_id")
    acq_obs = _parse_iso_utc(obs.provenance.relevant_observation_date)
    acq_sr = _parse_iso_utc(sr.get("acquired_at"))

    conflicts: list[str] = []
    unknowns: list[str] = []

    if provider != TRUSTED_PROVIDER_NAME or collection != TRUSTED_COLLECTION:
        unknowns.append(f"Observation {obs.evidence_id}: unrecognized provider/collection ({provider}/{collection}).")
        return url_safe, False, False, False, False, set(), conflicts, unknowns

    if not is_trusted_provider_asset_url(obs.provenance.source_url):
        unknowns.append(f"Observation {obs.evidence_id}: source_url is not a trusted {TRUSTED_ASSET_HOST} HTTPS asset URL.")
        return url_safe, False, False, False, False, set(), conflicts, unknowns

    if not isinstance(stac_prov, dict):
        unknowns.append(f"Observation {obs.evidence_id}: missing STAC provenance metadata (stac_provenance).")
        return url_safe, True, False, False, False, set(), conflicts, unknowns

    if stac_prov.get("stac_endpoint") != TRUSTED_STAC_ENDPOINT:
        unknowns.append(f"Observation {obs.evidence_id}: untrusted or missing STAC endpoint.")
        return url_safe, False, False, False, False, set(), conflicts, unknowns

    provider_ok = True
    stac_item_id = stac_prov.get("stac_item_id")
    stac_collection = stac_prov.get("stac_collection")
    stac_dt = _parse_iso_utc(stac_prov.get("stac_datetime"))
    stac_hrefs = stac_prov.get("stac_asset_hrefs")

    if not isinstance(product_id, str) or not product_id.strip():
        unknowns.append(f"Observation {obs.evidence_id}: missing product_id.")
    if not isinstance(stac_item_id, str) or not stac_item_id.strip():
        unknowns.append(f"Observation {obs.evidence_id}: missing STAC item identifier.")
    elif isinstance(product_id, str) and stac_item_id != product_id:
        conflicts.append(
            f"Observation {obs.evidence_id}: product_id '{product_id}' does not match STAC item ID '{stac_item_id}'."
        )

    if stac_collection != TRUSTED_COLLECTION:
        conflicts.append(f"Observation {obs.evidence_id}: STAC collection mismatch ({stac_collection}).")

    if acq_obs is None or stac_dt is None:
        unknowns.append(f"Observation {obs.evidence_id}: missing acquisition timestamp or STAC properties.datetime.")
    else:
        if acq_obs != stac_dt:
            conflicts.append(
                f"Observation {obs.evidence_id}: observation timestamp disagrees with STAC metadata timestamp."
            )
        if acq_sr is not None and acq_sr != acq_obs:
            conflicts.append(
                f"Observation {obs.evidence_id}: structured acquired_at disagrees with provenance relevant_observation_date."
            )

    if not isinstance(stac_hrefs, dict) or not {"red", "nir"}.issubset(stac_hrefs.keys()):
        unknowns.append(f"Observation {obs.evidence_id}: missing required STAC item asset references.")
    else:
        red_href = stac_hrefs.get("red")
        if str(obs.provenance.source_url) != str(red_href):
            conflicts.append(
                f"Observation {obs.evidence_id}: provenance source_url does not match STAC item red asset href."
            )
        for band, href in stac_hrefs.items():
            if not is_trusted_provider_asset_url(href):
                conflicts.append(
                    f"Observation {obs.evidence_id}: STAC asset '{band}' href is outside trusted {TRUSTED_ASSET_HOST}."
                )

    metadata_ok = not conflicts and not unknowns

    retrieved_assets = sr.get("retrieved_assets") if isinstance(sr.get("retrieved_assets"), list) else mp.get("retrieved_assets")
    hashes: set[str] = set()
    retrieval_ok = False
    sha_ok = False
    if not isinstance(retrieved_assets, list) or not retrieved_assets:
        unknowns.append(f"Observation {obs.evidence_id}: no recorded retrieved assets.")
    else:
        bands_seen: set[str] = set()
        hash_valid_all = True
        for entry in retrieved_assets:
            if not isinstance(entry, dict):
                hash_valid_all = False
                continue
            band = entry.get("band")
            sha = entry.get("sha256")
            bsize = entry.get("byte_size")
            href = entry.get("asset_href")
            path_str = entry.get("path")
            if not isinstance(band, str) or not isinstance(sha, str) or not _SHA256_RE.match(sha):
                hash_valid_all = False
                continue
            if isinstance(bsize, bool) or not isinstance(bsize, int) or bsize <= 0:
                hash_valid_all = False
                continue
            if isinstance(stac_hrefs, dict) and band in stac_hrefs and href != stac_hrefs[band]:
                conflicts.append(
                    f"Observation {obs.evidence_id}: retrieved asset '{band}' href disagrees with STAC item asset."
                )
                hash_valid_all = False
                continue
            if isinstance(path_str, str) and path_str:
                p = Path(path_str)
                if p.is_file() and _sha256_file(p) != sha:
                    conflicts.append(
                        f"Observation {obs.evidence_id}: on-disk asset '{band}' SHA-256 mismatch (bytes modified)."
                    )
                    hash_valid_all = False
                    continue
            bands_seen.add(band)
            hashes.add(sha)

        if {"red", "nir"}.issubset(bands_seen) and hash_valid_all and not conflicts:
            retrieval_ok = True
            sha_ok = True
        elif not conflicts:
            unknowns.append(f"Observation {obs.evidence_id}: incomplete retrieved band set or invalid asset hashes.")

    return url_safe, provider_ok, metadata_ok, retrieval_ok, sha_ok, hashes, conflicts, unknowns


def _is_wellknown_availability_obs(obs: EvidenceRecord) -> bool:
    """Return True strictly for Wellknown registry availability OBS records (non-satellite imagery)."""
    if obs.provenance.source != "Wellknown Network Availability Index":
        return False
    source_url = str(obs.provenance.source_url or "").strip()
    try:
        parsed = urlsplit(source_url)
    except ValueError:
        return False
    path_parts = [p for p in parsed.path.split("/") if p]
    if (
        parsed.scheme.lower() != "https"
        or (parsed.hostname or "").lower() != "wellknown.network"
        or parsed.port is not None
        or parsed.username
        or parsed.password
        or parsed.query
        or parsed.fragment
        or ".." in path_parts
        or len(path_parts) != 5
        or path_parts[:3] != ["api", "v1", "agents"]
        or path_parts[4] != "status"
        or not path_parts[3]
    ):
        return False

    sr = obs.structured_result or {}
    mp = obs.method_and_parameters or {}
    if not all(isinstance(sr.get(k), dict) for k in ("declared", "derived", "observed")):
        return False
    satellite_keys = (
        "data_designation",
        "product_id",
        "collection",
        "stac_provenance",
        "retrieved_assets",
        "acquired_at",
        "sensor_type",
        "provider",
    )
    return not any(k in sr or k in mp for k in satellite_keys)


def resolve_investigation_provenance(
    records: Sequence[EvidenceRecord],
) -> AuthoritativeProvenanceSummary:
    """Resolve authoritative data designation strictly from persisted backend evidence chain."""
    obs_records = [
        r
        for r in records
        if r.evidence_type == EvidenceType.OBS and not _is_wellknown_availability_obs(r)
    ]
    calc_records = [r for r in records if r.evidence_type == EvidenceType.CALC]
    obs_by_id = {r.evidence_id: r for r in obs_records}

    if not obs_records and not calc_records:
        tool_designations: set[DataDesignation] = set()
        for rec in records:
            if rec.evidence_type == EvidenceType.TOOL and (
                "sandbox_id" in (rec.structured_result or {})
                or "workload_id" in (rec.structured_result or {})
            ):
                des = _extract_designation(rec)
                if des is not None:
                    tool_designations.add(des)
        if tool_designations == {DataDesignation.SYNTHETIC}:
            return AuthoritativeProvenanceSummary(
                status=AuthoritativeProvenanceStatus.SYNTHETIC,
                reason="Explicitly marked SYNTHETIC remote workload evidence (no satellite raster imagery persisted).",
            )
        if len(tool_designations) > 1:
            return AuthoritativeProvenanceSummary(
                status=AuthoritativeProvenanceStatus.CONFLICTING,
                reason="Conflicting data designations detected across persisted workload records.",
                conflict_details=("Workload records contain both REAL and SYNTHETIC designations.",),
            )
        return AuthoritativeProvenanceSummary(
            status=AuthoritativeProvenanceStatus.UNAVAILABLE,
            reason="No satellite observation or calculation evidence has been persisted yet.",
        )

    saw_synthetic = False
    real_obs_hashes: dict[object, set[str]] = {}
    authentic_real_obs_ids: set[object] = set()
    conflict_details: list[str] = []
    unknown_reasons: list[str] = []
    verified_urls: list[str] = []
    acquisition_dates: list[str] = []

    agg_url_safe = False
    agg_provider_ok = False
    agg_metadata_ok = False
    agg_retrieval_ok = False
    agg_sha_ok = False

    for obs in obs_records:
        des = _extract_designation(obs)
        obs_date = obs.provenance.relevant_observation_date
        if obs_date is not None:
            acquisition_dates.append(obs_date.isoformat())
        elif isinstance((obs.structured_result or {}).get("acquired_at"), str):
            acquisition_dates.append(str(obs.structured_result["acquired_at"]))

        if des == DataDesignation.SYNTHETIC:
            saw_synthetic = True
            continue
        if des == DataDesignation.REAL:
            url_ok, prov_ok, meta_ok, ret_ok, sha_ok, hashes, c_list, u_list = _evaluate_obs_authenticity(obs)
            agg_url_safe = agg_url_safe or url_ok
            agg_provider_ok = agg_provider_ok or prov_ok
            agg_metadata_ok = agg_metadata_ok or meta_ok
            agg_retrieval_ok = agg_retrieval_ok or ret_ok
            agg_sha_ok = agg_sha_ok or sha_ok
            conflict_details.extend(c_list)
            unknown_reasons.extend(u_list)
            if prov_ok and meta_ok and ret_ok and sha_ok and not c_list and not u_list:
                authentic_real_obs_ids.add(obs.evidence_id)
                real_obs_hashes[obs.evidence_id] = hashes
                if obs.provenance.source_url is not None:
                    verified_urls.append(str(obs.provenance.source_url))
        else:
            unknown_reasons.append(f"Observation {obs.evidence_id}: missing explicit data designation.")

    verified_real_calc = False
    for calc in calc_records:
        des = _extract_designation(calc)
        sr = calc.structured_result or {}
        acq = sr.get("acquisition_dates")
        if isinstance(acq, list):
            for item in acq:
                if isinstance(item, str) and item not in acquisition_dates:
                    acquisition_dates.append(item)

        linked_obs_ids = [
            rel.related_evidence_id
            for rel in calc.relationships
            if rel.related_evidence_id in obs_by_id
        ] or [eid for eid in calc.related_evidence_ids if eid in obs_by_id]
        linked_obs = [obs_by_id[eid] for eid in linked_obs_ids]

        if des == DataDesignation.SYNTHETIC:
            saw_synthetic = True
            continue
        if des == DataDesignation.REAL:
            if len(linked_obs) < 2:
                unknown_reasons.append(
                    f"Calculation {calc.evidence_id}: lacks two linked DERIVED_FROM observation records."
                )
                continue
            if any(_extract_designation(o) == DataDesignation.SYNTHETIC for o in linked_obs):
                conflict_details.append(
                    f"Calculation {calc.evidence_id} declares REAL while linked observation provenance is SYNTHETIC."
                )
                continue
            if not all(o.evidence_id in authentic_real_obs_ids for o in linked_obs):
                unknown_reasons.append(
                    f"Calculation {calc.evidence_id}: linked observation provenance could not be verified as authentic REAL."
                )
                continue

            # Verify CALC metadata & SHA-256 input hashes match linked authentic OBS assets
            calc_prod_ids = tuple(sr.get("product_ids") or ())
            obs_prod_ids = tuple(str((o.structured_result or {}).get("product_id")) for o in linked_obs)
            if set(calc_prod_ids) != set(obs_prod_ids):
                conflict_details.append(
                    f"Calculation {calc.evidence_id} product_ids disagree with linked observation product IDs."
                )
                continue

            input_hashes = set(str(h) for h in (sr.get("input_sha256") or []))
            expected_obs_hashes: set[str] = set()
            for o in linked_obs:
                expected_obs_hashes.update(real_obs_hashes.get(o.evidence_id, set()))
            out_sha = sr.get("output_sha256")
            if not expected_obs_hashes or not expected_obs_hashes.issubset(input_hashes):
                conflict_details.append(
                    f"Calculation {calc.evidence_id} input_sha256 digests do not match linked observation retrieved asset hashes."
                )
                continue
            if not isinstance(out_sha, str) or not _SHA256_RE.match(out_sha):
                unknown_reasons.append(f"Calculation {calc.evidence_id} lacks valid output_sha256 digest.")
                continue
            verified_real_calc = True
        else:
            unknown_reasons.append(f"Calculation {calc.evidence_id}: missing explicit data designation.")

    if saw_synthetic and (authentic_real_obs_ids or verified_real_calc or any(_extract_designation(r) == DataDesignation.REAL for r in (*obs_records, *calc_records))):
        conflict_details.append("Satellite evidence records mix REAL and SYNTHETIC designations.")

    if conflict_details:
        return AuthoritativeProvenanceSummary(
            status=AuthoritativeProvenanceStatus.CONFLICTING,
            reason=conflict_details[0],
            url_safety_verified=agg_url_safe,
            provider_identity_verified=agg_provider_ok,
            metadata_consistency_verified=False,
            asset_retrieval_verified=agg_retrieval_ok,
            sha256_integrity_verified=False,
            cryptographic_signature_verified=False,
            verified_source_urls=tuple(dict.fromkeys(verified_urls)),
            acquisition_dates=tuple(dict.fromkeys(acquisition_dates)),
            conflict_details=tuple(dict.fromkeys(conflict_details)),
        )

    if unknown_reasons and not saw_synthetic:
        return AuthoritativeProvenanceSummary(
            status=AuthoritativeProvenanceStatus.UNKNOWN,
            reason=unknown_reasons[0],
            url_safety_verified=agg_url_safe,
            provider_identity_verified=agg_provider_ok,
            metadata_consistency_verified=agg_metadata_ok,
            asset_retrieval_verified=agg_retrieval_ok,
            sha256_integrity_verified=agg_sha_ok,
            cryptographic_signature_verified=False,
            verified_source_urls=tuple(dict.fromkeys(verified_urls)),
            acquisition_dates=tuple(dict.fromkeys(acquisition_dates)),
        )

    if (authentic_real_obs_ids and (verified_real_calc or not calc_records)) and not saw_synthetic and not unknown_reasons:
        return AuthoritativeProvenanceSummary(
            status=AuthoritativeProvenanceStatus.REAL,
            reason=(
                "Verified Earth Search STAC provider identity, item/timestamp/asset consistency, "
                "COG retrieval, and SHA-256 input/output integrity (no cryptographic HTTP signature available)."
            ),
            url_safety_verified=True,
            provider_identity_verified=True,
            metadata_consistency_verified=True,
            asset_retrieval_verified=True,
            sha256_integrity_verified=True,
            cryptographic_signature_verified=False,
            verified_source_urls=tuple(dict.fromkeys(verified_urls)),
            acquisition_dates=tuple(dict.fromkeys(acquisition_dates)),
        )

    if saw_synthetic:
        return AuthoritativeProvenanceSummary(
            status=AuthoritativeProvenanceStatus.SYNTHETIC,
            reason="Explicitly designated SYNTHETIC / offline test data.",
            cryptographic_signature_verified=False,
            acquisition_dates=tuple(dict.fromkeys(acquisition_dates)),
        )

    return AuthoritativeProvenanceSummary(
        status=AuthoritativeProvenanceStatus.UNKNOWN,
        reason="Insufficient provenance metadata to establish REAL or SYNTHETIC origin.",
        cryptographic_signature_verified=False,
        acquisition_dates=tuple(dict.fromkeys(acquisition_dates)),
    )
