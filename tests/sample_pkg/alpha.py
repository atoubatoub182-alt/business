"""Discovery sample: one module plus noise that must be ignored."""

from omar_core import Module, ModuleMetadata

# Imported re-export: discovery must NOT pick this up (its __module__
# points at its defining package, not sample_pkg).
from omar_core import Module as _ImportedMarker


class NotAModule:
    """Plain class — must be ignored by discovery."""


class AlphaModule(Module):
    metadata = ModuleMetadata(
        id="sample.alpha",
        name="Alpha",
        version="1.0.0",
        capabilities=("sample:alpha",),
    )

    def initialize(self, context) -> None:
        self.context = context
