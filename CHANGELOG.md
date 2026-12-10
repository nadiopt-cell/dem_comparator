# Changelog

All notable changes to the **DEM Comparator** QGIS plugin are documented
here. Format follows [Keep a Changelog](https://keepachangelog.com/);
versioning follows [SemVer](https://semver.org/).

## [0.3.5] — 2026-12-10

### Fixed
- The "Cancellation requested?" message bar entry still used the raw
  `level=2`; it now uses `Qgis.Warning` like the rest of the plugin.
- With `BaseDEMSource(use_cache=False)`, GDAL now receives the signed COG
  URL with an explicit `/vsicurl/` prefix instead of a bare `https://`
  URL, so remote tiles stream reliably across GDAL builds.

## [0.3.4] — 2026-12-10

### Fixed
- **Russian UI inside the dialog**: `apply_translations()` called
  `dialog.findChildren()` without a type argument, which real PyQt rejects
  with `TypeError`. It now asks for `QWidget` children and the labels,
  group titles and combo items are actually translated on Russian QGIS.
- **Cancellation reaches downloads**: `download_to_file()` polls an
  optional `is_cancelled` callback between chunks, removes the `.part`
  file and raises `OrchestratorCancelled`. The hook is forwarded through
  the Planetary Computer tile cache, SRTM and FABDEM (including the HEAD
  and per-tile download loops).
- **Planetary Computer client**: `find_items()` no longer mutates the
  `asset_key` argument between items; the fallback only accepts GeoTIFF
  assets (never `image/png`/`image/jpeg` thumbnails); STAC pagination
  honours POST next-links with a request body.
- **Difference filenames** are sanitised (`DIFF_FABDEM_30_m_DTM_..._minus_...`)
  while the original human-readable labels stay in `PairStat` and the
  report. The comparator docstring now states the reference-mode sign
  (`reference - other`).
- **Report summary** ignores pairs whose RMSE is NaN; if every pair has
  no overlap it says so instead of picking a meaningless first pair.
- **Draw tool**: mouse-move no longer writes a log line per pixel, the
  rubber band seeds five vertices (matching the five moved corners), and
  the previously active map tool is restored after the rectangle is
  drawn.
- **Plugin lifecycle/UI**: the unused toolbar created in `__init__` is
  gone; all message-bar/log levels use `Qgis.Info/Warning/Critical`; the
  Cancel button starts disabled; a saved single local-file path is read
  back as a list; manual extent spin boxes show 5 decimals; the run
  requires at least two DEM inputs before starting a task.
- Removed the unused `core/downloader_base.py` and fixed the two broken
  em dashes in `metadata.txt` and `sources/srtm.py`.

### Tests
- New/updated tests for real-QDialog translation, PC asset fallback and
  POST pagination, download cancellation, FABDEM cancellation, NaN report
  summaries and sanitised diff filenames.

## [0.3.3] — 2026-12-10

### Fixed
- **QGIS 3.44 API compatibility (P0)**: replaced the non-existent
  `QgsApplication.qgisSettingsDir()` with `qgisSettingsDirPath()`, removed
  the double `dem_comparator_cache/dem_comparator_cache` nesting, replaced
  the non-existent `QgsTask.pushMessage()` with `QgsMessageLog`, fixed the
  `isCompleted()` call in the Cancel handler, and passed the correct
  `cache_dir=` keyword to `LocalDEMSource`.
- **Canvas / active-layer extents** now work: validation only requires a
  stored rectangle for the *drawn* and *manual* modes, and the dialog shows
  a live canvas/layer extent instead of "No extent selected." Manual
  coordinates are validated (`xmin < xmax`, `ymin < ymax`).
- **Results appear in the project again**: `QgsRasterLayer` objects are no
  longer constructed inside the background `QgsTask` thread. The
  orchestrator returns `(path, name)` pairs and the plugin builds the layers
  on the main thread before adding them to the results group.
- **NASADEM nodata**: VRT/warp now reads each source's own nodata value
  instead of forcing `-9999`; NASADEM's `-32768` voids are no longer treated
  as valid -32 km elevations.
- **Local DEM outside the AOI on Windows**: the verification dataset is
  closed before deleting the all-nodata output, so the clear
  "does not intersect" error is no longer replaced by a `PermissionError`.
- **FABDEM source restored**: Microsoft Planetary Computer does not host
  FABDEM (the `fabdem` collection id does not exist). FABDEM V1-2 is fetched
  again from the public HuggingFace bucket `links-ads/fabdem` (no key,
  CC BY-NC-SA 4.0).
- **SRTM source restored**: Planetary Computer does not host SRTM either
  (`srtm-gl-1` returns 404). SRTM is now read from the public Mapzen/AWS
  Skadi 1 arc-second mirror (`elevation-tiles-prod`), cached locally,
  mosaicked through a VRT and warped to the AOI. No API key required.
- **UI**: a vector layer with an empty extent no longer prints `nan, nan`;
  a clear "layer has no extent" message is shown instead.

### Changed
- Version bumped to 0.3.3; metadata/README now describe the real data
  providers (HuggingFace + Planetary Computer + AWS Skadi).

### Verified
- Full test suite (90 tests) and `ruff check .` pass under QGIS 3.44.11.
- End-to-end runs inside a real QGIS 3.44.11 session:
  - offline run with two synthetic local DEMs (2 aligned + 1 diff layer,
    HTML report and CSV produced, MAE/RMSE = 5.000 m as designed);
  - online run with all five sources (GLO-30, FABDEM, NASADEM, AW3D30,
    SRTM), result layers added to the "DEM Comparator Results" group.

## [0.3.2] — 2026-10-24

### Fixed
- **Aligned grid resolution** (`core/align.py`): the previous grid math
  passed the raw extent together with a pixel count inflated by the
  buffer pixels, so real GDAL silently derived a smaller pixel size than
  requested (e.g. 0.0083° instead of 0.01° for small extents — up to
  ~17 % off; negligible for large extents). The padded bounds are now
  extended to an exact integer multiple of the resolution, making the
  output pixel size exactly as configured on every axis (also on
  latitude-aware anisotropic grids).
- **Local DEM "does not intersect AOI" detection** (`sources/local.py`):
  the check called `Band.GetStatistics(approx_ok=…, force=…)`, which
  real GDAL Python bindings reject (kwargs are positional-only) — the
  resulting `TypeError` was swallowed and an all-nodata clip was passed
  on to alignment. Valid pixels are now counted directly from the band,
  which also no longer misjudges a perfectly flat (min == max) DEM as
  empty.
- Tests: `test_local_source.py` used a point 50 km outside its fixture
  raster and unpacked `TransformPoint` without forcing the traditional
  lon/lat axis order (GDAL 3 returns lat/lon for EPSG:4326 by default);
  `test_all_pairs_stats` expected 98 valid pairs where the correct count
  is 97. These only surfaced now that the GDAL-dependent tests really
  run (CI QGIS job).
- CI: workflows are actually pushed to the repository (issue #9 is now
  complete); the QGIS docker job uses the existing `qgis/qgis:3.40` LTR
  image (the `final-3` tag does not exist), runs the suite via
  `docker run`, installs pytest with `--break-system-packages` (PEP 668
  image) and carries a job-level timeout.

## [0.3.1] — 2026-10-24

### Added
- **Local DEM files as comparison inputs** (issue
  [#4](https://github.com/nadiopt-cell/dem_comparator/issues/4)): a new
  "Local DEM files" panel in the dialog accepts one or more rasters
  (GeoTIFF, …) alongside the downloaded sources. Local files are clipped
  to the selected extent, reprojected to EPSG:4326 and enter the
  pipeline exactly like downloaded DEMs, so a 1 m lidar DTM can be
  compared against Copernicus GLO-30 in a single run. Local files are
  also available as reference-DEM candidates, and their paths persist
  between QGIS sessions.
- **Russian UI localization** (issue
  [#7](https://github.com/nadiopt-cell/dem_comparator/issues/7)): when
  the QGIS locale is Russian, the dialog, menu entry, message-bar and
  warning texts are shown in Russian; English remains the fallback for
  any other locale.
- **Repository infrastructure** (issue
  [#9](https://github.com/nadiopt-cell/dem_comparator/issues/9)):
  - GitHub Actions CI: ruff lint, the plain-pytest suite, and the full
    test suite inside the official `qgis/qgis` docker image (un-skips
    the GDAL/QGIS-dependent tests);
  - automatic release packaging: pushing a `vX.Y.Z` tag builds the
    plugin ZIP with [qgis-plugin-ci](https://github.com/opengisch/qgis-plugin-ci)
    and attaches it to the GitHub release;
  - `pre-commit` config (ruff, bandit, detect-secrets) and a
    `scripts/docker_test.sh` helper that mirrors the CI test job
    locally.

### Changed
- Source download contract: `BaseDEMSource.download()` now returns the
  path downstream stages must use (local sources reproject in this step;
  Planetary Computer sources keep writing to the requested path).

## [0.3.0] — 2026-10-24

### Added
- **Robust accuracy metrics** (issue [#2](https://github.com/nadiopt-cell/dem_comparator/issues/2)):
  per-pair **median**, **NMAD** (normalised median absolute deviation,
  Höhle & Höhle 2009) and **LE90/LE95** (90th/95th percentile of the
  absolute difference) are now computed next to RMSE and shown as new
  columns in the HTML report. Robust metrics are resistant to the
  outliers that inflate RMSE, matching how FABDEM/Copernicus GLO-30 are
  validated in the literature.
- **Difference histograms + CSV export** (issue
  [#3](https://github.com/nadiopt-cell/dem_comparator/issues/3)): every
  pair's difference distribution is embedded in the HTML report as an
  inline SVG (50 bins, blue/red diverging colours, zero line), and the
  full statistics table is also written as a machine-readable
  `stats.csv` next to the report.
- **Tile cache** (issue [#5](https://github.com/nadiopt-cell/dem_comparator/issues/5)):
  Planetary Computer tiles are materialised once per source under the
  QGIS profile cache and reused by later runs — repeat runs over the
  same area skip the network entirely, and long warps are no longer
  exposed to SAS-token expiry mid-run. Disable with `use_cache=False`
  (per-source, in code) to restore pure streaming.
- **Vertical datum warnings** (issue
  [#6](https://github.com/nadiopt-cell/dem_comparator/issues/6)): each
  source now declares its vertical datum (FABDEM/GLO-30 → EGM2008;
  SRTM/NASADEM/AW3D30 → EGM96). Mixing the two families pushes a
  warning to the QGIS log and adds a "Vertical datum" line to the
  report parameters.
- **Automatic retries** (issue [#8](https://github.com/nadiopt-cell/dem_comparator/issues/8)):
  all Planetary Computer requests and tile downloads retry transient
  failures (HTTP 429/5xx, network errors) with exponential backoff
  (4 attempts, 1→2→4 s). Permanent errors (404/403) fail fast.

### Changed
- **Latitude-aware grid resolution** (issue
  [#1](https://github.com/nadiopt-cell/dem_comparator/issues/1)): the
  requested metric resolution is now converted to degrees using geodesic
  metres-per-degree at the AOI centre latitude (separately for the
  east-west and north-south steps), instead of a single equator factor.
  At 60° N the old code sampled ~56 m east-west when 30 m was requested;
  the ground sampling now matches the requested metres anywhere on the
  globe. The report shows the AOI centre latitude and the actual lon/lat
  grid steps. A full UTM target-CRS option remains future work.
- Cancellation is now honoured *inside* the download stage: the tile
  loop checks the cancel flag before every tile, so cancelling during a
  multi-tile download stops promptly instead of after the whole source.

## [0.2.0] — 2026-10-24

### Fixed
- **Difference rasters are now styled.** Each `DIFF_*` layer gets a
  diverging blue→red colour ramp (blue = negative difference, red =
  positive, white = zero) symmetric around zero, as required by SPEC 3.4.
  Previously the layers were added unstyled (grayscale).
- **Cancellation actually works now.** The pipeline checks the user's
  cancel request between every stage: per-source availability, per
  download, per aligned raster, per comparison pair and before the
  report. Cancelling now shows "Run cancelled." in the message bar
  instead of an error, and no further downloads start after the request.
- **Honest coverage checks.** `is_available()` no longer returns a
  blanket `True`. It now (1) checks each source's latitude coverage
  bounds offline (SRTM/NASADEM ±60°, AW3D30 ±82°, FABDEM/GLO-30 global)
  and (2) probes Microsoft Planetary Computer with a STAC search for the
  extent. If PC returns no items, the source is skipped with a clear
  reason instead of failing during download. If PC itself is
  unreachable, the source is assumed available and the download phase
  reports the real error.

### Added
- **Settings persistence (QgsSettings).** Output directory, selected
  sources, resolution, resampling, comparison mode and reference DEM are
  remembered between QGIS sessions.
- **Live progress bar.** The dialog progress bar now follows the
  pipeline (5% → 70% downloads, → 85% alignment, → 95% comparison,
  → report) via `QgsTask.progressChanged`.
- **STAC item cache.** Search results are cached per bbox and reused
  between the availability check and the download, halving STAC
  round-trips.
- **Test suite (pytest).** Coverage for the PC client (token caching,
  signing, pagination), report generation (escaping, NaN handling,
  summaries), availability logic, cancellation, comparator math and
  grid alignment. GDAL/QGIS-dependent tests run inside QGIS's Python and
  skip gracefully elsewhere. Run with `python3 -m pytest tests/`.

### Internal
- New module `core/styling.py` (renderer helpers, kept Qt-import-light).
- `OrchestratorCancelled` exception distinct from `OrchestratorError`.
- `_ProgressForwarder` also forwards warnings, errors and progress.

## [0.1.0] — 2026-08-22

Initial MVP release.

- 5 global DEM sources (FABDEM, Copernicus GLO-30, NASADEM, ALOS
  AW3D30, SRTM v3) via Microsoft Planetary Computer (STAC + SAS, no API
  keys).
- Study area from map extent, layer extent, drawn rectangle or manual
  coordinates.
- Common-grid alignment (EPSG:4326; 10/30/90 m) with selectable
  resampling.
- Pairwise comparison (all pairs or reference DEM) with difference
  rasters and statistics (Mean Bias, MAE, RMSE, Std. Dev., Min/Max,
  valid pixels).
- Results grouped under "DEM Comparator Results" + HTML report.
- Background `QgsTask` execution.
