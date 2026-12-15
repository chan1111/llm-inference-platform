import pytest

from gateway.auth import ApiKeyStore, QuotaExceeded, QuotaManager, Tenant
from gateway.router import Backend, NoHealthyBackend, Router
from gateway.scheduler import TrafficClass


def test_least_loaded_routing():
    a, b = Backend("a", "http://a"), Backend("b", "http://b")
    a.in_flight = 3
    router = Router([a, b], strategy="least_loaded")
    assert router.choose().name == "b"


def test_prefix_hash_is_sticky_and_falls_back_when_overloaded():
    a, b = Backend("a", "http://a"), Backend("b", "http://b")
    router = Router([a, b], strategy="prefix_hash", overload_factor=2.0)
    first = router.choose("same system prompt ...")
    assert router.choose("same system prompt ...") is first
    first.in_flight = 100
    other = b if first is a else a
    other.in_flight = 0
    assert router.choose("same system prompt ...") is other


def test_no_healthy_backend():
    router = Router([Backend("a", "http://a", healthy=False)])
    with pytest.raises(NoHealthyBackend):
        router.choose()


def test_api_key_store_and_quota():
    store = ApiKeyStore.from_json(
        '{"sk-1": {"tenant": "team-a", "traffic_class": "batch",'
        ' "requests_per_minute": 2, "token_budget": 10}}'
    )
    tenant = store.authenticate("Bearer sk-1")
    assert tenant.name == "team-a"
    assert tenant.traffic_class is TrafficClass.BATCH
    assert store.authenticate("Bearer wrong") is None
    assert store.authenticate(None) is None

    quotas = QuotaManager()
    quotas.check_request(tenant)
    quotas.check_request(tenant)
    with pytest.raises(QuotaExceeded):
        quotas.check_request(tenant)


def test_token_budget():
    tenant = Tenant("t", token_budget=5)
    quotas = QuotaManager()
    quotas.check_request(tenant)
    quotas.record_tokens(tenant, 5)
    with pytest.raises(QuotaExceeded):
        quotas.check_request(tenant)
