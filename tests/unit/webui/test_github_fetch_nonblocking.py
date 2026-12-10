"""Tests that the GitHub releases fetch does not stall the event loop.

The blocking ``requests.get()`` inside ``_fetch_github_releases`` was called
directly from three coroutines. On a BeagleBone Black that froze the whole
application — MQTT, GPIO handling and the web server — for 23.3 s during
startup, and again on every periodic check.
"""

from __future__ import annotations

import asyncio
import time

import pytest

from boneio.webui.routes import update as update_routes


@pytest.fixture(autouse=True)
def _clear_cache():
    """Reset the module-level releases cache around each test."""
    update_routes._GITHUB_RELEASES_CACHE["data"] = None
    update_routes._GITHUB_RELEASES_CACHE["fetched_at"] = 0.0
    yield
    update_routes._GITHUB_RELEASES_CACHE["data"] = None
    update_routes._GITHUB_RELEASES_CACHE["fetched_at"] = 0.0


@pytest.mark.asyncio
async def test_slow_fetch_does_not_block_the_event_loop(monkeypatch) -> None:
    """A slow network call must not prevent other tasks from running."""
    blocking_duration = 0.4

    def slow_fetch(repo="boneIO-eu/app_black"):
        time.sleep(blocking_duration)  # stands in for DNS + TLS + JSON parse
        return [{"tag_name": "v1.5.0", "prerelease": False, "published_at": "x"}], None

    monkeypatch.setattr(update_routes, "_fetch_github_releases", slow_fetch)

    ticks = 0

    async def heartbeat() -> None:
        """Represents MQTT/GPIO work that must keep running."""
        nonlocal ticks
        while True:
            ticks += 1
            await asyncio.sleep(0.02)

    beat = asyncio.create_task(heartbeat())
    try:
        releases, error = await update_routes._fetch_github_releases_async()
    finally:
        beat.cancel()
        await asyncio.gather(beat, return_exceptions=True)

    assert error is None
    assert releases and releases[0]["tag_name"] == "v1.5.0"
    # Blocking the loop would have left ticks at 1. Allow generous slack for
    # slow CI, but require clear evidence of concurrency.
    assert ticks > 5, f"event loop appears blocked (ticks={ticks})"


@pytest.mark.asyncio
async def test_cache_hit_is_answered_without_a_thread(monkeypatch) -> None:
    """Cached results short-circuit before to_thread, avoiding pointless churn."""
    update_routes._GITHUB_RELEASES_CACHE["data"] = [{"tag_name": "v1.4.0"}]
    update_routes._GITHUB_RELEASES_CACHE["fetched_at"] = time.monotonic()

    def explode(repo="boneIO-eu/app_black"):
        raise AssertionError("must not be called on a cache hit")

    monkeypatch.setattr(update_routes, "_fetch_github_releases", explode)

    releases, error = await update_routes._fetch_github_releases_async()

    assert error is None
    assert releases == [{"tag_name": "v1.4.0"}]


@pytest.mark.asyncio
async def test_errors_propagate_from_the_worker_thread(monkeypatch) -> None:
    """Failure handling is unchanged by the thread hop."""

    def failing_fetch(repo="boneIO-eu/app_black"):
        return None, "GitHub API request failed: boom"

    monkeypatch.setattr(update_routes, "_fetch_github_releases", failing_fetch)

    releases, error = await update_routes._fetch_github_releases_async()

    assert releases is None
    assert error == "GitHub API request failed: boom"


class _Response:
    def __init__(self, payload, status_code=200):
        self._payload = payload
        self.status_code = status_code
        self.text = str(payload)

    def json(self):
        return self._payload


def _github(monkeypatch, page, latest, latest_status=200) -> dict:
    """Answer the releases page and /releases/latest; record the page params."""
    import requests

    seen: dict = {}

    def fake_get(url, params=None, timeout=None):
        if url.endswith("/latest"):
            return _Response(latest, latest_status)
        seen["params"] = params
        return _Response(page)

    monkeypatch.setattr(requests, "get", fake_get)
    return seen


def test_latest_stable_is_kept_when_dev_releases_fill_the_page(monkeypatch) -> None:
    """A short page of dev prereleases must not hide the stable update."""
    dev = [{"tag_name": f"v1.7.0.dev{n}", "prerelease": True} for n in range(10, 0, -1)]
    seen = _github(monkeypatch, list(dev), {"tag_name": "v1.6.7", "prerelease": False})

    releases, error = update_routes._fetch_github_releases()

    assert error is None
    assert seen["params"] == {"per_page": 10}
    assert [r["tag_name"] for r in releases] == [r["tag_name"] for r in dev] + ["v1.6.7"]


def test_latest_stable_already_on_the_page_is_not_repeated(monkeypatch) -> None:
    page = [{"tag_name": "v1.6.7"}, {"tag_name": "v1.6.6"}]
    _github(monkeypatch, page, {"tag_name": "v1.6.7"})

    releases, _ = update_routes._fetch_github_releases()

    assert [r["tag_name"] for r in releases] == ["v1.6.7", "v1.6.6"]


def test_no_stable_release_yet_is_not_an_error(monkeypatch) -> None:
    _github(monkeypatch, [{"tag_name": "v1.7.0.dev1"}], {"message": "Not Found"}, 404)

    releases, error = update_routes._fetch_github_releases()

    assert error is None
    assert [r["tag_name"] for r in releases] == ["v1.7.0.dev1"]


def test_a_failed_latest_request_is_not_cached_as_a_full_list(monkeypatch) -> None:
    """Caching the page alone would hide the stable update for the TTL."""
    _github(monkeypatch, [{"tag_name": "v1.7.0.dev1"}], {"message": "rate limited"}, 403)

    releases, error = update_routes._fetch_github_releases()

    assert releases is None and "rate limited" in error
    assert update_routes._GITHUB_RELEASES_CACHE["data"] is None


def test_cache_keeps_only_what_the_callers_read(monkeypatch) -> None:
    """A page of 100 releases is 3 MB of JSON, 23 MB once parsed: dev release
    notes carry the whole changelog. Kept as is, it sat in the cache between
    checks and every 4-hourly check left the process megabytes bigger.
    """
    release = {
        "tag_name": "v1.7.0",
        "prerelease": False,
        "html_url": "https://example/v1.7.0",
        "published_at": "2026-12-10T00:00:00Z",
        "name": "1.7.0",
        "body": "x" * 100_000,
        "author": {"login": "someone"},
        "assets": [{"name": "boneio.whl"}],
    }

    _github(monkeypatch, [dict(release)], dict(release))

    releases, error = update_routes._fetch_github_releases()

    assert error is None
    assert releases == [
        {
            "tag_name": "v1.7.0",
            "prerelease": False,
            "html_url": "https://example/v1.7.0",
            "published_at": "2026-12-10T00:00:00Z",
            "name": "1.7.0",
            "body": "x" * 255,
        }
    ]
    assert update_routes._GITHUB_RELEASES_CACHE["data"] == releases

@pytest.mark.asyncio
async def test_concurrent_callers_share_one_fetch(monkeypatch) -> None:
    """The update page asks for the check and the version list at once.

    With the cache expired each went to GitHub on its own, and on a BeagleBone
    the two together outlasted the panel's timeout, which then said "network
    error" while a manual retry - answered from the cache - always worked.
    """
    calls = 0

    def fetch(repo="boneIO-eu/app_black"):
        nonlocal calls
        calls += 1
        time.sleep(0.2)
        releases = [{"tag_name": "v1.6.0"}]
        update_routes._GITHUB_RELEASES_CACHE["data"] = releases
        update_routes._GITHUB_RELEASES_CACHE["fetched_at"] = time.monotonic()
        return releases, None

    monkeypatch.setattr(update_routes, "_fetch_github_releases", fetch)

    results = await asyncio.gather(
        update_routes._fetch_github_releases_async(),
        update_routes._fetch_github_releases_async(),
        update_routes._fetch_github_releases_async(),
    )

    assert calls == 1
    assert all(releases == [{"tag_name": "v1.6.0"}] for releases, _ in results)


@pytest.mark.asyncio
async def test_a_failed_fetch_lets_the_next_caller_try(monkeypatch) -> None:
    outcomes = iter([(None, "GitHub API request failed: timeout"), ([{"tag_name": "v1"}], None)])
    monkeypatch.setattr(update_routes, "_fetch_github_releases", lambda repo="": next(outcomes))

    first = await update_routes._fetch_github_releases_async()
    second = await update_routes._fetch_github_releases_async()

    assert first[1] is not None
    assert second == ([{"tag_name": "v1"}], None)


def test_memory_is_handed_back_when_the_download_breaks(monkeypatch) -> None:
    """GitHub often times out mid-way through the 3 MB page; the part already
    read was left in the worker thread's arena like a full parse."""
    import requests

    trims: list[int] = []
    monkeypatch.setattr(update_routes, "_release_freed_memory", lambda: trims.append(1))

    def broken(url, params=None, timeout=None):
        raise requests.exceptions.ConnectionError("Read timed out.")

    monkeypatch.setattr(requests, "get", broken)

    releases, error = update_routes._fetch_github_releases()

    assert releases is None and "Read timed out" in error
    assert trims == [1]
