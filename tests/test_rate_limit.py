"""The shared limiter must not overshoot the tier limit under concurrency."""
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

from fastapi import HTTPException

from cps_backend.services import rate_limit
from cps_backend.services.tiers import Tier


def test_concurrent_pro_requests_cannot_exceed_300(client, monkeypatch):
    monkeypatch.setattr(rate_limit, "time", SimpleNamespace(monotonic=lambda: 1000.0))

    def attempt(_):
        try:
            rate_limit.check_rate_limit("tenant:concurrency-test", Tier.PRO)
            return 200
        except HTTPException as exc:
            return exc.status_code

    with ThreadPoolExecutor(max_workers=16) as executor:
        results = list(executor.map(attempt, range(400)))
    assert results.count(200) == 300
    assert results.count(429) == 100
    assert len(rate_limit._request_log["tenant:concurrency-test"]) == 300
