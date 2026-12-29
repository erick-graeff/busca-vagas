import json
from pathlib import Path

import pytest

from busca_vagas.bootstrap import build_search
from busca_vagas.config.loader import ConfigError, load_config

ROOT = Path(__file__).parent.parent
BASE = {"filter": {"required": [{"name": "P", "terms": ["python"]}]}, "profiles": {"a": {}}}


def write(tmp_path, **overrides) -> Path:
    cfg = tmp_path / "c.json"
    cfg.write_text(json.dumps({**BASE, **overrides}))
    return cfg


def test_example_config_is_valid():
    config = load_config(ROOT / "config.example.json")
    assert config.sources[0].type == "lever"
    assert config.match.resume == ROOT / "curriculo.md"  # relativo à pasta da config
    build_search(config)  # monta sem match (não exige currículo)


def test_unknown_profile(tmp_path):
    cfg = write(tmp_path, sources=[{"type": "lever", "company": "x", "profile": "b"}])
    with pytest.raises(ConfigError, match="perfil 'b'"):
        load_config(cfg)


def test_unknown_source_type(tmp_path):
    cfg = write(tmp_path, sources=[{"type": "indeed", "profile": "a"}])
    with pytest.raises(ConfigError, match="tipo de fonte 'indeed' desconhecido"):
        build_search(load_config(cfg))


def test_match_requires_resume(tmp_path):
    config = load_config(ROOT / "config.example.json")
    config.match.resume = tmp_path / "nao_existe.md"
    with pytest.raises(ConfigError, match="currículo não encontrado"):
        build_search(config, match=True)


def test_telegram_credentials_only_required_with_notify(tmp_path, monkeypatch):
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
    monkeypatch.delenv("TELEGRAM_CHAT_ID", raising=False)
    cfg = write(
        tmp_path,
        sources=[{"type": "lever", "company": "x", "profile": "a"}],
        notifiers=[{"type": "telegram"}],
    )
    config = load_config(cfg)
    build_search(config)  # sem --notify, não exige credenciais
    with pytest.raises(ConfigError, match="token e chat_id"):
        build_search(config, notify=True)
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "t")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "1")
    build_search(config, notify=True)


def test_disabled_notifier_is_ignored(tmp_path):
    from busca_vagas.bootstrap import build_failure_alert

    telegram = {"type": "telegram", "token": "t", "chat_id": "1"}
    notion = {"type": "notion", "token": "t", "jobs_database_id": "0" * 32}
    source = {"type": "lever", "company": "x", "profile": "a"}
    cfg = write(tmp_path, sources=[source], notifiers=[{**telegram, "enabled": False}, notion])
    config = load_config(cfg)
    assert [type(n).__name__ for n in build_search(config, notify=True)._notifiers] == ["NotionNotifier"]
    assert build_failure_alert(config, cfg) is None  # os avisos de falha também param


def test_invalid_json_points_to_line(tmp_path):
    cfg = tmp_path / "c.json"
    cfg.write_text('{\n  "data_dir": "data",\n  "filter": {,}\n}')
    with pytest.raises(ConfigError, match="JSON inválido na linha 3"):
        load_config(cfg)


def test_schema_file_is_up_to_date():
    from busca_vagas.config.schema import json_schema

    committed = json.loads((ROOT / "config.schema.json").read_text(encoding="utf-8"))
    assert committed == json_schema(), "rode: uv run busca-vagas schema > config.schema.json"


def test_failure_alert_skips_notion(tmp_path, monkeypatch):
    from busca_vagas.bootstrap import build_failure_alert

    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "t")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "1")
    cfg = write(
        tmp_path,
        sources=[{"type": "lever", "company": "x", "profile": "a"}],
        notifiers=[
            {"type": "telegram"},
            {"type": "notion", "token": "ntn_x", "jobs_database_id": "11111111222233334444555555555555"},
        ],
    )
    config = load_config(cfg)
    build_search(config, notify=True)  # o notion monta sem acessar a rede
    alert = build_failure_alert(config, cfg)
    assert [type(n).__name__ for n in alert._notifiers] == ["TelegramNotifier"]


def test_discovered_companies_become_sources(tmp_path):
    from busca_vagas.adapters.outbound.storage.json_store import JsonStore

    store = JsonStore(tmp_path / "data")
    for platform, company in (("lever", "x"), ("ashby", "nova")):  # lever:x já está em sources
        store.set("companies", f"{platform}:{company}", {"platform": platform, "company": company})
    options = {"sources": [{"type": "lever", "company": "x", "profile": "a"}]}
    service = build_search(load_config(write(tmp_path, **options, discover={"profile": "a"})))
    assert [(s.source.name, s.discovered) for s in service._sources] == [
        ("lever:x", False),
        ("ashby:nova", True),
    ]
    assert len(build_search(load_config(write(tmp_path, **options)))._sources) == 1  # sem a seção
    with pytest.raises(ConfigError, match="discover usa o perfil"):
        load_config(write(tmp_path, **options, discover={"profile": "zzz"}))


def test_notion_source_uses_the_notifier_base(tmp_path):
    source = {"type": "notion", "profile": "a"}
    with pytest.raises(ConfigError, match="exige um notificador 'notion'"):
        build_search(load_config(write(tmp_path, sources=[source])))
    notion = {"type": "notion", "token": "ntn_x", "jobs_database_id": "11111111222233334444555555555555"}
    service = build_search(load_config(write(tmp_path, sources=[source], notifiers=[notion])))
    assert [s.source.name for s in service._sources] == ["notion:triagem"]


def test_listed_companies_become_sources_without_the_scan(tmp_path):
    from busca_vagas.adapters.outbound.storage.json_store import JsonStore

    store = JsonStore(tmp_path / "data")
    store.set("companies", "ashby:nova", {"platform": "ashby", "company": "nova"})
    discover = {"profile": "a", "companies": {"inhire": ["dock", "x"], "ashby": ["nova"]}}
    sources = [{"type": "inhire", "company": "x", "profile": "a"}]
    service = build_search(load_config(write(tmp_path, sources=sources, discover=discover)))
    assert [(s.source.name, s.discovered) for s in service._sources] == [
        ("inhire:x", False),  # a de `sources` vale mais
        ("ashby:nova", True),
        ("inhire:dock", True),
    ]
    with pytest.raises(ConfigError):
        load_config(write(tmp_path, discover={"profile": "a", "companies": {"inhire": ["../x"]}}))
