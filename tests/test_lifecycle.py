"""Lifecycle state machine tests (modules and core)."""

import pytest

from omar_core import CORE_TRANSITIONS, MODULE_TRANSITIONS, CoreState, ModuleState
from omar_core.errors import CoreStateError, InvalidTransitionError
from omar_core.lifecycle import (
    HistoryRecord,
    assert_core_transition,
    assert_module_transition,
)

ALL_MODULE_STATES = list(ModuleState)
ALL_CORE_STATES = list(CoreState)


class TestModuleTransitions:
    def test_every_state_has_a_table_entry(self):
        for state in ALL_MODULE_STATES:
            assert state in MODULE_TRANSITIONS

    @pytest.mark.parametrize(
        "src,dst",
        [
            (ModuleState.DISCOVERED, ModuleState.VALIDATED),
            (ModuleState.VALIDATED, ModuleState.REGISTERED),
            (ModuleState.REGISTERED, ModuleState.INITIALIZING),
            (ModuleState.INITIALIZING, ModuleState.ACTIVE),
            (ModuleState.ACTIVE, ModuleState.SUSPENDED),
            (ModuleState.SUSPENDED, ModuleState.ACTIVE),
            (ModuleState.ACTIVE, ModuleState.STOPPING),
            (ModuleState.STOPPING, ModuleState.STOPPED),
            (ModuleState.STOPPED, ModuleState.INITIALIZING),  # restart
            (ModuleState.FAILED, ModuleState.INITIALIZING),  # recovery
            (ModuleState.REGISTERED, ModuleState.STOPPED),
            (ModuleState.FAILED, ModuleState.REMOVED),
        ],
    )
    def test_valid_transitions_allowed(self, src, dst):
        assert_module_transition(src, dst)  # must not raise

    @pytest.mark.parametrize(
        "src,dst",
        [
            (ModuleState.DISCOVERED, ModuleState.ACTIVE),  # skip validation
            (ModuleState.DISCOVERED, ModuleState.INITIALIZING),
            (ModuleState.REGISTERED, ModuleState.ACTIVE),  # skip init
            (ModuleState.ACTIVE, ModuleState.INITIALIZING),
            (ModuleState.STOPPED, ModuleState.ACTIVE),  # skip re-init
            (ModuleState.STOPPED, ModuleState.SUSPENDED),
            (ModuleState.REMOVED, ModuleState.REGISTERED),  # terminal
            (ModuleState.REMOVED, ModuleState.ACTIVE),
            (ModuleState.STOPPING, ModuleState.ACTIVE),
            (ModuleState.SUSPENDED, ModuleState.STOPPED),  # skip STOPPING
        ],
    )
    def test_invalid_transitions_rejected(self, src, dst):
        with pytest.raises(InvalidTransitionError) as exc:
            assert_module_transition(src, dst)
        assert exc.value.context["current"] == src.value
        assert exc.value.context["target"] == dst.value
        assert "allowed" in exc.value.context

    def test_same_state_transition_rejected(self):
        with pytest.raises(InvalidTransitionError):
            assert_module_transition(ModuleState.ACTIVE, ModuleState.ACTIVE)

    def test_removed_is_terminal(self):
        assert MODULE_TRANSITIONS[ModuleState.REMOVED] == frozenset()

    def test_failure_reachable_from_every_in_flight_state(self):
        # Every state where work is in flight can fail.  STOPPED is
        # quiescent — it cannot fail, only restart or be removed.
        for state in (
            ModuleState.DISCOVERED,
            ModuleState.VALIDATED,
            ModuleState.REGISTERED,
            ModuleState.INITIALIZING,
            ModuleState.ACTIVE,
            ModuleState.SUSPENDED,
            ModuleState.STOPPING,
        ):
            assert ModuleState.FAILED in MODULE_TRANSITIONS[state]
        assert ModuleState.FAILED not in MODULE_TRANSITIONS[ModuleState.STOPPED]

    def test_transition_tables_are_frozen_sets(self):
        for targets in MODULE_TRANSITIONS.values():
            assert isinstance(targets, frozenset)


class TestCoreTransitions:
    @pytest.mark.parametrize(
        "src,dst",
        [
            (CoreState.CREATED, CoreState.INITIALIZING),
            (CoreState.INITIALIZING, CoreState.RUNNING),
            (CoreState.INITIALIZING, CoreState.DEGRADED),
            (CoreState.INITIALIZING, CoreState.FAILED),
            (CoreState.RUNNING, CoreState.DEGRADED),
            (CoreState.DEGRADED, CoreState.RUNNING),
            (CoreState.RUNNING, CoreState.SHUTTING_DOWN),
            (CoreState.SHUTTING_DOWN, CoreState.STOPPED),
            (CoreState.STOPPED, CoreState.INITIALIZING),  # restart
            (CoreState.FAILED, CoreState.INITIALIZING),  # recovery
        ],
    )
    def test_valid_transitions_allowed(self, src, dst):
        assert_core_transition(src, dst)

    @pytest.mark.parametrize(
        "src,dst",
        [
            (CoreState.CREATED, CoreState.RUNNING),  # skip init
            (CoreState.STOPPED, CoreState.RUNNING),
            (CoreState.RUNNING, CoreState.INITIALIZING),
            (CoreState.STOPPED, CoreState.SHUTTING_DOWN),
            (CoreState.FAILED, CoreState.RUNNING),
        ],
    )
    def test_invalid_transitions_rejected(self, src, dst):
        with pytest.raises(CoreStateError):
            assert_core_transition(src, dst)

    def test_same_state_rejected(self):
        with pytest.raises(CoreStateError):
            assert_core_transition(CoreState.RUNNING, CoreState.RUNNING)


class TestHistoryRecord:
    def test_as_dict(self):
        rec = HistoryRecord(
            entity="mod.a",
            from_state="REGISTERED",
            to_state="INITIALIZING",
            timestamp=123.0,
            reason="start",
            error="",
        )
        d = rec.as_dict()
        assert d["entity"] == "mod.a"
        assert d["to_state"] == "INITIALIZING"
        assert d["timestamp"] == 123.0

    def test_frozen(self):
        rec = HistoryRecord("x", "A", "B", 1.0)
        with pytest.raises(Exception):
            rec.entity = "y"
