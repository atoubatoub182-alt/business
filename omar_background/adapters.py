"""Real cross-module background adapters.

Each adapter is a **registered handler** (never an import target):
it resolves existing services defensively and fails honestly with
:class:`BackgroundUnavailableError` when a dependency is missing —
no silent no-ops, no budget bypass (``omar_ai`` prechecks run
inside ``InferenceService.complete`` before any provider call).
"""

from __future__ import annotations

import json
from typing import Any, Callable, Mapping

from .errors import BackgroundUnavailableError, TaskValidationError
from .registry import TaskContext, TaskRegistry


def _need(ctx: TaskContext, *names: str) -> Any:
    for name in names:
        svc = ctx.services.get(name)
        if svc is not None:
            return svc
    raise BackgroundUnavailableError(
        f"required service unavailable: {'/'.join(names)}",
        context={"tried": list(names)})


def _plain(value: Any) -> Any:
    """Convert service results to JSON-safe structures (bounded)."""
    if value is None or isinstance(value, (bool, int, float, str)):
        return value if not isinstance(value, str) or len(
            value) <= 20000 else value[:20000]
    if hasattr(value, "as_dict"):
        try:
            value = value.as_dict()
        except Exception:  # noqa: BLE001
            value = {"repr": str(value)[:1000]}
    try:
        json.dumps(value, default=str)
        if isinstance(value, tuple):
            return list(value)
        if isinstance(value, list):
            return value[:500]
        if isinstance(value, dict):
            return value
        return str(value)[:2000]
    except (TypeError, ValueError):
        return {"repr": str(value)[:1000]}


def _get_claim(claims: Any, claim_id: str) -> Any:
    for meth in ("get", "get_claim", "find"):
        fn = getattr(claims, meth, None)
        if fn is not None:
            try:
                out = fn(claim_id)
                if out is not None:
                    return out
            except Exception:  # noqa: BLE001 — try next accessor
                continue
    return None


def register_adapters(registry: TaskRegistry) -> list[str]:
    """Register the standard cross-module background handlers."""
    registered: list[str] = []

    def add(task_type: str, fn: Callable[..., Any], **kw: Any) -> None:
        registry.register_handler(task_type, fn, **kw)
        registered.append(task_type)

    # -- omar_acquire ------------------------------------------------------
    def acquire_handler(payload: Mapping[str, Any],
                        ctx: TaskContext) -> Any:
        engine = _need(ctx, "acquisition.engine",
                       "acquisition.pipeline")
        run = getattr(engine, "run", None)
        if run is None:
            raise BackgroundUnavailableError(
                "acquisition engine has no run()")
        from omar_acquire.orchestration import AcquisitionRequest
        from omar_acquire.types import DataCategory
        request = dict(payload.get("request") or payload)
        cat = DataCategory(str(request.get("category", "")))
        req = AcquisitionRequest(
            category=cat,
            instrument=None,
            query=dict(request.get("query") or {}),
            start=str(request.get("start", "")),
            end=str(request.get("end", "")),
            interval=str(request.get("interval", "1d")),
            provider_id=str(request.get("provider_id", "")),
            force=bool(request.get("force", False)))
        report = run([req])
        return _plain(report)

    add("acquire.fetch", acquire_handler,
        description="run an acquisition request through the pipeline",
        side_effect="idempotent")

    # -- omar_evidence -----------------------------------------------------
    def evidence_verify(payload: Mapping[str, Any],
                        ctx: TaskContext) -> Any:
        verifier = _need(ctx, "claims.verifier")
        fn = getattr(verifier, "verify", None)
        if fn is None:
            raise BackgroundUnavailableError(
                "claims.verifier has no verify()")
        claim = payload.get("claim")
        claim_id = payload.get("claim_id")
        if claim is None and claim_id is not None:
            claims = _need(ctx, "claims.registry")
            claim = _get_claim(claims, str(claim_id))
        if claim is None:
            raise TaskValidationError(
                "payload needs 'claim' or 'claim_id'")
        kwargs: dict[str, Any] = {}
        if payload.get("as_of"):
            kwargs["as_of"] = payload["as_of"]
        if payload.get("correlation_id"):
            kwargs["correlation_id"] = str(payload["correlation_id"])
        return _plain(fn(claim, **kwargs))

    add("evidence.verify", evidence_verify,
        description="run the deterministic verification pipeline",
        side_effect="pure")

    def evidence_reassess(payload: Mapping[str, Any],
                          ctx: TaskContext) -> Any:
        confidence = _need(ctx, "evidence.confidence")
        claims = _need(ctx, "claims.registry")
        claim_id = str(payload.get("claim_id") or "")
        if not claim_id:
            raise TaskValidationError("claim_id required")
        fn = getattr(confidence, "assess", None)
        if fn is None:
            raise BackgroundUnavailableError(
                "confidence service has no assess()")
        claim = _get_claim(claims, claim_id)
        if claim is None:
            raise TaskValidationError(
                f"claim not found: {claim_id}")
        context = dict(payload.get("context") or {})
        return _plain(fn(context, claim=claim) if _accepts_claim(fn)
                      else fn(context))

    add("evidence.reassess", evidence_reassess,
        description="re-assess claim confidence deterministically",
        side_effect="pure")

    # -- omar_memory -------------------------------------------------------
    def memory_ingest(payload: Mapping[str, Any],
                      ctx: TaskContext) -> Any:
        ingestion = _need(ctx, "memory.ingestion")
        fn = getattr(ingestion, "ingest", None)
        if fn is None:
            raise BackgroundUnavailableError(
                "memory.ingestion has no ingest()")
        items = payload.get("items")
        body = ({"kind": "batch", "items": items}
                if isinstance(items, list) else dict(payload))
        report = fn(body, actor=str(payload.get("actor")
                                    or "background"))
        return _plain(report)

    add("memory.ingest", memory_ingest,
        description="ingest facts/entities through omar_memory",
        side_effect="idempotent")

    def memory_retention(payload: Mapping[str, Any],
                         ctx: TaskContext) -> Any:
        retention = _need(ctx, "memory.retention")
        rc = str(payload.get("retention_class") or "expired")
        dry_run = bool(payload.get("dry_run", True))
        if dry_run:
            fn = getattr(retention, "preview_cleanup", None)
            if fn is None:
                raise BackgroundUnavailableError(
                    "retention has no preview_cleanup")
            return _plain(fn(rc))
        fn = getattr(retention, "execute_cleanup", None)
        if fn is None:
            raise BackgroundUnavailableError(
                "retention has no execute_cleanup")
        return _plain(fn(rc, dry_run=False,
                         actor=str(payload.get("actor")
                                   or "background")))

    add("memory.retention", memory_retention,
        description="preview/apply memory retention (dry-run first)",
        side_effect="idempotent")

    def memory_index(payload: Mapping[str, Any],
                     ctx: TaskContext) -> Any:
        """Index maintenance: lexical reindex via the store's FTS
        maintenance hooks when present, else honest unavailable."""
        store = _need(ctx, "memory.lexical_search")
        fn = (getattr(store, "reindex", None)
              or getattr(store, "rebuild_fts", None)
              or getattr(store, "optimize", None))
        if fn is None:
            raise BackgroundUnavailableError(
                "lexical store exposes no reindex hook",
                context={"service": "memory.lexical_search"})
        return _plain(fn())

    add("memory.index", memory_index,
        description="run FTS/index maintenance on memory search",
        side_effect="idempotent")

    # -- omar_ai -----------------------------------------------------------
    def ai_analyze(payload: Mapping[str, Any],
                   ctx: TaskContext) -> Any:
        from omar_ai.types import ChatRequest, Message, Role
        raw_msgs = payload.get("messages")
        messages: list[Message] = []
        if isinstance(raw_msgs, list):
            for m in raw_msgs:
                if isinstance(m, Mapping):
                    messages.append(Message(
                        role=Role(str(m.get("role", "user"))),
                        content=str(m.get("content", ""))))
        else:
            messages.append(Message.user(
                str(payload.get("prompt") or "")))
        # validate input BEFORE touching services (typed errors
        # first, availability second)
        if not messages or not any(m.content for m in messages):
            raise TaskValidationError(
                "ai.analyze needs 'prompt' or 'messages'")
        inference = _need(ctx, "ai.inference")
        complete = getattr(inference, "complete", None)
        if complete is None:
            raise BackgroundUnavailableError(
                "ai.inference has no complete()")
        kwargs: dict[str, Any] = {}
        if payload.get("model"):
            kwargs["model"] = str(payload["model"])
        if payload.get("correlation_id"):
            kwargs["correlation_id"] = str(payload["correlation_id"])
        req = ChatRequest(messages=tuple(messages), **kwargs)
        # budget + rate limits enforced inside complete()
        result = complete(req)
        out = _plain(result)
        if isinstance(out, dict):
            # bound transcript size in task results
            text = out.get("text")
            if isinstance(text, str) and len(text) > 8000:
                out["text"] = text[:8000]
                out["truncated"] = True
        return out

    add("ai.analyze", ai_analyze,
        description="budget-bounded AI analysis via omar_ai",
        side_effect="at_most_once")

    # -- omar_data ---------------------------------------------------------
    def data_backup(payload: Mapping[str, Any],
                    ctx: TaskContext) -> Any:
        manager = _need(ctx, "data.backup")
        fn = getattr(manager, "backup_database", None)
        if fn is None:
            raise BackgroundUnavailableError(
                "data.backup has no backup_database()")
        info = fn(label=str(payload.get("label") or "background"))
        return _plain(info)

    add("data.backup", data_backup,
        description="create a database backup (omar_data.backup)",
        side_effect="at_most_once")

    def data_integrity(payload: Mapping[str, Any],
                       ctx: TaskContext) -> Any:
        manager = _need(ctx, "data.backup")
        list_fn = getattr(manager, "list_backups", None)
        verify_fn = getattr(manager, "verify_backup", None)
        if list_fn is None or verify_fn is None:
            raise BackgroundUnavailableError(
                "data.backup cannot list/verify backups")
        backups = list_fn(kind="database")
        if not backups:
            return {"status": "no_backup", "integrity": None}
        info = backups[-1]
        problems = verify_fn(info)
        as_dict = getattr(info, "as_dict", None)
        meta = as_dict() if as_dict is not None else str(info)[:200]
        return {"status": "verified" if not problems else "corrupt",
                "problems": list(problems or []),
                "backup": meta}

    add("data.integrity", data_integrity,
        description="verify latest backup integrity",
        side_effect="pure")

    # -- omar_core ---------------------------------------------------------
    def core_health_probe(payload: Mapping[str, Any],
                          ctx: TaskContext) -> Any:
        from .models import utcnow_iso
        return {
            "probed_at": utcnow_iso(),
            "services_available": sorted(
                k for k, v in ctx.services.items()
                if v is not None),
            "task_id": ctx.task_id,
            "note": "core health probe executed in background",
        }

    add("core.health_probe", core_health_probe,
        description="record an observable health probe result",
        side_effect="pure")

    return registered


def _accepts_claim(fn: Callable[..., Any]) -> bool:
    import inspect
    try:
        sig = inspect.signature(fn)
    except (TypeError, ValueError):
        return False
    return "claim" in sig.parameters
