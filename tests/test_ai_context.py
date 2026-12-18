"""Group 6 — context management: isolation, budgets, selection,
compression, relevance filtering, expiration."""

from __future__ import annotations

import pytest

from omar_ai import ContextManager, ContextPolicy, Message
from omar_ai.errors import ContextExpiredError, ContextIsolationError
from omar_ai.types import Role


class FakeClock:
    def __init__(self) -> None:
        self.t = 1_000.0

    def __call__(self) -> float:
        return self.t

    def advance(self, seconds: float) -> None:
        self.t += seconds


def conversation(
    mgr: ContextManager, ns: str = "user:alice", cid: str = "c1"
) -> ContextManager:
    mgr.create(ns, cid)
    return mgr


class TestIsolation:
    def test_namespace_build_is_namespaced(self):
        ns = ContextManager.make_namespace("alice")
        assert ns == "user:alice"
        assert ContextManager.make_namespace(
            "alice", sensitivity="sensitive"
        ) == "user:alice:sensitive"

    def test_empty_user_id_rejected(self):
        with pytest.raises(ContextIsolationError):
            ContextManager.make_namespace("")

    def test_cross_namespace_access_denied(self):
        mgr = ContextManager()
        mgr.create("user:alice", "c1")
        with pytest.raises(ContextIsolationError):
            mgr.get_conversation("user:bob", "c1")

    def test_conversations_listed_per_namespace(self):
        mgr = ContextManager()
        mgr.create("user:alice", "c1")
        mgr.create("user:alice", "c2")
        mgr.create("user:bob", "c9")
        assert mgr.conversations_in("user:alice") == ("c1", "c2")
        assert mgr.conversations_in("user:bob") == ("c9",)

    def test_missing_conversation_raises_isolation_error(self):
        mgr = ContextManager()
        with pytest.raises(ContextIsolationError):
            mgr.add_message("user:x", "nope", Message.user("hi"))

    def test_history_never_mixes_namespaces(self):
        mgr = ContextManager()
        mgr.create("user:alice", "shared-id")
        mgr.add_message("user:alice", "shared-id",
                        Message.user("alice secret"))
        mgr.create("user:bob", "shared-id")  # same conversation id!
        mgr.add_message("user:bob", "shared-id",
                        Message.user("bob secret"))
        alice = mgr.select_history("user:alice", "shared-id")
        bob = mgr.select_history("user:bob", "shared-id")
        alice_text = " ".join(m.content for m in alice.history)
        bob_text = " ".join(m.content for m in bob.history)
        assert "alice secret" in alice_text
        assert "bob secret" not in alice_text
        assert "bob secret" in bob_text
        assert "alice secret" not in bob_text

    def test_invalid_conversation_id_rejected(self):
        mgr = ContextManager()
        with pytest.raises(ContextIsolationError):
            mgr.create("user:alice", "")


class TestBudgetedSelection:
    def make_mgr(self, **policy_kw) -> tuple[ContextManager, FakeClock]:
        clock = FakeClock()
        mgr = ContextManager(ContextPolicy(**policy_kw), clock=clock)
        return mgr, clock

    def test_budget_drops_oldest_first(self):
        mgr, _clock = self.make_mgr(history_budget_tokens=20)
        mgr.create("u", "c")
        for i in range(10):
            mgr.add_message("u", "c", Message.user(f"message number {i}"))
        sel = mgr.select_history("u", "c")
        assert sel.selected_tokens <= 40
        text = " ".join(m.content for m in sel.history)
        assert "number 9" in text          # newest kept
        assert "number 0" not in text      # oldest dropped
        assert sel.dropped_messages > 0

    def test_budget_exactly_fits(self):
        mgr, _ = self.make_mgr(history_budget_tokens=10_000)
        mgr.create("u", "c")
        mgr.add_message("u", "c", Message.user("short one"))
        sel = mgr.select_history("u", "c")
        assert sel.dropped_messages == 0
        assert len(sel.history) == 1

    def test_relevance_filtering_keeps_matching(self):
        # Floor above the max recency-only score (0.3): zero-overlap
        # messages are filtered regardless of age.
        mgr, clock = self.make_mgr(relevance_floor=0.35)
        mgr.create("u", "c")
        clock.advance(1)
        mgr.add_message("u", "c", Message.user("whale migration patterns"))
        clock.advance(1)
        mgr.add_message("u", "c", Message.user("totally unrelated gardening"))
        clock.advance(1)
        mgr.add_message("u", "c", Message.user("whale songs and whales"))
        sel = mgr.select_history("u", "c", query="whale migration")
        text = " ".join(m.content for m in sel.history)
        assert "whale migration" in text
        assert "gardening" not in text
        assert sel.relevance_filtered >= 1

    def test_compression_keeps_at_least_one_message(self):
        mgr, _ = self.make_mgr(history_budget_tokens=5)
        mgr.create("u", "c")
        mgr.add_message("u", "c", Message.user("x" * 500))
        sel = mgr.select_history("u", "c")
        assert len(sel.history) == 1
        assert sel.compressed is True

    def test_message_max_age_expires_old_messages(self):
        mgr, clock = self.make_mgr(message_max_age_seconds=60)
        mgr.create("u", "c")
        clock.advance(1)
        mgr.add_message("u", "c", Message.user("old news"))
        clock.advance(120)
        mgr.add_message("u", "c", Message.user("fresh news"))
        sel = mgr.select_history("u", "c")
        text = " ".join(m.content for m in sel.history)
        assert "fresh news" in text
        assert "old news" not in text
        assert sel.expired_dropped == 1


class TestExpiration:
    def test_conversation_ttl_expiry_raises(self):
        clock = FakeClock()
        mgr = ContextManager(
            ContextPolicy(default_ttl_seconds=10), clock=clock
        )
        mgr.create("u", "c")
        clock.advance(11)
        with pytest.raises(ContextExpiredError):
            mgr.get_conversation("u", "c")

    def test_touch_ttl_extends_life(self):
        clock = FakeClock()
        mgr = ContextManager(
            ContextPolicy(default_ttl_seconds=10), clock=clock
        )
        mgr.create("u", "c")
        clock.advance(8)
        mgr.add_message("u", "c", Message.user("ping"), touch_ttl=True)
        clock.advance(8)   # 16s total, but touched at t+8
        assert mgr.get_conversation("u", "c") is not None

    def test_purge_expired_removes_conversations(self):
        clock = FakeClock()
        mgr = ContextManager(
            ContextPolicy(default_ttl_seconds=10), clock=clock
        )
        mgr.create("u", "c1")
        mgr.create("u", "c2", ttl_seconds=100)
        clock.advance(11)
        removed = mgr.purge_expired()
        assert removed == 1
        assert mgr.conversations_in("u") == ("c2",)

    def test_delete_is_isolated(self):
        mgr = ContextManager()
        mgr.create("user:a", "c")
        assert mgr.delete("user:b", "c") is False
        assert mgr.delete("user:a", "c") is True


class TestBuildMessages:
    def test_assembly_order_system_then_history_then_user(self):
        mgr = ContextManager()
        mgr.create("u", "c")
        mgr.add_message("u", "c", Message.user("earlier question"))
        mgr.add_message("u", "c", Message.assistant("earlier answer"))
        msgs, sel = mgr.build_messages(
            namespace="u",
            conversation_id="c",
            system_text="SYS",
            task_text="TASK",
            user_input="latest question",
        )
        roles = [m.role for m in msgs]
        assert roles[0] is Role.SYSTEM
        assert msgs[0].content == "SYS"
        assert any("TASK" in m.content for m in msgs)
        contents = [m.content for m in msgs]
        assert contents.index("earlier question") < contents.index(
            "latest question"
        )
        assert sel.selected_tokens > 0

    def test_external_data_respects_fraction_budget(self):
        mgr = ContextManager(ContextPolicy(
            history_budget_tokens=1_000, external_fraction=0.2
        ))
        mgr.create("u", "c")
        msgs, sel = mgr.build_messages(
            namespace="u",
            conversation_id="c",
            system_text="S",
            user_input="q",
            external_data="E" * 10_000,
        )
        assert sel.external_tokens <= 200  # 20% of 1000
        joined = "\n".join(m.content for m in msgs)
        assert "<<<EXTERNAL_DATA>>>" in joined

    def test_no_conversation_still_builds_messages(self):
        mgr = ContextManager()
        msgs, sel = mgr.build_messages(
            namespace="u",
            conversation_id=None,
            system_text="S",
            user_input="q",
        )
        assert len(msgs) == 2
        assert sel.selected_tokens == 0

    def test_max_conversations_bound(self):
        mgr = ContextManager(ContextPolicy(max_conversations=3))
        for i in range(6):
            mgr.create("u", f"c{i}")
        assert mgr.conversation_count <= 3

    def test_snapshot_reports_state(self):
        mgr = ContextManager()
        mgr.create("user:a", "c")
        snap = mgr.snapshot()
        assert snap["conversations"] == 1
        assert "user:a" in snap["namespaces"]
