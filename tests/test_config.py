"""Configuration, freezing, env loading and secret redaction tests."""

import json

import pytest

from omar_core import Config, deep_merge, freeze
from omar_core.config import FrozenDict, load_env, load_json_file
from omar_core.errors import ConfigurationError
from omar_core.health import HealthComponent, HealthReport, HealthStatus, worst_status
from omar_core.redaction import REDACTED, is_secret_key, redact


class TestFreeze:
    def test_freeze_recursive(self):
        frozen = freeze({"a": {"b": [1, {"c": 2}]}})
        assert isinstance(frozen, FrozenDict)
        assert isinstance(frozen["a"], FrozenDict)
        assert isinstance(frozen["a"]["b"], tuple)
        assert frozen["a"]["b"][1]["c"] == 2

    def test_frozen_immutable(self):
        frozen = freeze({"a": 1})
        with pytest.raises(TypeError):
            frozen["a"] = 2
        with pytest.raises(TypeError):
            frozen["b"] = 2
        with pytest.raises(TypeError):
            del frozen["a"]

    def test_to_dict_thaws(self):
        frozen = freeze({"a": {"b": 1}, "c": [1, 2]})
        mutable = frozen.to_dict()
        mutable["a"]["b"] = 99
        assert frozen["a"]["b"] == 1

    def test_mapping_interface(self):
        frozen = freeze({"x": 1, "y": 2})
        assert set(frozen) == {"x", "y"}
        assert len(frozen) == 2
        assert "x" in frozen
        assert frozen.get("zz") is None


class TestDeepMerge:
    def test_nested_merge(self):
        out = deep_merge({"a": {"x": 1, "y": 2}, "b": 1}, {"a": {"y": 3, "z": 4}})
        assert out == {"a": {"x": 1, "y": 3, "z": 4}, "b": 1}

    def test_non_dict_replaces(self):
        assert deep_merge({"a": {"x": 1}}, {"a": 5}) == {"a": 5}

    def test_does_not_mutate_inputs(self):
        base = {"a": {"x": 1}}
        override = {"a": {"y": 2}}
        deep_merge(base, override)
        assert base == {"a": {"x": 1}}
        assert override == {"a": {"y": 2}}


class TestJsonLoading:
    def test_load_valid_file(self, tmp_path):
        p = tmp_path / "config.json"
        p.write_text(json.dumps({"core": {"log_level": "DEBUG"}}))
        assert load_json_file(p) == {"core": {"log_level": "DEBUG"}}

    def test_missing_file(self, tmp_path):
        with pytest.raises(ConfigurationError) as exc:
            load_json_file(tmp_path / "nope.json")
        assert "not found" in str(exc.value)

    def test_invalid_json(self, tmp_path):
        p = tmp_path / "bad.json"
        p.write_text("{not json")
        with pytest.raises(ConfigurationError):
            load_json_file(p)

    def test_non_object_json(self, tmp_path):
        p = tmp_path / "list.json"
        p.write_text("[1,2]")
        with pytest.raises(ConfigurationError):
            load_json_file(p)


class TestEnvLoading:
    def test_env_mapping(self, monkeypatch):
        monkeypatch.setenv("OMAR_CORE__LOG_LEVEL", "DEBUG")
        monkeypatch.setenv("OMAR_MODULES__A__ENABLED", "true")
        data = load_env("OMAR_")
        assert data["core"]["log_level"] == "DEBUG"
        assert data["modules"]["a"]["enabled"] is True

    def test_json_values_parsed(self, monkeypatch):
        monkeypatch.setenv("OMAR_CORE__MAX_MODULES", "42")
        assert load_env()["core"]["max_modules"] == 42

    def test_string_values_kept(self, monkeypatch):
        monkeypatch.setenv("OMAR_CORE__LOG_LEVEL", "NOT_A_JSON_TOKEN")
        assert load_env()["core"]["log_level"] == "NOT_A_JSON_TOKEN"

    def test_other_prefixes_ignored(self, monkeypatch):
        monkeypatch.setenv("OTHER_SECRET", "x")
        assert "other_secret" not in str(load_env("OMAR_")).lower()


class TestConfig:
    def test_load_with_overrides(self, monkeypatch):
        monkeypatch.setenv("OMAR_CORE__LOG_LEVEL", "DEBUG")
        cfg = Config.load(overrides={"core": {"log_level": "WARNING", "max_modules": 5}})
        assert cfg.get("core.log_level") == "WARNING"  # override wins
        assert cfg.get("core.max_modules") == 5

    def test_dotted_get_and_default(self):
        cfg = Config({"a": {"b": {"c": 7}}})
        assert cfg.get("a.b.c") == 7
        assert cfg.get("a.b.missing", "fallback") == "fallback"
        assert cfg.get("totally.absent") is None

    def test_module_config_subtree(self):
        cfg = Config({"modules": {"mod.a": {"tier": "gold"}}})
        sub = cfg.module_config("mod.a")
        assert sub["tier"] == "gold"
        assert dict(cfg.module_config("mod.b")) == {}

    def test_config_immutable(self):
        cfg = Config({"x": 1})
        with pytest.raises(TypeError):
            cfg.x = 2

    def test_missing_explicit_path_raises(self, tmp_path):
        with pytest.raises(ConfigurationError):
            Config.load(path=tmp_path / "absent.json", env=False)

    def test_as_dict_redacted_by_default(self):
        cfg = Config({"db": {"password": "hunter2"}, "level": "info"})
        d = cfg.as_dict()
        assert d["db"]["password"] == REDACTED
        assert d["level"] == "info"

    def test_as_dict_raw_when_requested(self):
        cfg = Config({"db": {"password": "hunter2"}})
        assert cfg.as_dict(redacted=False)["db"]["password"] == "hunter2"


class TestRedaction:
    @pytest.mark.parametrize(
        "key",
        ["password", "apiKey", "api_key", "SECRET", "access_token",
         "credential", "private_key", "authorization", "session_id"],
    )
    def test_secret_keys_detected(self, key):
        assert is_secret_key(key)

    @pytest.mark.parametrize("key", ["host", "port", "log_level", "module"])
    def test_normal_keys_pass(self, key):
        assert not is_secret_key(key)

    def test_redact_nested(self):
        out = redact(
            {
                "db": {"password": "p", "host": "h"},
                "tokens": ["t1", "t2"],
                "list": [{"api_key": "k"}, {"ok": 1}],
            }
        )
        assert out["db"]["password"] == REDACTED
        assert out["db"]["host"] == "h"
        assert out["list"][0]["api_key"] == REDACTED
        assert out["list"][1]["ok"] == 1

    def test_redact_non_string_secret_value(self):
        assert redact({"secret": 12345})["secret"] == REDACTED

    def test_redact_passes_scalars(self):
        assert redact("plain") == "plain"
        assert redact(42) == 42
        assert redact(None) is None

    def test_redact_unknown_types_repr(self):
        class Weird:
            pass

        out = redact({"v": Weird()})
        assert isinstance(out["v"], str)


class TestHealth:
    def test_worst_status_ranking(self):
        assert (
            worst_status([HealthStatus.OK, HealthStatus.DEGRADED])
            is HealthStatus.DEGRADED
        )
        assert (
            worst_status([HealthStatus.FAILED, HealthStatus.DEGRADED])
            is HealthStatus.FAILED
        )
        assert worst_status([]) is HealthStatus.UNKNOWN
        assert worst_status([HealthStatus.OK]) is HealthStatus.OK

    def test_report_component_lookup_and_dict(self):
        report = HealthReport(
            status=HealthStatus.DEGRADED,
            components=(
                HealthComponent("core", HealthStatus.DEGRADED, "state=DEGRADED"),
                HealthComponent("services", HealthStatus.OK, details={"total": 3}),
            ),
        )
        assert report.component("core").status is HealthStatus.DEGRADED
        assert report.component("nope") is None
        assert report.ok is False
        d = report.as_dict()
        assert d["status"] == "DEGRADED"
        assert len(d["components"]) == 2

    def test_health_details_redacted(self):
        c = HealthComponent(
            "x", HealthStatus.OK, details={"api_token": "super-secret"}
        )
        assert c.as_dict()["details"]["api_token"] == REDACTED
