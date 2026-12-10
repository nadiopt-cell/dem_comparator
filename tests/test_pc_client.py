"""Tests for the Planetary Computer client (pure stdlib — run anywhere).

Covers SAS-token caching, signed-href idempotency, STAC pagination,
asset fallback selection, filename sanitisation and the retry/backoff
policy (issue #8) plus the tile download helper (issue #5).
"""
from __future__ import annotations

import io
import urllib.error

import pytest

from conftest import HAVE_QGIS  # noqa: F401  (ensures stubs load first)

from dem_comparator.core import pc_client as pc_mod
from dem_comparator.core.pc_client import (
    PCError,
    PlanetaryComputerClient,
    _safe_filename,
    download_to_file,
)


class _FakeResponse:
    """Minimal context-manager response returning fixed bytes once.

    ``read`` yields the payload on the first call and ``b""`` afterwards,
    mimicking EOF — otherwise a chunked reader would loop forever.
    """

    def __init__(self, payload: bytes = b'{"ok": 1}'):
        self._payload = payload
        self._read_done = False

    def read(self, size: int = -1):
        if self._read_done:
            return b""
        self._read_done = True
        return self._payload

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _http_error(code: int) -> urllib.error.HTTPError:
    return urllib.error.HTTPError("http://pc/x", code, "err", None, io.BytesIO(b""))


@pytest.fixture
def client():
    return PlanetaryComputerClient(token_cache_path=None)


# --------------------------------------------------------------------- token
def test_sas_token_is_cached(client, monkeypatch):
    calls = {"n": 0}

    def fake_get(url):
        calls["n"] += 1
        return {"token": "tok-1"}

    monkeypatch.setattr(client, "_http_get_json", fake_get)

    t1 = client.get_sas_token("srtm-gl-1")
    t2 = client.get_sas_token("srtm-gl-1")

    assert t1 == t2 == "tok-1"
    assert calls["n"] == 1, "second call must hit the in-memory cache"


def test_sas_token_error_raised(client, monkeypatch):
    monkeypatch.setattr(client, "_http_get_json", lambda url: {"unexpected": 1})
    with pytest.raises(PCError):
        client.get_sas_token("srtm-gl-1")


# ----------------------------------------------------------------- sign href
def test_sign_href_appends_token():
    out = PlanetaryComputerClient.sign_href("https://x/blob.tif", "T")
    assert out == "https://x/blob.tif?T"


def test_sign_href_is_idempotent():
    once = PlanetaryComputerClient.sign_href("https://x/blob.tif", "T")
    twice = PlanetaryComputerClient.sign_href(once, "T")
    assert once == twice


def test_sign_href_uses_ampersand_when_query_present():
    out = PlanetaryComputerClient.sign_href("https://x/blob.tif?a=1", "T")
    assert out == "https://x/blob.tif?a=1&T"


# ------------------------------------------------------------------ search
def test_search_follows_pagination(client, monkeypatch):
    page1 = {
        "features": [{"id": "a", "assets": {}}],
        "links": [{"rel": "next", "href": "https://pc/next"}],
    }
    page2 = {"features": [{"id": "b", "assets": {}}], "links": []}

    monkeypatch.setattr(client, "_http_post_json", lambda url, body: page1)
    monkeypatch.setattr(client, "_http_get_json", lambda url: page2)

    items = client.search_items("srtm-gl-1", (0.0, 0.0, 1.0, 1.0))
    assert [i["id"] for i in items] == ["a", "b"]


def test_next_link_extraction():
    payload = {"links": [{"rel": "self", "href": "x"}, {"rel": "next", "href": "y"}]}
    link = PlanetaryComputerClient._next_link(payload)
    assert link is not None and link["href"] == "y"
    assert PlanetaryComputerClient._next_link({"links": []}) is None


def test_search_follows_post_pagination(client, monkeypatch):
    page1 = {
        "features": [{"id": "a", "assets": {}}],
        "links": [{
            "rel": "next",
            "href": "https://pc/next",
            "method": "POST",
            "body": {"token": "abc"},
        }],
    }
    page2 = {"features": [{"id": "b", "assets": {}}], "links": []}
    calls = []

    def fake_post(url, body):
        calls.append((url, body))
        return page1 if len(calls) == 1 else page2

    monkeypatch.setattr(client, "_http_post_json", fake_post)
    monkeypatch.setattr(
        client,
        "_http_get_json",
        lambda url: pytest.fail("POST next-link must not fall back to GET"),
    )

    items = client.search_items("cop-dem-glo-30", (0.0, 0.0, 1.0, 1.0))
    assert [i["id"] for i in items] == ["a", "b"]
    assert calls[1] == ("https://pc/next", {"token": "abc"})


# --------------------------------------------------------------- find items
def test_find_items_prefers_named_asset(client, monkeypatch):
    raw = {
        "features": [
            {
                "id": "item1",
                "assets": {
                    "thumbnail": {"href": "https://x/t.png", "type": "image/png"},
                    "data": {"href": "https://x/dem.tif", "type": "image/tiff"},
                },
            }
        ]
    }
    monkeypatch.setattr(client, "get_sas_token", lambda c: "T")
    monkeypatch.setattr(client, "search_items", lambda *a, **k: raw["features"])

    items = client.find_items("srtm-gl-1", (0, 0, 1, 1), asset_key="data")
    assert len(items) == 1
    assert items[0].asset_key == "data"
    assert items[0].signed_href == "https://x/dem.tif?T"


def test_find_items_ignores_thumbnail_only_item(client, monkeypatch):
    raw = {
        "features": [{
            "id": "item3",
            "assets": {
                "thumbnail": {"href": "https://x/t.png", "type": "image/png"},
            },
        }]
    }
    monkeypatch.setattr(client, "get_sas_token", lambda c: "T")
    monkeypatch.setattr(client, "search_items", lambda *a, **k: raw["features"])

    assert client.find_items("nasadem", (0, 0, 1, 1), asset_key="missing") == []


def test_find_items_fallback_does_not_poison_next_item(client, monkeypatch):
    raw = {
        "features": [
            {
                "id": "item4",
                "assets": {
                    "thumbnail": {"href": "https://x/t.png", "type": "image/png"},
                    "elevation": {"href": "https://x/e.tif", "type": "image/tiff"},
                },
            },
            {
                "id": "item5",
                "assets": {
                    "data": {"href": "https://x/data.tif", "type": "image/tiff"},
                    "elevation": {"href": "https://x/e2.tif", "type": "image/tiff"},
                },
            },
        ]
    }
    monkeypatch.setattr(client, "get_sas_token", lambda c: "T")
    monkeypatch.setattr(client, "search_items", lambda *a, **k: raw["features"])

    items = client.find_items("mixed", (0, 0, 1, 1), asset_key="data")
    assert items[0].asset_key == "elevation"
    assert items[1].asset_key == "data"
    assert items[1].href == "https://x/data.tif"


def test_find_items_falls_back_to_raster_asset(client, monkeypatch):
    raw = {
        "features": [
            {
                "id": "item2",
                "assets": {
                    "elevation": {"href": "https://x/elev.tif", "type": "image/tiff"},
                },
            }
        ]
    }
    monkeypatch.setattr(client, "get_sas_token", lambda c: "T")
    monkeypatch.setattr(client, "search_items", lambda *a, **k: raw["features"])

    items = client.find_items("nasadem", (0, 0, 1, 1), asset_key="missing")
    assert len(items) == 1
    assert items[0].asset_key == "elevation"


# ------------------------------------------------------------ misc helpers
def test_safe_filename():
    assert _safe_filename("https://pc/Some Path/Weird~Name.tif?token=1") == "Weird_Name.tif"
    assert _safe_filename("https://pc/noext") == "noext.tif"


# ------------------------------------------------------------------- retry
def test_get_json_retries_transient_then_succeeds(client, monkeypatch):
    calls = {"n": 0}

    def fake_urlopen(req, timeout=None):
        calls["n"] += 1
        if calls["n"] < 3:
            raise _http_error(503)
        return _FakeResponse(b'{"token": "t"}')

    monkeypatch.setattr(pc_mod.urllib.request, "urlopen", fake_urlopen)
    monkeypatch.setattr(pc_mod, "_sleep", lambda s: None)

    assert client._http_get_json("http://pc/x") == {"token": "t"}
    assert calls["n"] == 3, "503 must be retried until success"


def test_get_json_does_not_retry_404(client, monkeypatch):
    calls = {"n": 0}

    def fake_urlopen(req, timeout=None):
        calls["n"] += 1
        raise _http_error(404)

    monkeypatch.setattr(pc_mod.urllib.request, "urlopen", fake_urlopen)
    monkeypatch.setattr(pc_mod, "_sleep", lambda s: None)

    with pytest.raises(PCError):
        client._http_get_json("http://pc/x")
    assert calls["n"] == 1, "404 is permanent — no retry"


def test_get_json_gives_up_after_attempts(client, monkeypatch):
    calls = {"n": 0}

    def fake_urlopen(req, timeout=None):
        calls["n"] += 1
        raise urllib.error.URLError("connection refused")

    monkeypatch.setattr(pc_mod.urllib.request, "urlopen", fake_urlopen)
    monkeypatch.setattr(pc_mod, "_sleep", lambda s: None)

    with pytest.raises(PCError):
        client._http_get_json("http://pc/x")
    assert calls["n"] == client.retry_attempts


def test_post_json_retries_network_errors(client, monkeypatch):
    calls = {"n": 0}

    def fake_urlopen(req, timeout=None):
        calls["n"] += 1
        if calls["n"] == 1:
            raise urllib.error.URLError("timeout")
        return _FakeResponse(b'{"features": []}')

    monkeypatch.setattr(pc_mod.urllib.request, "urlopen", fake_urlopen)
    monkeypatch.setattr(pc_mod, "_sleep", lambda s: None)

    body = client._http_post_json("http://pc/search", {"bbox": [0, 0, 1, 1]})
    assert body == {"features": []}
    assert calls["n"] == 2


# --------------------------------------------------------- download_to_file
def test_download_to_file_streams_content(tmp_path, monkeypatch):
    monkeypatch.setattr(
        pc_mod.urllib.request,
        "urlopen",
        lambda req, timeout=None: _FakeResponse(b"TIFF-BYTES"),
    )

    dest = tmp_path / "tile.tif"
    out = download_to_file("https://pc/tile.tif", str(dest))

    assert out == str(dest)
    assert dest.read_bytes() == b"TIFF-BYTES"
    assert not (tmp_path / "tile.tif.part").exists(), "temp file must be renamed"


def test_download_to_file_leaves_no_part_on_failure(tmp_path, monkeypatch):
    def fake_urlopen(req, timeout=None):
        raise urllib.error.URLError("network down")

    monkeypatch.setattr(pc_mod.urllib.request, "urlopen", fake_urlopen)
    monkeypatch.setattr(pc_mod, "_sleep", lambda s: None)

    with pytest.raises(PCError):
        download_to_file(
            "https://pc/tile.tif", str(tmp_path / "tile.tif"),
            attempts=2, backoff_seconds=0,
        )
    assert list(tmp_path.iterdir()) == [], ".part file must be cleaned up"


def test_download_to_file_recovers_after_transient_errors(tmp_path, monkeypatch):
    calls = {"n": 0}

    def fake_urlopen(req, timeout=None):
        calls["n"] += 1
        if calls["n"] < 2:
            raise _http_error(429)
        return _FakeResponse(b"OK")

    monkeypatch.setattr(pc_mod.urllib.request, "urlopen", fake_urlopen)
    monkeypatch.setattr(pc_mod, "_sleep", lambda s: None)

    dest = tmp_path / "tile.tif"
    download_to_file("https://pc/tile.tif", str(dest), backoff_seconds=0)
    assert dest.read_bytes() == b"OK"
    assert calls["n"] == 2


def test_download_to_file_cancels_mid_stream(tmp_path, monkeypatch):
    from dem_comparator.core.orchestrator import OrchestratorCancelled

    monkeypatch.setattr(
        pc_mod.urllib.request,
        "urlopen",
        lambda req, timeout=None: _FakeResponse(b"X" * 4096),
    )

    calls = {"n": 0}

    def is_cancelled() -> bool:
        calls["n"] += 1
        # False for the pre-flight and first loop check; True after the
        # first chunk has been written.
        return calls["n"] > 2

    dest = tmp_path / "tile.tif"
    with pytest.raises(OrchestratorCancelled):
        download_to_file(
            "https://pc/tile.tif", str(dest), is_cancelled=is_cancelled
        )

    assert not dest.exists()
    assert not (tmp_path / "tile.tif.part").exists(), ".part must be removed"
