"""Context management: conversation, task and module context.

Isolation is the first rule: every conversation lives in a namespace
(``user_id`` + ``conversation_id``); cross-namespace access raises
:class:`~omar_ai.errors.ContextIsolationError`. Nothing is ever mixed
between users, and only *selected* history (within a token budget,
filtered by relevance, inside its TTL) is sent to a model.
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Mapping

from .errors import ContextExpiredError, ContextIsolationError
from .tokens import estimate_messages, estimate_tokens
from .types import Message, Role


@dataclass
class ContextPolicy:
    history_budget_tokens: int = 4_000
    max_conversations: int = 256
    default_ttl_seconds: float = 3_600.0
    max_messages_per_conversation: int = 200
    #: Fraction of budget spent on external data (rest: history/user).
    external_fraction: float = 0.3
    #: Relevance: minimum score to keep a message when query-filtering.
    relevance_floor: float = 0.05
    #: Per-message max age in seconds (0 = disabled). Older messages are
    #: dropped as expired during selection.
    message_max_age_seconds: float = 0.0

    @classmethod
    def from_config(cls, cfg: Mapping[str, Any]) -> "ContextPolicy":
        return cls(
            history_budget_tokens=int(
                cfg.get("history_budget_tokens", 4_000)
            ),
            max_conversations=int(cfg.get("max_conversations", 256)),
            default_ttl_seconds=float(cfg.get("default_ttl_seconds", 3_600)),
            max_messages_per_conversation=int(
                cfg.get("max_messages_per_conversation", 200)
            ),
            external_fraction=float(cfg.get("external_fraction", 0.3)),
            relevance_floor=float(cfg.get("relevance_floor", 0.05)),
            message_max_age_seconds=float(
                cfg.get("message_max_age_seconds", 0.0)
            ),
        )


@dataclass
class StoredMessage:
    message: Message
    timestamp: float
    tokens: int
    source: str = "user"          # user | assistant | external


@dataclass
class Conversation:
    """One isolated conversation (never shared across namespaces)."""

    namespace: str
    conversation_id: str
    messages: list[StoredMessage] = field(default_factory=list)
    task_context: dict[str, Any] = field(default_factory=dict)
    module_context: dict[str, Any] = field(default_factory=dict)
    created_at: float = field(default_factory=time.time)
    expires_at: float = 0.0
    last_access: float = field(default_factory=time.time)

    @property
    def key(self) -> tuple[str, str]:
        return (self.namespace, self.conversation_id)


@dataclass(frozen=True)
class ContextSelection:
    """Result of building a sendable context."""

    history: tuple[Message, ...]
    selected_tokens: int
    dropped_messages: int
    expired_dropped: int
    compressed: bool
    relevance_filtered: int
    external_tokens: int
    budget_tokens: int

    def as_dict(self) -> dict[str, Any]:
        return {
            "selected_tokens": self.selected_tokens,
            "dropped_messages": self.dropped_messages,
            "expired_dropped": self.expired_dropped,
            "compressed": self.compressed,
            "relevance_filtered": self.relevance_filtered,
            "external_tokens": self.external_tokens,
            "budget_tokens": self.budget_tokens,
        }


class ContextManager:
    """Conversation store + budgeted, relevance-aware history selection."""

    def __init__(
        self,
        policy: ContextPolicy | None = None,
        *,
        clock: Callable[[], float] = time.time,
        emit: Callable[[str, Mapping[str, Any]], None] | None = None,
    ) -> None:
        self.policy = policy or ContextPolicy()
        self._clock = clock
        self._emit = emit
        self._lock = threading.RLock()
        self._convos: dict[tuple[str, str], Conversation] = {}

    # -- isolation helpers ----------------------------------------------
    @staticmethod
    def make_namespace(user_id: str, *, sensitivity: str = "normal") -> str:
        """Namespace for a user. ``sensitivity='sensitive'`` marks the
        namespace as non-cacheable downstream."""
        if not user_id:
            raise ContextIsolationError(
                "user_id required to build a namespace",
                context={"user_id": user_id},
            )
        suffix = ":sensitive" if sensitivity == "sensitive" else ""
        return f"user:{user_id}{suffix}"

    def _key(self, namespace: str, conversation_id: str) -> tuple[str, str]:
        if not namespace or not conversation_id:
            raise ContextIsolationError(
                "namespace and conversation_id are required",
                context={"namespace": namespace,
                         "conversation_id": conversation_id},
            )
        return (namespace, conversation_id)

    def _get(self, namespace: str, conversation_id: str) -> Conversation:
        key = self._key(namespace, conversation_id)
        with self._lock:
            convo = self._convos.get(key)
        if convo is None:
            raise ContextIsolationError(
                "conversation not found in this namespace",
                context={"namespace": namespace,
                         "conversation_id": conversation_id},
            )
        if convo.expires_at and self._clock() > convo.expires_at:
            self.delete(namespace, conversation_id)
            raise ContextExpiredError(
                "conversation expired",
                context={"namespace": namespace,
                         "conversation_id": conversation_id},
            )
        return convo

    # -- conversation lifecycle ------------------------------------------
    def create(
        self,
        namespace: str,
        conversation_id: str,
        *,
        ttl_seconds: float | None = None,
    ) -> Conversation:
        key = self._key(namespace, conversation_id)
        ttl = (
            ttl_seconds
            if ttl_seconds is not None
            else self.policy.default_ttl_seconds
        )
        convo = Conversation(
            namespace=namespace,
            conversation_id=conversation_id,
            expires_at=self._clock() + ttl if ttl > 0 else 0.0,
        )
        with self._lock:
            if key in self._convos:
                return self._convos[key]
            # Bound total conversations (LRU-ish by last_access).
            if len(self._convos) >= self.policy.max_conversations:
                oldest = min(
                    self._convos.values(), key=lambda c: c.last_access
                )
                del self._convos[oldest.key]
            self._convos[key] = convo
        return convo

    def add_message(
        self,
        namespace: str,
        conversation_id: str,
        message: Message,
        *,
        source: str = "user",
        touch_ttl: bool = False,
    ) -> None:
        convo = self._get(namespace, conversation_id)
        with self._lock:
            convo.messages.append(
                StoredMessage(
                    message=message,
                    timestamp=self._clock(),
                    tokens=estimate_tokens(message.content),
                    source=source,
                )
            )
            if len(convo.messages) > self.policy.max_messages_per_conversation:
                # Deterministic compression: drop oldest half.
                drop = len(convo.messages) // 2
                del self._convos[convo.key].messages[:drop]
            convo.last_access = self._clock()
            if touch_ttl and convo.expires_at:
                convo.expires_at = (
                    self._clock() + self.policy.default_ttl_seconds
                )

    def set_task_context(
        self, namespace: str, conversation_id: str, data: Mapping[str, Any]
    ) -> None:
        convo = self._get(namespace, conversation_id)
        with self._lock:
            convo.task_context.update(dict(data))

    def set_module_context(
        self, namespace: str, conversation_id: str, data: Mapping[str, Any]
    ) -> None:
        convo = self._get(namespace, conversation_id)
        with self._lock:
            convo.module_context.update(dict(data))

    def get_conversation(
        self, namespace: str, conversation_id: str
    ) -> Conversation:
        return self._get(namespace, conversation_id)

    def delete(self, namespace: str, conversation_id: str) -> bool:
        key = self._key(namespace, conversation_id)
        with self._lock:
            return self._convos.pop(key, None) is not None

    def conversations_in(self, namespace: str) -> tuple[str, ...]:
        with self._lock:
            return tuple(
                sorted(
                    cid for (ns, cid) in self._convos if ns == namespace
                )
            )

    def purge_expired(self) -> int:
        now = self._clock()
        with self._lock:
            doomed = [
                k for k, c in self._convos.items()
                if c.expires_at and now > c.expires_at
            ]
            for k in doomed:
                del self._convos[k]
            return len(doomed)

    # -- relevance & selection -------------------------------------------
    @staticmethod
    def _tokens(text: str) -> set[str]:
        return {
            w for w in text.lower().split()
            if len(w) > 2 and w not in _STOPWORDS
        }

    @classmethod
    def relevance_score(cls, query: str, text: str, age_seconds: float) -> float:
        """Recency-decayed token-overlap score in [0, 1+]."""
        q = cls._tokens(query)
        t = cls._tokens(text)
        overlap = (len(q & t) / len(q)) if q else 0.0
        # Half-life of 10 minutes for recency component.
        recency = 2 ** (-age_seconds / 600.0)
        return 0.7 * overlap + 0.3 * recency

    def select_history(
        self,
        namespace: str,
        conversation_id: str,
        *,
        budget_tokens: int | None = None,
        query: str = "",
        now: float | None = None,
    ) -> ContextSelection:
        """Budgeted, relevance-filtered, compressed history selection.

        Order of operations (deterministic):
        1. Drop expired messages (TTL) — counted separately.
        2. Score messages (relevance if a query is given, else recency).
        3. Keep the best-scoring suffix that fits the token budget
           (oldest-first fill so conversation flow is preserved).
        4. Compress: if still over budget, drop oldest messages first.
        """
        convo = self._get(namespace, conversation_id)
        budget = budget_tokens or self.policy.history_budget_tokens
        now = now if now is not None else self._clock()
        with self._lock:
            stored = list(convo.messages)
            convo.last_access = now
        expired_dropped = 0
        fresh: list[StoredMessage] = []
        max_age = self.policy.message_max_age_seconds
        for sm in stored:
            if max_age > 0 and (now - sm.timestamp) > max_age:
                expired_dropped += 1  # per-message expiration policy
                continue
            fresh.append(sm)

        if not fresh:
            return ContextSelection(
                history=(),
                selected_tokens=0,
                dropped_messages=0,
                expired_dropped=expired_dropped,
                compressed=False,
                relevance_filtered=0,
                external_tokens=0,
                budget_tokens=budget,
            )

        # Score + filter by relevance when a query is provided.
        scored: list[tuple[float, int, StoredMessage]] = []
        for idx, sm in enumerate(fresh):
            score = self.relevance_score(
                query, sm.message.content, now - sm.timestamp
            ) if query else 0.5 + idx * 0.001  # default: prefer recency
            if query and score < self.policy.relevance_floor:
                continue  # filtered out (counted below)
            scored.append((score, idx, sm))
        relevance_filtered = len(fresh) - len(scored)

        # Choose highest scores that fit, then restore chronological
        # order for sending.
        chosen_idx: set[int] = set()
        used = 0
        for _score, idx, sm in sorted(
            scored, key=lambda t: (-t[0], -t[1])
        ):
            if used + sm.tokens > budget:
                continue
            chosen_idx.add(idx)
            used += sm.tokens
        # Compression: if nothing fit or budget very small, keep at least
        # the single most recent message truncated to budget.
        compressed = False
        if not chosen_idx and scored:
            compressed = True
            last = scored[-1][2]
            content = last.message.content
            max_chars = max(64, budget * 4)
            if len(content) > max_chars:
                content = content[:max_chars]
            trimmed = Message(role=last.message.role, content=content)
            return ContextSelection(
                history=(trimmed,),
                selected_tokens=estimate_tokens(content),
                dropped_messages=len(fresh) - 1,
                expired_dropped=expired_dropped,
                compressed=True,
                relevance_filtered=relevance_filtered,
                external_tokens=0,
                budget_tokens=budget,
            )
        if len(chosen_idx) < len(scored):
            compressed = True  # some messages dropped to fit the budget

        ordered = [
            fresh[i] for i in sorted(chosen_idx)
        ]
        history = tuple(sm.message for sm in ordered)
        selected = sum(sm.tokens for sm in ordered)
        return ContextSelection(
            history=history,
            selected_tokens=selected,
            dropped_messages=len(fresh) - len(ordered),
            expired_dropped=expired_dropped,
            compressed=compressed,
            relevance_filtered=relevance_filtered,
            external_tokens=0,
            budget_tokens=budget,
        )

    def build_messages(
        self,
        *,
        namespace: str,
        conversation_id: str | None,
        system_text: str,
        task_text: str = "",
        user_input: str = "",
        external_data: str = "",
        query: str | None = None,
        budget_tokens: int | None = None,
    ) -> tuple[tuple[Message, ...], ContextSelection]:
        """Assemble the final message list with a hard token budget.

        Allocation: external data gets ``external_fraction`` of the
        budget (truncated to fit); history gets the remainder via
        :meth:`select_history`; system/task are always included intact
        (trusted instructions are never dropped).
        """
        budget = budget_tokens or self.policy.history_budget_tokens
        external_budget = int(budget * self.policy.external_fraction)
        external = external_data or ""
        external_tokens = estimate_tokens(external)
        if external_tokens > external_budget:
            external = external[: max(64, external_budget * 4)]
            external_tokens = estimate_tokens(external)

        selection = ContextSelection(
            history=(),
            selected_tokens=0,
            dropped_messages=0,
            expired_dropped=0,
            compressed=False,
            relevance_filtered=0,
            external_tokens=external_tokens,
            budget_tokens=budget,
        )
        history: tuple[Message, ...] = ()
        if conversation_id:
            history_budget = max(0, budget - external_tokens)
            selection = self.select_history(
                namespace,
                conversation_id,
                budget_tokens=history_budget,
                query=query or user_input,
            )
            history = selection.history
            selection = ContextSelection(
                history=selection.history,
                selected_tokens=selection.selected_tokens,
                dropped_messages=selection.dropped_messages,
                expired_dropped=selection.expired_dropped,
                compressed=selection.compressed,
                relevance_filtered=selection.relevance_filtered,
                external_tokens=external_tokens,
                budget_tokens=budget,
            )

        from .prompts import EXTERNAL_CLOSE, EXTERNAL_OPEN

        parts: list[Message] = []
        if system_text:
            parts.append(Message.system(system_text))
        if task_text:
            parts.append(Message.system(f"TASK:\n{task_text}"))
        parts.extend(history)
        user_blocks: list[str] = []
        if user_input:
            user_blocks.append(user_input)
        if external:
            user_blocks.append(
                f"{EXTERNAL_OPEN}\n{external}\n{EXTERNAL_CLOSE}"
            )
        if user_blocks:
            parts.append(Message.user("\n\n".join(user_blocks)))
        return tuple(parts), selection

    # -- reporting -------------------------------------------------------
    @property
    def conversation_count(self) -> int:
        with self._lock:
            return len(self._convos)

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return {
                "conversations": len(self._convos),
                "max_conversations": self.policy.max_conversations,
                "history_budget_tokens": self.policy.history_budget_tokens,
                "namespaces": sorted({ns for ns, _ in self._convos}),
            }


_STOPWORDS = frozenset(
    """the a an and or but if then else of to in on for with at by from
    is are was were be been it this that these those as not no so than
    when while which who whom what where how why do does did done have
    has had you your i we they he she his her its our their""".split()
)


__all__ = [
    "ContextManager",
    "ContextPolicy",
    "ContextSelection",
    "Conversation",
    "StoredMessage",
]
