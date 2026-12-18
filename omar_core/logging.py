"""Consistent logging for the core architecture.

The package logs under the ``omar_core`` logger hierarchy.  The engine
configures the level once from configuration; handlers are attached
only to the ``omar_core`` logger so host applications keep control of
their own root logging.
"""

from __future__ import annotations

import logging
from typing import Any

LOGGER_NAME = "omar_core"

_CONFIGURED_HANDLER: logging.Handler | None = None


def get_logger(name: str | None = None) -> logging.Logger:
    """Return a logger under the ``omar_core`` hierarchy."""
    if not name:
        return logging.getLogger(LOGGER_NAME)
    if name == LOGGER_NAME or name.startswith(LOGGER_NAME + "."):
        return logging.getLogger(name)
    return logging.getLogger(f"{LOGGER_NAME}.{name}")


def configure_logging(level: str | int = "INFO") -> logging.Logger:
    """Idempotently configure the ``omar_core`` logger.

    Attaches a single stream handler (once) and sets the level.  Safe to
    call repeatedly — repeated calls only update the level.
    """
    global _CONFIGURED_HANDLER
    logger = logging.getLogger(LOGGER_NAME)
    if isinstance(level, str):
        numeric = logging.getLevelName(level.upper())
        if not isinstance(numeric, int):
            numeric = logging.INFO
    else:
        numeric = int(level)
    logger.setLevel(numeric)
    if _CONFIGURED_HANDLER is None:
        handler = logging.StreamHandler()
        handler.setFormatter(
            logging.Formatter(
                "%(asctime)s %(levelname)s [%(name)s] %(message)s"
            )
        )
        logger.addHandler(handler)
        _CONFIGURED_HANDLER = handler
    return logger


class ModuleLoggerAdapter(logging.LoggerAdapter):
    """Logger adapter that prefixes records with the owning module id."""

    def process(self, msg: str, kwargs: Any) -> tuple[str, Any]:
        extra = kwargs.setdefault("extra", {})
        extra.setdefault("module", self.extra.get("module", "?"))
        return msg, kwargs
