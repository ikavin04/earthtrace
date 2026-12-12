# Sentinel-2 discovery and processing (initial implementation)

## Status and scope

The initial satellite path uses the public Earth Search STAC service to discover
Sentinel-2 Level-2A observations and reads only bounded AOI windows from
allowlisted HTTPS Cloud Optimized GeoTIFF assets. Processing runs locally.
There is no Sandcovery file transfer or remote raster-processing claim.

The implementation is a deterministic NDVI-difference calculation, not a
causality or legal-violation detector. A thresholded result is reported as
**potential spectral change**. One live real-data run completed successfully,
but it was not compared with independent ground truth and does not validate
satellite-domain accuracy. Unit and offline integration tests use small
synthetic rasters, explicitly marked `SYNTHETIC`; those tests do not validate
satellite-domain accuracy.

## Request constraints

- The AOI must be a Polygon or BoundingBox with an explicitly supported CRS.
  GeoJSON polygons and AOI models validate ring closure, finite coordinate
  ranges, hole containment/non-overlap, duplicate vertices, collinear foldbacks,
  and non-zero area without silently repairing invalid geometries.
- The default maximum AOI area is 25 km²; the default clipped-window cap is
  500,000 pixels. Both limits are configurable within contract bounds.
- Requests specify an aware UTC date interval, maximum scene-level cloud
  percentage, and minimum temporal separation (default 180 days).
- Processing enforces a configurable minimum valid AOI pixel count (`default=4`,
  contract minimum `>= 2` so a single valid pixel cannot produce a result) and
  minimum valid AOI pixel fraction (`default=0.5`).
- A paired Scene Classification Layer (SCL) is required by default.
- Asset URLs must use HTTPS and the configured public Earth Search COG host.
  URL credentials, query strings, fragments, redirects, and other hosts are
  rejected. A range request must return a TIFF signature before GDAL reads
  raster windows.
- HTTP clients and GDAL have finite timeouts; transient catalogue and asset
  errors have bounded retries. Clipped pixel and output-byte limits are checked.

## Deterministic processing

1. Transform the AOI to WGS 84 for STAC intersection search and validate its
   equal-area size in EPSG:6933.
2. Select two same-provider, same-collection observations that meet the date,
   scene-cloud, required-band (`red`, `nir`, and `scl` when cloud masking is
   required, with TIFF-compatible media types) and minimum-separation
   constraints. Ties are resolved deterministically by combined scene-level
   cloud percentage, closeness to a one-year interval, and product identifiers.
   Selection reasons, counts, and limitations are recorded on the selected pair
   and persisted in calculation provenance. Scene-level `eo:cloud_cover` does
   not measure AOI-level valid-pixel clarity, which is verified separately after
   raster retrieval and masking.
3. Retrieve clipped red, near-infrared, and (when available for both dates) SCL
   rasters. The raster inputs retain CRS, dimensions, transform, NoData,
   scale/offset metadata, source product and SHA-256 digest.
4. Align inputs to the earlier red-band grid. SCL uses nearest-neighbor
   resampling. Reflectance grid/CRS differences fail unless reprojection is
   explicitly enabled; enabled reflectance alignment uses bilinear resampling.
5. Exclude source NoData, pixels outside the AOI, non-finite values, zero NDVI
   denominators,    and (when applied) SCL classes 0, 1, 2, 3, 7, 8, 9, 10 and 11.
   The class set is recorded in processing parameters.
6. Calculate `NDVI = (NIR - RED) / (NIR + RED)` for each date after applying
   raster `scale` and `offset` metadata, require at least `minimum_valid_pixels`
   (`>= 2`) and `minimum_valid_pixel_fraction` of AOI pixels, and mark a pixel as
   potentially changed when the absolute NDVI difference is greater than or
   equal to the configured threshold (default 0.2).
7. Write a GeoTIFF with `1` for potentially changed, `0` for valid unchanged,
   and `255` for excluded pixels. The result records dimensions, CRS, metric
   resolution and area, counts, percentage, method, parameters, dependency
   versions and input/output hashes.

The result is explicitly labeled `REAL` for the public-provider execution
path. Tests that feed generated arrays to the processor set the designation to
`SYNTHETIC`. The service also persists observation and calculation records as
`UNVERIFIED` Evidence Ledger entries; independent validation and human review
remain separate responsibilities.

## Limitations, uncertainty, and interpretation rules

- **Implemented vs. planned methods:** Currently implemented deterministic
  processing is Sentinel-2 Level-2A optical `NDVI_DIFFERENCE_THRESHOLD`
  comparison (`SensorModality.OPTICAL`). Radar observations
  (`SensorModality.RADAR`) are explicitly rejected by the optical processor.
  Normalized Burn Ratio (NBR), Sentinel-1 SAR radar processing, multi-class
  land-cover classification, and multi-year persistence analysis remain
  planned extensions and are not implemented.
- **Spectral change is not confirmed deforestation:** Thresholded NDVI
  differences measure potential change in surface greenness/reflectance between
  two timestamps. They do not establish causality, land-use intent, or
  permanent deforestation. `EvidencePolicyValidator` blocks
  `DEFORESTATION_CONFIRMATION` claims unless independent verified `HUMAN`
  evidence is also recorded.
- **Seasonal variation:** Phenological cycles (dry-season senescence, leaf-off
  periods, post-monsoon greening, and non-anniversary acquisition gaps) cause
  substantial natural NDVI shifts even when canopy cover is intact.
- **Agricultural and plantation effects:** Crop planting, harvesting, fallow
  rotations, pruning, and commercial timber/plantation harvesting cycles produce
  sharp NDVI drops and recoveries that resemble clearing in two-date optical
  comparisons.
- **Cloud masking limitations:** Automated Sentinel-2 Scene Classification
  Layer (SCL) products can miss thin cirrus, haze, sub-pixel clouds, and
  cloud/terrain shadows, and can misclassify bright bare soil, rooftops, or
  dark water/wet soil. Moreover, catalogue `eo:cloud_cover` is a whole-scene
  statistic and can differ substantially from actual AOI-level usable pixels.
- **Measurement and processing uncertainty:** Results depend on atmospheric
  correction baselines, viewing/solar geometry, grid resampling (`bilinear` when
  reprojection is enabled), scale/offset metadata, and the chosen threshold.
- **Missing online records vs. absence of approval:** An unavailable or unfound
  online permit, license, or regulatory document must be recorded as `MISSING`
  evidence, never treated as proof that no approval exists or that observed
  spectral change is illegal (`POLICY.ABSENCE_DOES_NOT_PROVE_NO_APPROVAL`).

## Failure behavior and remaining validation

Invalid geometry/CRS, missing observations/assets, unsupported range access,
oversized windows, incompatible grids, missing required SCL, insufficient
valid-pixel count (`< minimum_valid_pixels`, always rejecting a single valid
pixel), insufficient AOI valid-pixel coverage (`< minimum_valid_pixel_fraction`),
and zero usable pixels return structured `SatelliteServiceError` failures. A
failed calculation does not create a success result. Input/output files and
evidence include content hashes to support later integrity checks.

Not yet verified: end-to-end retrieval and processing beyond this single
real-data demonstration, accuracy against
independently validated reference data, remote/Sandcovery execution,
cross-platform reproducibility, and performance at the configured upper
limits.

## Live demonstration record

- Provider/collection: Earth Search by Element84 / `sentinel-2-l2a`.
- Product pair: `S2B_43PGQ_20250206_0_L2A` and
  `S2C_43PGQ_20251208_0_L2A` (305 days apart).
- AOI: bounded Bengaluru-area box `77.58,12.96` to `77.59,12.97`
  (EPSG:4326); output grid EPSG:32643, 110 x 112 pixels at 10 m.
- Outcome: 11,816 valid of 12,320 pixels; 188 pixels excluded by SCL;
  819 potentially changed pixels (6.9313% of valid pixels). This is not a
  finding about the cause or legal status of any change.
- Run ID: `35b2c28c-74a8-44e0-ae4a-5df242c696a6`; duration 18.5 seconds.
- Output SHA-256:
  `325f5f437db79e4a0ae31d45ae0babda8841191165aaf2e9069c0fa47f614961`.
- Three unverified Evidence Ledger entries (two observations and one
  calculation) were persisted in the ignored local demo database. All six
  clipped-input hashes, the output hash, and SQLite integrity were verified.
- The files and local evidence database are under the Git-ignored
  `backend/data/satellite/` directory. No Sandcovery sandbox was used.

Run the offline satellite tests from `backend/`:

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -p "test_satellite_processing.py" -v
```
