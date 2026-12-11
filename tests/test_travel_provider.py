"""Unit tests for the travel provider layer."""

from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from app.travel.provider import (
    AuthError,
    HereProvider,
    MockProvider,
    ProviderError,
    QuotaExceeded,
    QuotaGuard,
    TravelEstimate,
    coordinate_fallback_estimate,
    depart_bucket,
    travel_cache_key,
)

JAKARTA = ZoneInfo("Asia/Jakarta")

# ------------------------------------------------------------------ #
# QuotaGuard                                                           #
# ------------------------------------------------------------------ #


def test_quota_guard_allows_within_limit():
    guard = QuotaGuard(monthly_limit=10)
    guard.record(5)
    guard.check(1)  # should not raise


def test_quota_guard_raises_when_exceeded():
    guard = QuotaGuard(monthly_limit=3)
    guard.record(3)
    with pytest.raises(QuotaExceeded):
        guard.check(1)


def test_quota_guard_resets_on_new_month(monkeypatch):
    guard = QuotaGuard(monthly_limit=1)
    guard._month = "2026-01"
    guard._count = 1
    # Simulate month roll-over by patching datetime.now inside the module.
    import app.travel.provider as mod

    class _FakeNow:
        def strftime(self, fmt):
            return "2026-02"

    monkeypatch.setattr(mod, "datetime", type("FakeDT", (), {"now": staticmethod(lambda tz=None: _FakeNow())}))
    guard._roll()
    assert guard._count == 0


# ------------------------------------------------------------------ #
# depart_bucket                                                        #
# ------------------------------------------------------------------ #


def test_depart_bucket_rounds_down():
    dt = datetime(2026, 10, 25, 7, 47, 30, tzinfo=JAKARTA)
    bucketed = depart_bucket(dt, minutes=15)
    assert bucketed.minute == 45
    assert bucketed.second == 0


def test_depart_bucket_exact_boundary():
    dt = datetime(2026, 10, 25, 8, 0, 0, tzinfo=JAKARTA)
    bucketed = depart_bucket(dt, minutes=15)
    assert bucketed.minute == 0


# ------------------------------------------------------------------ #
# travel_cache_key                                                     #
# ------------------------------------------------------------------ #


def test_travel_cache_key_is_deterministic():
    dt = datetime(2026, 10, 25, 7, 50, tzinfo=JAKARTA)
    key1 = travel_cache_key((-6.2, 106.8), (-6.1, 106.9), "motor", dt)
    key2 = travel_cache_key((-6.2, 106.8), (-6.1, 106.9), "motor", dt)
    assert key1 == key2


def test_travel_cache_key_differs_by_mode():
    dt = datetime(2026, 10, 25, 7, 0, tzinfo=JAKARTA)
    k1 = travel_cache_key((-6.2, 106.8), (-6.1, 106.9), "motor", dt)
    k2 = travel_cache_key((-6.2, 106.8), (-6.1, 106.9), "mobil", dt)
    assert k1 != k2


def test_duration_minutes_rounds_up_partial_minutes():
    assert TravelEstimate(61, None, "test").duration_minutes == 2


def test_coordinate_fallback_uses_route_distance_and_mode():
    result = coordinate_fallback_estimate((-6.2, 106.8), (-6.1, 106.9), "jalan kaki")
    assert result.provider == "local-fallback"
    assert result.distance_m is not None
    assert result.duration_minutes > 1


# ------------------------------------------------------------------ #
# MockProvider                                                         #
# ------------------------------------------------------------------ #


def test_mock_provider_geocode():
    provider = MockProvider()
    result = provider.geocode("Jl. Sudirman, Jakarta")
    assert isinstance(result.lat, float)
    assert isinstance(result.lng, float)


def test_mock_provider_estimate_motor():
    provider = MockProvider()
    depart = datetime(2026, 10, 25, 6, 50, tzinfo=JAKARTA)
    result = provider.estimate((-6.2, 106.8), (-6.1, 106.9), "motor", depart)
    assert isinstance(result, TravelEstimate)
    assert result.provider == "mock"
    assert result.duration_minutes == 45


def test_mock_provider_estimate_transit():
    provider = MockProvider()
    depart = datetime(2026, 10, 25, 6, 50, tzinfo=JAKARTA)
    result = provider.estimate((-6.2, 106.8), (-6.1, 106.9), "transportasi umum", depart)
    assert result.duration_minutes == 70


# ------------------------------------------------------------------ #
# HereProvider — auth and quota (no real network calls)               #
# ------------------------------------------------------------------ #


def test_here_provider_requires_key():
    with pytest.raises(AuthError):
        HereProvider("")


def test_here_provider_quota_exceeded(monkeypatch):
    guard = QuotaGuard(monthly_limit=0)
    provider = HereProvider("fake-key", quota=guard)
    with pytest.raises(QuotaExceeded):
        provider.geocode("Jakarta")


def test_here_provider_auth_error_on_401(monkeypatch):
    """Simulate 401 response from HERE."""
    import httpx

    class _FakeResp:
        status_code = 401

        def json(self):
            return {}

    class _FakeClient:
        def get(self, url, params=None):
            return _FakeResp()

    provider = HereProvider("fake-key", client=_FakeClient())
    with pytest.raises(AuthError):
        provider.geocode("test")


def test_here_provider_no_items_raises(monkeypatch):
    """HERE returns empty items → ProviderError."""
    import httpx

    class _FakeResp:
        status_code = 200

        def json(self):
            return {"items": []}

    class _FakeClient:
        def get(self, url, params=None):
            return _FakeResp()

    provider = HereProvider("fake-key", client=_FakeClient())
    with pytest.raises(ProviderError):
        provider.geocode("nowhere")


def test_here_provider_estimate_parses_duration(monkeypatch):
    """HERE routing response → TravelEstimate."""

    class _FakeResp:
        status_code = 200

        def json(self):
            return {
                "routes": [
                    {
                        "sections": [
                            {"summary": {"duration": 2700, "length": 15000}}
                        ]
                    }
                ]
            }

    class _FakeClient:
        def get(self, url, params=None):
            return _FakeResp()

    provider = HereProvider("fake-key", client=_FakeClient())
    depart = datetime(2026, 10, 25, 6, 50, tzinfo=JAKARTA)
    result = provider.estimate((-6.2, 106.8), (-6.1, 106.9), "motor", depart)
    assert result.duration_sec == 2700
    assert result.duration_minutes == 45
    assert result.distance_m == 15000
    assert result.provider == "here"


def test_here_provider_walking_requests_wego_speed():
    class _FakeResp:
        status_code = 200

        def json(self):
            return {
                "routes": [
                    {"sections": [{"summary": {"duration": 7067, "length": 10380}}]}
                ]
            }

    requested = {}

    class _FakeClient:
        def get(self, url, params=None):
            requested.update(params or {})
            return _FakeResp()

    provider = HereProvider("fake-key", client=_FakeClient())
    depart = datetime(2026, 11, 5, 10, 30, tzinfo=JAKARTA)
    result = provider.estimate((-6.3669, 106.8329), (-6.3069, 106.8733), "jalan kaki", depart)

    assert requested["transportMode"] == "pedestrian"
    assert requested["pedestrian[speed]"] == "1.5"
    assert result.duration_minutes == 118
    assert result.distance_m == 10380


def test_here_provider_transit_excludes_waiting_and_uses_the_fastest_journey():
    class _FakeResp:
        status_code = 200

        def json(self):
            return {
                "routes": [
                    {
                        "sections": [
                            {
                                "departure": {"time": "2026-11-05T04:28:00+07:00"},
                                "arrival": {"time": "2026-11-05T05:51:00+07:00"},
                            }
                        ]
                    },
                    {
                        "sections": [
                            {
                                "departure": {"time": "2026-11-05T04:28:00+07:00"},
                                "arrival": {"time": "2026-11-05T05:46:00+07:00"},
                            }
                        ]
                    },
                    {
                        "sections": [
                            {
                                "departure": {"time": "2026-11-05T05:23:00+07:00"},
                                "arrival": {"time": "2026-11-05T06:52:00+07:00"},
                            }
                        ]
                    },
                ]
            }

    class _FakeClient:
        def get(self, url, params=None):
            return _FakeResp()

    provider = HereProvider("fake-key", client=_FakeClient())
    depart = datetime(2026, 11, 5, 2, 0, tzinfo=JAKARTA)
    result = provider.estimate(
        (-6.2, 106.8), (-6.1, 106.9), "transportasi umum", depart
    )

    assert result.duration_sec == 78 * 60
    assert result.duration_minutes == 78
    assert result.provider == "here"
