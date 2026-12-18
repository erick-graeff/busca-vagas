import pytest
import requests

from busca_vagas.adapters.outbound import discovery
from busca_vagas.adapters.outbound.discovery import AggregatorDirectory, BoardProber, Pacer
from busca_vagas.adapters.outbound.storage.lock import file_lock
from busca_vagas.application.ports.discovery import DiscoveryError


def _respond(monkeypatch, *responses):
    """Cada item: (status, json). Devolve a lista de chamadas (url, params)."""
    calls, queue = [], list(responses)

    def get(url, **kw):
        calls.append((url, kw.get("params")))
        status, data = queue.pop(0)
        response = requests.Response()
        response.status_code = status
        response.headers["Retry-After"] = "7"
        response.json = lambda: data
        return response

    monkeypatch.setattr(requests, "get", get)
    return calls


def test_directory_keeps_only_valid_slugs(monkeypatch):
    _respond(monkeypatch, (200, ["acme", "Foo%20Bar", "../etc", "a/b", 3, ""]), (200, {"x": 1}), (404, None))
    directory = AggregatorDirectory()
    assert directory.companies("ashby") == ["acme", "Foo Bar"]
    with pytest.raises(DiscoveryError, match="formato"):
        directory.companies("ashby")
    with pytest.raises(DiscoveryError):
        directory.companies("ashby")


def test_prober_light_request_404_and_429(monkeypatch):
    slept = []
    monkeypatch.setattr(discovery.time, "sleep", slept.append)
    job = {"id": 1, "title": "Dev", "location": {"name": "Remote - Brazil"}}
    calls = _respond(monkeypatch, (200, {"jobs": [job]}), (404, None), (429, None), (200, []), (500, None))
    prober = BoardProber(delay=0)
    [posting] = prober.probe("greenhouse", "acme")
    assert posting.country == "BR" and posting.description == ""
    assert calls[0][1] is None  # sem content=true
    assert prober.probe("lever", "fechou") is None
    assert prober.probe("lever", "limite") == []
    assert slept == [pytest.approx(7, abs=0.1)]
    monkeypatch.setattr(prober, "_pacers", {"lever": Pacer(0)})
    with pytest.raises(DiscoveryError):
        prober.probe("lever", "quebrou")


def test_file_lock_is_exclusive_and_released(tmp_path):
    path = tmp_path / "data" / "x.lock"
    with file_lock(path) as first, file_lock(path) as second:
        assert first and not second
    with file_lock(path) as again:
        assert again


def test_pacer_spaces_out_starts(monkeypatch):
    slept = []
    monkeypatch.setattr(discovery.time, "monotonic", lambda: 100.0)
    monkeypatch.setattr(discovery.time, "sleep", slept.append)
    pacer = Pacer(0.5)
    for _ in range(3):
        pacer.wait()
    assert slept == [0.5, 1.0]  # reservas em sequência, mesmo com todas chegando juntas
    pacer.hold(10)
    pacer.wait()
    assert slept[-1] == 10
