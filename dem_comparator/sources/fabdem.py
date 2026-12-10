"""FABDEM (Forest And Buildings removed DEM) — direct HuggingFace bucket access.

Why this module exists
----------------------
FABDEM is **not** hosted on Microsoft Planetary Computer and not on
OpenTopography. The original distributor (University of Bristol,
``data.bris.ac.uk``) ships the data as 10° × 10° ZIP archives of plain
GeoTIFFs — too awkward for windowed reads.

A community/academic reprocessor (Fondazione LINKS — AI, Data & Space)
re-hosted FABDEM V1-2 on HuggingFace as:

* a *dataset* repo ``links-ads/fabdem-v12`` with the STAC metadata, and
* a *bucket* ``links-ads/fabdem`` with **19,011 Cloud-Optimised GeoTIFFs**
  (470 GB total) accessible via plain HTTPS, no auth, range-readable,
  with internal overview pyramids (2/4/8).

This source downloads FABDEM tiles directly from that bucket over
``/vsicurl/``. No API key, no STAC search call: tile names follow a
fixed 1° × 1° grid (``<NS><lat:02d><EW><lon:03d>_FABDEM_V1-2.tif``),
so we enumerate the tile IDs intersecting the user's bbox, HEAD-probe
each (ocean tiles return 404), and feed the survivors into the same
``build_vrt_for_items`` + ``warp_to_output`` pipeline the PC sources use.

References
----------
* Dataset:  https://huggingface.co/datasets/links-ads/fabdem-v12
* Bucket:   https://huggingface.co/buckets/links-ads/fabdem
* License:  CC BY-NC-SA 4.0 (see ``license.txt`` in the bucket root)
* Citation: Hawker et al. (2022), Environ. Res. Lett. 17(2) 024016,
            https://doi.org/10.1088/1748-9326/ac4d4f
"""
from __future__ import annotations

import math
import os
import urllib.error
import urllib.request
from typing import List, Optional, Tuple

from qgis.core import QgsCoordinateReferenceSystem, QgsProcessingFeedback

from ..core.debug_log import log, log_error, log_warn
from ..core.pc_client import download_to_file
from ..core.pc_mosaic import build_vrt_for_items, cleanup_vrt, warp_to_output
from .base import BaseDEMSource


# ---------------------------------------------------------------------------
# Constants — bucket layout (verified Aug 2026, see research notes)
# ---------------------------------------------------------------------------

BUCKET_BASE = "https://huggingface.co/buckets/links-ads/fabdem/resolve"

# Final URL pattern:
#   {BUCKET_BASE}/tiles/<GROUP>/<TILE>_FABDEM_V1-2.tif
# Example:
#   .../tiles/N40E000-N50E010_FABDEM_V1-2/N44E007_FABDEM_V1-2.tif
TILE_URL_TEMPLATE = BUCKET_BASE + "/tiles/{group}/{tile}_FABDEM_V1-2.tif"

# FABDEM coverage (from STAC collection.json extent).
LAT_MIN = -60.0
LAT_MAX = 80.0
LON_MIN = -180.0
LON_MAX = 180.0

# Native pixel size in degrees at the equator (30 m / 111_320 m/deg).
NATIVE_RESOLUTION_DEG = 30.0 / 111_320.0


# ---------------------------------------------------------------------------
# Tile / group ID helpers (pure functions, easy to unit-test)
# ---------------------------------------------------------------------------

def _tile_id(lat_int: int, lon_int: int) -> str:
    """Return ``N44E007`` for lat=44, lon=7 (south-west corner of the cell).

    Lat/lon are the integer south-west corner of a 1° × 1° tile. Sign
    encodes hemisphere: ``-44`` -> ``S44``, ``-7`` -> ``W007``.
    """
    ns = "N" if lat_int >= 0 else "S"
    ew = "E" if lon_int >= 0 else "W"
    return f"{ns}{abs(lat_int):02d}{ew}{abs(lon_int):03d}"


def _group_id(sw_lat_10: int, sw_lon_10: int) -> str:
    """Return ``N40E000-N50E010_FABDEM_V1-2`` for the 10° cell SW=(40, 0).

    The NE corner at the equator uses ``N00`` (not ``S00``); the HF
    bucket follows this convention strictly.
    """
    ne_lat_10 = sw_lat_10 + 10
    ne_lon_10 = sw_lon_10 + 10
    sw_ns = "N" if sw_lat_10 >= 0 else "S"
    sw_ew = "E" if sw_lon_10 >= 0 else "W"
    # The NE corner at the equator uses ``N00`` (not ``S00``); the HF
    # bucket follows this convention strictly. Same for the prime
    # meridian: ``E000`` (not ``W000``).
    ne_ns = "N" if ne_lat_10 >= 0 else "S"
    ne_ew = "E" if ne_lon_10 >= 0 else "W"
    return (
        f"{sw_ns}{abs(sw_lat_10):02d}{sw_ew}{abs(sw_lon_10):03d}"
        f"-"
        f"{ne_ns}{abs(ne_lat_10):02d}{ne_ew}{abs(ne_lon_10):03d}"
        f"_FABDEM_V1-2"
    )


def _tile_url(lat_int: int, lon_int: int) -> Tuple[str, str]:
    """Return (full HTTPS URL, tile_id) for the 1° cell at SW=(lat_int, lon_int)."""
    tile = _tile_id(lat_int, lon_int)
    sw_lat_10 = (lat_int // 10) * 10
    sw_lon_10 = (lon_int // 10) * 10
    group = _group_id(sw_lat_10, sw_lon_10)
    return TILE_URL_TEMPLATE.format(group=group, tile=tile), tile


def _tiles_intersecting_bbox(bbox: Tuple[float, float, float, float]) -> List[Tuple[int, int]]:
    """Return integer (lat, lon) SW-corners of all 1° tiles that intersect ``bbox``.

    Bbox is (xmin, ymin, xmax, ymax) in EPSG:4326. The result is sorted
    row-by-row (south to north, then west to east) for deterministic logging.
    """
    xmin, ymin, xmax, ymax = bbox
    # Clamp to FABDEM coverage to avoid producing obviously-absent tiles
    # (e.g. below 60°S). Done with a small margin so we still probe the
    # boundary tiles — clamping only filters clearly-out-of-coverage cells.
    xmin = max(math.floor(xmin), int(math.floor(LON_MIN)))
    ymin = max(math.floor(ymin), int(math.floor(LAT_MIN)))
    xmax = min(math.ceil(xmax), int(math.ceil(LON_MAX)))
    ymax = min(math.ceil(ymax), int(math.ceil(LAT_MAX)))
    tiles: List[Tuple[int, int]] = []
    lat = ymin
    while lat < ymax:
        lon = xmin
        while lon < xmax:
            tiles.append((lat, lon))
            lon += 1
        lat += 1
    return tiles


def _head_ok(url: str, timeout: int = 15) -> bool:
    """Lightweight HTTP HEAD probe. Returns True on 200, False otherwise.

    Used to filter out ocean tiles (which are absent from the bucket and
    return 404). Best-effort: network errors are treated as False so
    that we let GDAL try anyway (sometimes GDAL succeeds where a plain
    HEAD fails).
    """
    req = urllib.request.Request(
        url, method="HEAD",
        headers={"User-Agent": "QGIS-DEM-Comparator/0.1 (FABDEM)"},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return 200 <= resp.status < 400
    except urllib.error.HTTPError as exc:
        # 404 = ocean tile (absent); 403 = rate-limited; both -> "not available"
        log_warn(f"HEAD {url[:100]}... -> HTTP {exc.code}", "fabdem")
        return False
    except Exception as exc:
        log_warn(f"HEAD probe failed for {url[:100]}...: {exc}", "fabdem")
        return False


# ---------------------------------------------------------------------------
# Source class
# ---------------------------------------------------------------------------

class FABDEMSource(BaseDEMSource):
    """FABDEM V1-2 (Forest And Buildings removed DEM) — 30 m global DTM.

    Backed directly by the HuggingFace bucket ``links-ads/fabdem`` (no
    Planetary Computer / OpenTopography involvement). Tile URLs are
    derived deterministically from the user's bbox; ocean tiles are
    filtered out by an HTTP HEAD probe before being passed to GDAL.

    Coverage: 60°S – 80°N, global longitude. 30 m (~1 arcsec) at the
    equator. Vertical datum EGM2008. Horizontal CRS EPSG:4326. License
    CC BY-NC-SA 4.0 (non-commercial, share-alike).
    """

    id = "fabdem"
    name = "FABDEM (30 m, DTM, CC BY-NC-SA)"
    dem_type = "DTM"
    vertical_datum = "EGM2008"
    lat_min = LAT_MIN
    lat_max = LAT_MAX
    description = (
        "Forest And Buildings DEM — Copernicus GLO-30 with forests and "
        "buildings removed. Hosted on HuggingFace by Fondazione LINKS "
        "(original data: University of Bristol). No API key required. "
        "License: CC BY-NC-SA 4.0 (non-commercial use only)."
    )

    # We keep ``pc_spec`` at its default empty value for API compatibility
    # with BaseDEMSource. It is *not* used by this source: ``download()``
    # is overridden below and never touches ``self.pc_client``.

    # ----------------------------------------------------------- coverage
    def is_available(self, extent, crs: Optional[QgsCoordinateReferenceSystem] = None) -> bool:
        """FABDEM covers 60°S–80°N globally; reject anything outside."""
        try:
            from ..core.extent_utils import to_common_grid
            common = to_common_grid(extent)
        except Exception:
            return False
        r = common.rectangle
        if r.yMaximum() < LAT_MIN or r.yMinimum() > LAT_MAX:
            return False
        # Longitudes wrap around — anything within [-180, 180] is fine.
        return True

    def unavailable_reason(self, extent) -> str:
        return (
            f"FABDEM coverage is {int(LAT_MIN)}°S to {int(LAT_MAX)}°N "
            f"(global longitude). Selected extent is outside this range."
        )

    # -------------------------------------------------------------- fetch
    def download(
        self,
        extent,
        output_path: str,
        feedback: Optional[QgsProcessingFeedback] = None,
        is_cancelled=None,
    ) -> str:
        """Download FABDEM tiles covering ``extent`` and clip to ``output_path``.

        Pipeline:
        1. Convert extent to EPSG:4326 bbox.
        2. Enumerate candidate 1° × 1° tile IDs intersecting the bbox.
        3. HEAD-probe each tile URL (ocean tiles return 404 — skip them).
        4. ``gdal.BuildVRT`` over the surviving ``/vsicurl/`` URLs.
        5. ``gdal.Warp`` to ``output_path`` clipped to the bbox.
        """
        from ..core.extent_utils import to_common_grid

        common = to_common_grid(extent)
        bbox = (
            common.rectangle.xMinimum(),
            common.rectangle.yMinimum(),
            common.rectangle.xMaximum(),
            common.rectangle.yMaximum(),
        )
        log(f"FABDEM download: bbox={bbox} -> {output_path}", "fabdem")
        if feedback is not None:
            feedback.pushInfo(f"[fabdem] bbox={bbox}")

        def _check_cancelled() -> None:
            if is_cancelled is not None and is_cancelled():
                from ..core.orchestrator import OrchestratorCancelled

                raise OrchestratorCancelled(
                    "Run cancelled by user during FABDEM download."
                )

        # 1) Enumerate candidate tiles.
        candidates = _tiles_intersecting_bbox(bbox)
        if not candidates:
            raise RuntimeError(
                f"FABDEM: no 1° tiles fall inside bbox {bbox}. "
                f"The area may be entirely outside the dataset's coverage "
                f"({int(LAT_MIN)}°S – {int(LAT_MAX)}°N)."
            )
        log(f"FABDEM: {len(candidates)} candidate tile(s)", "fabdem")
        if feedback is not None:
            feedback.pushInfo(f"[fabdem] {len(candidates)} candidate tile(s)")

        # 2) HEAD-probe each tile. Ocean tiles are absent from the bucket
        #    and return HTTP 404 — we filter them out up front so that
        #    gdal.BuildVRT only gets URLs it can actually open.
        urls: List[Tuple[str, str]] = []
        missing: List[str] = []
        for lat, lon in candidates:
            _check_cancelled()
            url, tile = _tile_url(lat, lon)
            if _head_ok(url):
                urls.append((url, tile))
            else:
                missing.append(tile)
        log(f"FABDEM: {len(urls)} reachable, {len(missing)} absent "
            f"(ocean / out-of-coverage)", "fabdem")
        if feedback is not None:
            feedback.pushInfo(
                f"[fabdem] {len(urls)} reachable tile(s)"
                + (f", {len(missing)} absent" if missing else "")
            )
        if missing:
            log(f"FABDEM: absent tiles: {', '.join(missing[:10])}"
                + (" ..." if len(missing) > 10 else ""), "fabdem")

        if not urls:
            raise RuntimeError(
                f"FABDEM: none of the {len(candidates)} candidate tiles are "
                f"reachable from HuggingFace. The bbox may fall entirely in "
                f"the ocean or outside the dataset's coverage."
            )

        # 3) Materialise the reachable tiles in the shared cache, then build
        #    a VRT over the local files. FABDEM tiles are ~40 MB each, so
        #    streaming them on every run is slow; the cache makes repeat
        #    runs (and subsequent warps) near-instant.
        os.makedirs(self.cache_dir, exist_ok=True)
        local_tiles: List[str] = []
        for url, tile in urls:
            _check_cancelled()
            tile_path = os.path.join(self.cache_dir, f"{tile}_FABDEM_V1-2.tif")
            if os.path.exists(tile_path) and os.path.getsize(tile_path) > 0:
                if feedback is not None:
                    feedback.pushInfo(f"[fabdem] tile cache hit: {tile}")
            else:
                if feedback is not None:
                    feedback.pushInfo(f"[fabdem] fetching tile {tile} into cache")
                download_to_file(
                    url,
                    tile_path,
                    timeout=300,
                    user_agent="QGIS-DEM-Comparator/0.3 (FABDEM)",
                    feedback=feedback,
                    is_cancelled=is_cancelled,
                )
            local_tiles.append(tile_path)

        if feedback is not None:
            feedback.pushInfo(f"[fabdem] building VRT over {len(local_tiles)} tile(s)")
        try:
            vrt_path = build_vrt_for_items(local_tiles)
        except Exception as exc:
            log_error(f"FABDEM: gdal.BuildVRT failed: {exc}", exc, "fabdem")
            raise RuntimeError(f"FABDEM: VRT build failed: {exc}") from exc

        # 4) Warp to output_path, clipped to the user's bbox.
        _check_cancelled()
        try:
            if feedback is not None:
                feedback.pushInfo(f"[fabdem] warping to {output_path}")
            warp_to_output(
                vrt_path=vrt_path,
                output_path=output_path,
                bbox_wgs84=bbox,
                resolution_deg=NATIVE_RESOLUTION_DEG,
                resampling="bilinear",
            )
        finally:
            cleanup_vrt(vrt_path)

        if feedback is not None:
            feedback.pushInfo(f"[fabdem] saved -> {output_path}")
        log(f"FABDEM: saved -> {output_path}", "fabdem")
        return output_path


__all__ = ["FABDEMSource"]
