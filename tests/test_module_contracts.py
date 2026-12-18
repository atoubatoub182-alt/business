"""Module contract tests: metadata validation, specs, info snapshots."""

import pytest

from omar_core import (
    DependencyKind,
    DependencySpec,
    Module,
    ModuleHealth,
    ModuleInfo,
    ModuleMetadata,
    ModuleState,
)
from omar_core.errors import (
    DependencyResolutionError,
    IncompatibleModuleError,
    ModuleValidationError,
)
from omar_core.health import HealthStatus
from omar_core.module import get_module_metadata


def meta(**kwargs) -> ModuleMetadata:
    base = dict(id="mod.ok", name="Ok Module", version="1.0.0")
    base.update(kwargs)
    return ModuleMetadata(**base)


class TestDependencySpec:
    def test_module_kind_default(self):
        d = DependencySpec("other.mod")
        assert d.kind is DependencyKind.MODULE
        assert d.required is True
        assert d.key == ("module", "other.mod")

    def test_kind_string_coercion(self):
        assert DependencySpec("svc.x", kind="service").kind is DependencyKind.SERVICE
        assert DependencySpec("svc.x", kind="SERVICE").kind is DependencyKind.SERVICE

    def test_unknown_kind_rejected(self):
        with pytest.raises(ModuleValidationError):
            DependencySpec("x", kind="plugin")

    def test_version_constraint_parsed(self):
        d = DependencySpec("other.mod", version=">=1.0.0,<2.0.0")
        assert d.constraint.satisfies("1.5.0")
        assert not d.constraint.satisfies("2.0.0")

    def test_invalid_version_constraint_rejected(self):
        with pytest.raises(DependencyResolutionError):
            DependencySpec("other.mod", version="not-a-constraint")

    def test_version_on_service_dependency_rejected(self):
        with pytest.raises(ModuleValidationError):
            DependencySpec("svc.x", kind="service", version=">=1.0")

    @pytest.mark.parametrize("bad", ["", "UPPER", "1lead", "a b", "x" * 200])
    def test_invalid_names_rejected(self, bad):
        with pytest.raises(ModuleValidationError):
            DependencySpec(bad)

    def test_as_dict(self):
        d = DependencySpec("other.mod", version=">=1.0", reason="needs data")
        as_dict = d.as_dict()
        assert as_dict["name"] == "other.mod"
        assert as_dict["version"] == ">=1.0"
        assert as_dict["required"] is True
        assert as_dict["reason"] == "needs data"


class TestMetadataValidation:
    def test_valid_metadata(self):
        m = meta(
            dependencies=(DependencySpec("a.b"),),
            capabilities=("cap:one",),
            tags=("research",),
        )
        m.validate("1.0.0")  # must not raise

    @pytest.mark.parametrize(
        "bad_id",
        ["UPPER", "1lead", "has space", "trail.", "-lead", "x" * 200, "", 123],
    )
    def test_invalid_ids(self, bad_id):
        with pytest.raises(ModuleValidationError):
            meta(id=bad_id).validate("1.0.0")

    @pytest.mark.parametrize("bad_version", ["", "abc", "1..2", "not.a.vers"])
    def test_invalid_versions(self, bad_version):
        with pytest.raises(ModuleValidationError):
            meta(version=bad_version).validate("1.0.0")

    def test_invalid_api_constraint(self):
        with pytest.raises(ModuleValidationError):
            meta(api_version=">=not-a-version").validate("1.0.0")

    def test_incompatible_core_api(self):
        with pytest.raises(IncompatibleModuleError) as exc:
            meta(api_version=">=2.0.0").validate("1.0.0")
        assert exc.value.context["core_version"] == "1.0.0"
        assert exc.value.context["required"] == ">=2.0.0"

    def test_api_compatible_range(self):
        meta(api_version=">=0.9,<2.0").validate("1.0.0")
        meta(api_version="1.0.0").validate("1.0.0")

    def test_duplicate_dependencies_rejected(self):
        with pytest.raises(ModuleValidationError):
            meta(
                dependencies=(
                    DependencySpec("x.y"),
                    DependencySpec("x.y"),
                )
            ).validate("1.0.0")

    def test_duplicate_dependencies_different_kinds_allowed(self):
        m = meta(
            dependencies=(
                DependencySpec("same.name"),
                DependencySpec("same.name", kind="service"),
            )
        )
        m.validate("1.0.0")

    def test_self_dependency_rejected(self):
        with pytest.raises(ModuleValidationError):
            meta(id="mod.self", dependencies=(DependencySpec("mod.self"),)).validate(
                "1.0.0"
            )

    @pytest.mark.parametrize("bad_cap", ["UPPER:cap", "1bad", "has space", 42])
    def test_invalid_capabilities(self, bad_cap):
        with pytest.raises(ModuleValidationError):
            meta(capabilities=(bad_cap,)).validate("1.0.0")

    def test_duplicate_capabilities_rejected(self):
        with pytest.raises(ModuleValidationError):
            meta(capabilities=("a:b", "a:b")).validate("1.0.0")

    def test_empty_name_rejected(self):
        with pytest.raises(ModuleValidationError):
            meta(name="").validate("1.0.0")

    def test_blank_tag_rejected(self):
        with pytest.raises(ModuleValidationError):
            meta(tags=(" ",)).validate("1.0.0")

    def test_too_many_dependencies(self):
        deps = tuple(DependencySpec(f"d.mod{i}") for i in range(513))
        with pytest.raises(ModuleValidationError):
            meta(dependencies=deps).validate("1.0.0")

    def test_non_spec_dependency_rejected(self):
        m = ModuleMetadata(id="m.a", name="A", version="1.0.0",
                           dependencies=("not-a-spec",))  # type: ignore[arg-type]
        with pytest.raises(ModuleValidationError):
            m.validate("1.0.0")

    def test_list_inputs_normalised_to_tuples(self):
        m = ModuleMetadata(
            id="m.a", name="A", version="1.0.0",
            dependencies=[DependencySpec("m.b")],
            capabilities=["c:d"], tags=["t"],
        )
        assert isinstance(m.dependencies, tuple)
        assert isinstance(m.capabilities, tuple)
        assert isinstance(m.tags, tuple)

    def test_as_dict(self):
        m = meta(dependencies=(DependencySpec("a.b"),), critical=True)
        d = m.as_dict()
        assert d["id"] == "mod.ok"
        assert d["critical"] is True
        assert d["dependencies"][0]["name"] == "a.b"


class TestModuleInfo:
    def test_from_metadata_and_as_dict(self):
        m = meta(capabilities=("c:d",))
        info = ModuleInfo.from_metadata(m, ModuleState.ACTIVE, error="")
        assert info.state is ModuleState.ACTIVE
        d = info.as_dict()
        assert d["id"] == "mod.ok"
        assert d["state"] == "ACTIVE"
        assert "instance" not in d  # snapshots never expose instances

    def test_frozen(self):
        info = ModuleInfo.from_metadata(meta(), ModuleState.REGISTERED)
        with pytest.raises(Exception):
            info.state = ModuleState.ACTIVE


class TestModuleBase:
    def test_abstract_initialize_enforced(self):
        class Incomplete(Module):
            metadata = meta(id="bad.incomplete", name="Bad", version="1.0.0")

        with pytest.raises(TypeError):
            Incomplete()  # type: ignore[abstract]

    def test_default_hooks_are_noops(self):
        class Minimal(Module):
            metadata = meta(id="min.one", name="Min", version="1.0.0")

            def initialize(self, context) -> None:
                self.seen = context

        m = Minimal()
        m.activate()
        m.suspend("test")
        m.resume()
        m.shutdown("test")
        assert m.health().status is HealthStatus.OK
        assert isinstance(m.health(), ModuleHealth)

    def test_get_module_metadata_from_class(self):
        class WithMeta(Module):
            metadata = meta(id="g.m", name="G", version="1.0.0")

            def initialize(self, context) -> None:
                pass

        assert get_module_metadata(WithMeta).id == "g.m"
        assert get_module_metadata(WithMeta()).id == "g.m"

    def test_get_module_metadata_property_style(self):
        class PropMeta(Module):
            @property
            def metadata(self) -> ModuleMetadata:
                return meta(id="p.m", name="P", version="1.0.0")

            def initialize(self, context) -> None:
                pass

        assert get_module_metadata(PropMeta()).id == "p.m"

    def test_get_module_metadata_missing(self):
        class NoMeta(Module):
            def initialize(self, context) -> None:
                pass

        with pytest.raises(ModuleValidationError):
            get_module_metadata(NoMeta())
