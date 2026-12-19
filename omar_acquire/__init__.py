"""omar_acquire — Data Acquisition Engine (Phase 1.4).

Public surface:

* :class:`DataAcquisitionModule` — CoreEngine module (services
  ``acquisition.*``, events ``acquisition.*``/``provider.status_changed``
  /``data.*``).
* :class:`AcquisitionRequest` / :class:`JobReport` — job API.
* Provider ecosystem: :class:`DataProvider`, :class:`ProviderRegistry`,
  :class:`ProviderFactory` and the built-in connectors.
* Building blocks: instrument registry, normalization, quality,
  freshness, rate limiting, store, provenance attacher, monitor.

Everything offline-testable: deterministic mocks + recorded HTTP
fixtures; live provider calls require network/credentials the sandbox
does not provide (see docs/acquire/limitations.md).
"""

from __future__ import annotations

from .errors import AcquireError
from .freshness import FreshnessPolicy, FreshnessTracker
from .instruments import Instrument, InstrumentRegistry
from .module import DataAcquisitionModule
from .normalization import Normalizer
from .observability import AcquireMonitor
from .orchestration import (
    AcquisitionEngine,
    AcquisitionRequest,
    JobReport,
    RequestOutcome,
)
from .provenance import ProvenanceAttacher
from .providers import (
    DataProvider,
    ProviderFactory,
    ProviderRegistry,
    REJECTED_PROVIDERS,
)
from .quality import QualityEngine
from .ratelimit import RateLimiter
from .store import AcquisitionStore
from .types import (
    AssetClass,
    DataCategory,
    DataLatency,
    JobStatus,
    ProviderStatus,
    QualityStatus,
    RateLimitSpec,
)

__version__ = "1.4.0"

__all__ = [
    "__version__",
    # module + jobs
    "DataAcquisitionModule",
    "AcquisitionEngine",
    "AcquisitionRequest",
    "JobReport",
    "RequestOutcome",
    # providers
    "DataProvider",
    "ProviderRegistry",
    "ProviderFactory",
    "REJECTED_PROVIDERS",
    # building blocks
    "Instrument",
    "InstrumentRegistry",
    "Normalizer",
    "QualityEngine",
    "FreshnessPolicy",
    "FreshnessTracker",
    "RateLimiter",
    "AcquisitionStore",
    "ProvenanceAttacher",
    "AcquireMonitor",
    # types
    "AcquireError",
    "AssetClass",
    "DataCategory",
    "DataLatency",
    "JobStatus",
    "ProviderStatus",
    "QualityStatus",
    "RateLimitSpec",
]
