"""Shared fixtures and module factories for the core architecture tests."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any, Callable

import pytest

# Make the repository root and tests/ importable (tests/ holds sample_pkg).
ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
TESTS_DIR = Path(__file__).resolve().parent
if str(TESTS_DIR) not in sys.path:
    sys.path.insert(0, str(TESTS_DIR))

from omar_core import (  # noqa: E402
    CoreEngine,
    DependencySpec,
    Module,
    ModuleHealth,
    ModuleMetadata,
    ServiceLifetime,
)


def scripted_module(
    mod_id: str,
    *,
    version: str = "1.0.0",
    deps: tuple[DependencySpec, ...] = (),
    critical: bool = False,
    api_version: str = ">=1.0,<2.0",
    capabilities: tuple[str, ...] = (),
    on_init: Callable[[Any, Any], None] | None = None,
    on_activate: Callable[[Any], None] | None = None,
    on_suspend: Callable[[Any, str], None] | None = None,
    on_resume: Callable[[Any], None] | None = None,
    on_shutdown: Callable[[Any, str], None] | None = None,
    on_health: Callable[[Any], ModuleHealth] | None = None,
) -> type[Module]:
    """Build a ``Module`` subclass with scriptable hooks.

    The returned class exposes ``calls`` — a shared list recording every
    hook invocation as ``(hook, module_id, *args)`` — and ``instances``
    holding each constructed instance.
    """
    calls: list[tuple] = []
    instances: list[Any] = []

    class _Scripted(Module):
        metadata = ModuleMetadata(
            id=mod_id,
            name=mod_id.replace(".", " ").title(),
            version=version,
            api_version=api_version,
            dependencies=deps,
            critical=critical,
            capabilities=capabilities,
        )

        def __init__(self) -> None:
            self.calls = calls
            self.context = None
            instances.append(self)

        def initialize(self, context) -> None:
            self.context = context
            calls.append(("initialize", mod_id))
            if on_init:
                on_init(self, context)

        def activate(self) -> None:
            calls.append(("activate", mod_id))
            if on_activate:
                on_activate(self)

        def suspend(self, reason: str) -> None:
            calls.append(("suspend", mod_id, reason))
            if on_suspend:
                on_suspend(self, reason)

        def resume(self) -> None:
            calls.append(("resume", mod_id))
            if on_resume:
                on_resume(self)

        def shutdown(self, reason: str) -> None:
            calls.append(("shutdown", mod_id, reason))
            if on_shutdown:
                on_shutdown(self, reason)

        def health(self) -> ModuleHealth:
            if on_health:
                return on_health(self)
            return ModuleHealth()

    _Scripted.calls = calls
    _Scripted.instances = instances
    _Scripted.__name__ = f"Scripted_{mod_id.replace('.', '_')}"
    _Scripted.__qualname__ = _Scripted.__name__
    _Scripted.__module__ = "tests.conftest"
    return _Scripted


def failing_module(
    mod_id: str,
    *,
    when: str = "initialize",
    message: str = "boom",
    critical: bool = False,
    version: str = "1.0.0",
    deps: tuple[DependencySpec, ...] = (),
    after_registering: str | None = None,
) -> type[Module]:
    """A module that registers an optional service then fails at ``when``."""

    def on_init(instance, context) -> None:
        if after_registering:
            context.register(after_registering, dict)
        if when == "initialize":
            raise RuntimeError(message)

    def on_activate(instance) -> None:
        if when == "activate":
            raise RuntimeError(message)

    def on_shutdown(instance, reason) -> None:
        if when == "shutdown":
            raise RuntimeError(message)

    return scripted_module(
        mod_id,
        version=version,
        deps=deps,
        critical=critical,
        on_init=on_init if when == "initialize" else None,
        on_activate=on_activate if when == "activate" else None,
        on_shutdown=on_shutdown if when == "shutdown" else None,
    )


@pytest.fixture
def engine_factory():
    """Factory building isolated engines for each test."""
    created: list[CoreEngine] = []

    def factory(config: dict | None = None, **kwargs) -> CoreEngine:
        cfg = {"core": {"log_level": "CRITICAL"}}
        if config:
            cfg.update(config)
        eng = CoreEngine(cfg, **kwargs)
        created.append(eng)
        return eng

    yield factory
    for eng in created:
        if eng.state.value in ("RUNNING", "DEGRADED", "INITIALIZING"):
            try:
                eng.stop("test teardown")
            except Exception:  # noqa: BLE001 - teardown must not mask failures
                pass
