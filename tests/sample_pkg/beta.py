"""Discovery sample: a second module and an abstract one (must be skipped)."""

from abc import abstractmethod

from omar_core import DependencySpec, Module, ModuleMetadata


class BetaModule(Module):
    metadata = ModuleMetadata(
        id="sample.beta",
        name="Beta",
        version="1.1.0",
        dependencies=(DependencySpec("sample.alpha"),),
    )

    def initialize(self, context) -> None:
        self.context = context


class AbstractSkipped(Module):
    """Abstract subclass — discovery must skip it (no concrete initialize)."""

    metadata = ModuleMetadata(
        id="sample.abstract", name="Abstract", version="1.0.0"
    )

    @abstractmethod
    def initialize(self, context) -> None:  # pragma: no cover - abstract
        ...
