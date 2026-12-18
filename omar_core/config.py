"""Configuration loading, merging and immutability for the core.

Sources (later wins): JSON file -> environment (``OMAR_`` prefix) ->
explicit overrides.  The merged result is deep-frozen so no component
can mutate shared configuration at runtime.  ``as_dict(redacted=True)``
masks secrets before the configuration is echoed into diagnostics.
"""

from __future__ import annotations

import json
import os
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from .errors import ConfigurationError
from .redaction import redact

DEFAULT_ENV_PREFIX = "OMAR_"


class FrozenDict(Mapping[str, Any]):
    """Immutable mapping view (mutation raises ``TypeError``)."""

    __slots__ = ("_data", "_hash")

    def __init__(self, data: dict[str, Any]) -> None:
        object.__setattr__(self, "_data", dict(data))
        object.__setattr__(self, "_hash", None)

    def __getitem__(self, key: str) -> Any:
        return self._data[key]

    def __iter__(self):
        return iter(self._data)

    def __len__(self) -> int:
        return len(self._data)

    def __setattr__(self, name, value):  # pragma: no cover - guard
        raise TypeError("FrozenDict is immutable")

    def __delattr__(self, name):  # pragma: no cover - guard
        raise TypeError("FrozenDict is immutable")

    def __hash__(self) -> int:
        h = object.__getattribute__(self, "_hash")
        if h is None:
            h = hash(tuple(sorted(self._data.items(), key=lambda kv: kv[0])))
            object.__setattr__(self, "_hash", h)
        return h

    def __repr__(self) -> str:  # pragma: no cover - debug helper
        return f"FrozenDict({self._data!r})"

    def to_dict(self) -> dict[str, Any]:
        """Mutable deep copy."""
        return _thaw(self)


def _thaw(obj: Any) -> Any:
    if isinstance(obj, Mapping):
        return {k: _thaw(v) for k, v in obj.items()}
    if isinstance(obj, tuple):
        return [_thaw(v) for v in obj]
    return obj


def freeze(obj: Any) -> Any:
    """Deep-freeze ``obj`` into ``FrozenDict`` / ``tuple`` structures."""
    if isinstance(obj, Mapping):
        return FrozenDict({str(k): freeze(v) for k, v in obj.items()})
    if isinstance(obj, (list, tuple)):
        return tuple(freeze(v) for v in obj)
    return obj


def deep_merge(base: Mapping[str, Any], override: Mapping[str, Any]) -> dict[str, Any]:
    """Recursively merge ``override`` onto ``base`` (new dict, no mutation)."""
    out: dict[str, Any] = dict(base)
    for key, value in override.items():
        existing = out.get(key)
        if isinstance(existing, Mapping) and isinstance(value, Mapping):
            out[key] = deep_merge(existing, value)
        else:
            out[key] = value
    return out


def load_json_file(path: str | Path) -> dict[str, Any]:
    p = Path(path)
    if not p.is_file():
        raise ConfigurationError(
            f"Configuration file not found: {p}",
            context={"path": str(p)},
        )
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ConfigurationError(
            f"Failed to load configuration file {p}: {exc}",
            context={"path": str(p)},
        ) from exc
    if not isinstance(data, dict):
        raise ConfigurationError(
            f"Configuration file must contain a JSON object: {p}",
            context={"path": str(p)},
        )
    return data


def load_env(prefix: str = DEFAULT_ENV_PREFIX) -> dict[str, Any]:
    """Load ``PREFIX_SECTION__KEY=value`` style environment variables.

    ``OMAR_CORE__LOG_LEVEL=DEBUG`` becomes ``{"core": {"log_level": "DEBUG"}}``.
    Values are parsed as JSON when possible (numbers, booleans, lists),
    otherwise kept as strings.  Only the variable *name* appears in
    errors — never the value (it may be a secret).
    """
    out: dict[str, Any] = {}
    for var, raw in os.environ.items():
        if not var.startswith(prefix):
            continue
        remainder = var[len(prefix) :]
        if not remainder:
            continue
        path = [seg.lower() for seg in remainder.split("__") if seg]
        if not path:
            continue
        try:
            value: Any = json.loads(raw)
        except json.JSONDecodeError:
            value = raw
        node = out
        for seg in path[:-1]:
            nxt = node.get(seg)
            if not isinstance(nxt, dict):
                nxt = {}
                node[seg] = nxt
            node = nxt
        node[path[-1]] = value
    return out


class Config:
    """Immutable merged configuration with dotted-path access."""

    __slots__ = ("_data",)

    def __init__(self, data: Mapping[str, Any]) -> None:
        object.__setattr__(self, "_data", freeze(dict(data)))

    def __setattr__(self, name, value):  # pragma: no cover - guard
        raise TypeError("Config is immutable")

    # -- construction -----------------------------------------------------
    @classmethod
    def load(
        cls,
        *,
        path: str | Path | None = None,
        env: bool = True,
        overrides: Mapping[str, Any] | None = None,
        prefix: str = DEFAULT_ENV_PREFIX,
    ) -> "Config":
        merged: dict[str, Any] = {}
        if path is not None:
            merged = deep_merge(merged, load_json_file(path))
        if env:
            merged = deep_merge(merged, load_env(prefix))
        if overrides:
            merged = deep_merge(merged, dict(overrides))
        return cls(merged)

    # -- access -----------------------------------------------------------
    @property
    def data(self) -> FrozenDict:
        return self._data

    def get(self, dotted_path: str, default: Any = None) -> Any:
        node: Any = self._data
        for seg in dotted_path.split("."):
            if not isinstance(node, Mapping) or seg not in node:
                return default
            node = node[seg]
        return node

    def module_config(self, module_id: str) -> FrozenDict:
        """Read-only subtree for one module (``modules["<id>"]``).

        Module ids are dotted (``market.data``), so this addresses the
        ``modules`` mapping directly instead of via a dotted path.
        """
        modules = self._data.get("modules")
        if isinstance(modules, Mapping) and module_id in modules:
            subtree = modules[module_id]
            if isinstance(subtree, FrozenDict):
                return subtree
            return freeze(subtree)  # type: ignore[return-value]
        return FrozenDict({})

    def as_dict(self, *, redacted: bool = True) -> dict[str, Any]:
        raw = _thaw(self._data)
        return redact(raw) if redacted else raw

    def __repr__(self) -> str:  # pragma: no cover - debug helper
        return f"Config({self.as_dict(redacted=True)!r})"
