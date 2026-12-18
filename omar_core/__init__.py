"""AI OMAR Ω — Core Architecture.

Public API surface for the foundational core: central engine, modular
architecture, service registry, module manager and dependency manager.

Example
-------
>>> from omar_core import CoreEngine, Module, ModuleMetadata
>>> engine = CoreEngine({"core": {"log_level": "WARNING"}})
>>> engine.start()          # doctest: +SKIP
>>> engine.stop()           # doctest: +SKIP
"""

from .config import Config, FrozenDict, deep_merge, freeze
from .dependencies import (
    DependencyManager,
    DependencyNode,
    MissingItem,
    ResolutionPlan,
)
from .engine import CoreEngine
from .errors import (
    CircularDependencyError,
    ConfigurationError,
    CoreError,
    CoreInitializationError,
    CoreShutdownError,
    CoreStateError,
    DependencyError,
    DependencyResolutionError,
    DuplicateModuleError,
    DuplicateServiceError,
    IncompatibleModuleError,
    InvalidTransitionError,
    MissingDependencyError,
    ModuleError,
    ModuleInitializationError,
    ModuleNotFoundError,
    ModuleShutdownError,
    ModuleValidationError,
    OmarError,
    ServiceError,
    ServiceNotFoundError,
    ServiceResolutionError,
    ServiceValidationError,
    VersionConflictError,
)
from .events import Event, EventBus
from .health import (
    HealthComponent,
    HealthReport,
    HealthStatus,
)
from .lifecycle import (
    CORE_TRANSITIONS,
    MODULE_TRANSITIONS,
    CoreState,
    HistoryRecord,
    ModuleState,
)
from .manager import ModuleManager
from .module import (
    DependencyKind,
    DependencySpec,
    Module,
    ModuleContext,
    ModuleHealth,
    ModuleInfo,
    ModuleMetadata,
)
from .registry import (
    ServiceLifetime,
    ServiceRegistry,
    ServiceState,
)
from .versioning import Version, VersionConstraint

__version__ = "1.0.0"

__all__ = [
    "__version__",
    # Engine
    "CoreEngine",
    # Modules
    "Module",
    "ModuleContext",
    "ModuleMetadata",
    "ModuleInfo",
    "ModuleHealth",
    "ModuleManager",
    "DependencyKind",
    "DependencySpec",
    # Lifecycle
    "ModuleState",
    "CoreState",
    "MODULE_TRANSITIONS",
    "CORE_TRANSITIONS",
    "HistoryRecord",
    # Services
    "ServiceRegistry",
    "ServiceLifetime",
    "ServiceState",
    # Dependencies
    "DependencyManager",
    "DependencyNode",
    "ResolutionPlan",
    "MissingItem",
    # Events / health / config
    "EventBus",
    "Event",
    "HealthReport",
    "HealthComponent",
    "HealthStatus",
    "Config",
    "FrozenDict",
    "freeze",
    "deep_merge",
    # Versions
    "Version",
    "VersionConstraint",
    # Errors
    "OmarError",
    "ConfigurationError",
    "CoreError",
    "CoreStateError",
    "CoreInitializationError",
    "CoreShutdownError",
    "ModuleError",
    "DuplicateModuleError",
    "ModuleNotFoundError",
    "IncompatibleModuleError",
    "InvalidTransitionError",
    "ModuleInitializationError",
    "ModuleShutdownError",
    "ModuleValidationError",
    "ServiceError",
    "DuplicateServiceError",
    "ServiceNotFoundError",
    "ServiceResolutionError",
    "ServiceValidationError",
    "DependencyError",
    "MissingDependencyError",
    "CircularDependencyError",
    "VersionConflictError",
    "DependencyResolutionError",
]
