"""SRTM v3 (NASA / USGS, 1 arc-second) - via the public Skadi mirror.

Microsoft Planetary Computer does not host an SRTM collection (the old
``srtm-gl-1`` id never existed there), so the STAC/SAS pipeline used by
the other sources cannot serve this dataset. Instead we use the public
Mapzen/AWS "Skadi" archive, which mirrors the 1 arc-second SRTM HGT
tiles as gzip files:

    https://s3.amazonaws.com/elevation-tiles-prod/skadi/N46/N46E008.hgt.gz

No API key is required. Tiles are 3601 x 3601 int16 grids covering one
degree, with -32768 as the void value. We download the tiles that
intersect the AOI once (cached next to the other source tiles), mosaic
them through a small VRT and warp the result to the requested bbox,
exactly like the Planetary Computer sources do.

Coverage is the classic SRTM footprint: 60 S ... 60 N.
"""
from __future__ import annotations

import gzip
import math
import os
import shutil
import tempfile
import urllib.error
import urllib.request
from typing import List, Optional, Tuple

from qgis.core import QgsCoordinateReferenceSystem

from ..core.align import NODATA
from ..core.extent_utils import to_common_grid
from ..core.pc_client import download_to_file
from .base import BaseDEMSource

# Public, key-less 1 arc-second SRTM mirror (Mapzen elevation tiles).
SKADI_BASE = "https://s3.amazonaws.com/elevation-tiles-prod/skadi"

# SRTM HGT tiles are 3601 x 3601 int16 samples.
_HGT_SIZE = 3601
_HGT_BYTES = _HGT_SIZE * _HGT_SIZE * 2
_HGT_NODATA = -32768.0

# Native pixel size in degrees (1 arc-second).
NATIVE_RESOLUTION_DEG = 1.0 / 3600.0

_USER_AGENT = "QGIS-DEM-Comparator/0.3 (SRTM)"


def _tile_name(lat_int: int, lon_int: int) -> str:
    """Return the Skadi tile name for the 1-degree cell at (lat, lon)."""
    ns = "N" if lat_int >= 0 else "S"
    ew = "E" if lon_int >= 0 else "W"
    return f"{ns}{abs(lat_int):02d}{ew}{abs(lon_int):03d}"


def _tile_url(lat_int: int, lon_int: int) -> str:
    name = _tile_name(lat_int, lon_int)
    folder = name[:3]
    return f"{SKADI_BASE}/{folder}/{name}.hgt.gz"


def _tiles_intersecting_bbox(
    bbox: Tuple[float, float, float, float],
) -> List[Tuple[int, int]]:
    """Return (lat, lon) south-west corners of all 1-degree cells in bbox."""
    xmin, ymin, xmax, ymax = bbox
    xmin = max(-180.0, min(180.0, xmin))
    xmax = max(-180.0, min(180.0, xmax))
    ymin = max(-60.0, min(60.0, ymin))
    ymax = max(-60.0, min(60.0, ymax))
    lat0 = int(math.floor(ymin))
    lat1 = int(math.floor(ymax))
    lon0 = int(math.floor(xmin))
    lon1 = int(math.floor(xmax))
    tiles: List[Tuple[int, int]] = []
    for lat in range(lat0, lat1 + 1):
        for lon in range(lon0, lon1 + 1):
            tiles.append((lat, lon))
    return tiles


def _head_exists(url: str, timeout: int = 20) -> bool:
    """HEAD probe: True for 200/redirects, False for 404 and errors."""
    req = urllib.request.Request(url, method="HEAD", headers={"User-Agent": _USER_AGENT})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return 200 <= resp.status < 400
    except urllib.error.HTTPError:
        return False
    except Exception:
        # Do not declare a tile unavailable just because HEAD failed.
        return True


def _build_vrt(hgt_paths: List[str]) -> str:
    """Build a temporary VRT over SRTM HGT tiles with the correct void."""
    from osgeo import gdal

    gdal.UseExceptions()
    tmp_dir = tempfile.mkdtemp(prefix="dem_cmp_srtm_")
    vrt_path = os.path.join(tmp_dir, "mosaic.vrt")
    gdal.BuildVRT(
        vrt_path,
        hgt_paths,
        srcNodata=_HGT_NODATA,
        VRTNodata=NODATA,
    )
    return vrt_path


class SRTMSource(BaseDEMSource):
    """SRTM v3 (1 arc-second, 30 m) from the public Skadi mirror."""

    id = "srtm"
    name = "SRTM v3 (1 arc-sec, 30 m)"
    dem_type = "DSM"
    description = (
        "Shuttle Radar Topography Mission (1 arc-second). Downloaded from "
        "the public Mapzen/AWS Skadi mirror; no API key required."
    )

    # Classic SRTM coverage: 60 S ... 60 N.
    vertical_datum = "EGM96"
    lat_min = -60.0
    lat_max = 60.0

    # ---------------------------------------------------------- capability
    def is_available(
        self,
        extent,
        crs: Optional[QgsCoordinateReferenceSystem] = None,
    ) -> bool:
        try:
            common = to_common_grid(extent)
        except Exception:
            return False
        r = common.rectangle
        if r.yMaximum() < self.lat_min or r.yMinimum() > self.lat_max:
            return False
        bbox = (
            r.xMinimum(), r.yMinimum(), r.xMaximum(), r.yMaximum(),
        )
        tiles = _tiles_intersecting_bbox(bbox)
        if not tiles:
            return False
        # Ocean-only AOIs have no Skadi tiles. Network failures are treated
        # as "available" so the download stage can surface the real error.
        return any(_head_exists(_tile_url(lat, lon)) for lat, lon in tiles)

    def unavailable_reason(self, extent) -> str:
        return (
            "SRTM covers latitudes 60 S ... 60 N and only land areas. "
            "The requested extent is outside it (or is entirely ocean)."
        )

    # --------------------------------------------------------------- fetch
    def _ensure_tile(
        self, lat: int, lon: int, feedback=None, is_cancelled=None
    ) -> Optional[str]:
        """Download + decompress one Skadi tile; return local .hgt path."""
        name = _tile_name(lat, lon)
        os.makedirs(self.cache_dir, exist_ok=True)
        hgt_path = os.path.join(self.cache_dir, f"{name}.hgt")
        if os.path.exists(hgt_path) and os.path.getsize(hgt_path) == _HGT_BYTES:
            if feedback is not None:
                feedback.pushInfo(f"[srtm] tile cache hit: {name}")
            return hgt_path

        url = _tile_url(lat, lon)
        gz_path = hgt_path + ".gz"
        if feedback is not None:
            feedback.pushInfo(f"[srtm] fetching tile {name}")
        try:
            download_to_file(
                url,
                gz_path,
                timeout=300,
                user_agent=_USER_AGENT,
                feedback=feedback,
                is_cancelled=is_cancelled,
            )
        except Exception as exc:
            from ..core.orchestrator import OrchestratorCancelled

            if isinstance(exc, OrchestratorCancelled):
                raise
            cause = getattr(exc, "__cause__", None)
            if isinstance(cause, urllib.error.HTTPError) and cause.code == 404:
                # Ocean tiles are simply absent from the archive.
                return None
            raise RuntimeError(f"SRTM tile {name} download failed: {exc}") from exc

        try:
            with gzip.open(gz_path, "rb") as src, open(hgt_path, "wb") as dst:
                shutil.copyfileobj(src, dst)
        finally:
            try:
                os.remove(gz_path)
            except OSError:
                pass

        if os.path.getsize(hgt_path) != _HGT_BYTES:
            try:
                os.remove(hgt_path)
            except OSError:
                pass
            raise RuntimeError(
                f"SRTM tile {name} is corrupt (unexpected size after decompression)."
            )
        return hgt_path

    def download(
        self,
        extent,
        output_path: str,
        feedback=None,
        is_cancelled=None,
    ) -> str:
        from ..core.orchestrator import OrchestratorCancelled

        common = to_common_grid(extent)
        bbox = (
            common.rectangle.xMinimum(),
            common.rectangle.yMinimum(),
            common.rectangle.xMaximum(),
            common.rectangle.yMaximum(),
        )
        tiles = _tiles_intersecting_bbox(bbox)
        if not tiles:
            raise RuntimeError(
                f"SRTM: no 1-degree tiles fall inside bbox {bbox}."
            )

        if feedback is not None:
            feedback.pushInfo(f"[srtm] bbox={bbox}, {len(tiles)} candidate tile(s)")

        hgt_paths: List[str] = []
        for lat, lon in tiles:
            if is_cancelled is not None and is_cancelled():
                raise OrchestratorCancelled("Run cancelled by user during SRTM download.")
            path = self._ensure_tile(
                lat, lon, feedback=feedback, is_cancelled=is_cancelled
            )
            if path is not None:
                hgt_paths.append(path)
        if not hgt_paths:
            raise RuntimeError(
                "SRTM: none of the tiles covering this extent exist — the area "
                "may be entirely ocean or outside SRTM coverage."
            )

        if feedback is not None:
            feedback.pushInfo(f"[srtm] building mosaic VRT over {len(hgt_paths)} tile(s)")
        vrt_path = _build_vrt(hgt_paths)
        try:
            from ..core.pc_mosaic import cleanup_vrt, warp_to_output

            warp_to_output(
                vrt_path=vrt_path,
                output_path=output_path,
                bbox_wgs84=bbox,
                resolution_deg=NATIVE_RESOLUTION_DEG,
                resampling="bilinear",
            )
        finally:
            from ..core.pc_mosaic import cleanup_vrt

            cleanup_vrt(vrt_path)

        if feedback is not None:
            feedback.pushInfo(f"[srtm] saved -> {output_path}")
        return output_path


Source = SRTMSource

__all__ = ["SRTMSource"]
