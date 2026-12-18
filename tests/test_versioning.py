"""Version parsing, ordering and constraint tests."""

import pytest

from omar_core import Version, VersionConstraint
from omar_core.errors import DependencyResolutionError


class TestVersionParsing:
    def test_full_version(self):
        v = Version.parse("1.2.3")
        assert (v.major, v.minor, v.patch) == (1, 2, 3)
        assert v.pre is None and v.build is None

    def test_short_versions_normalise(self):
        assert str(Version.parse("1")) == "1.0.0"
        assert str(Version.parse("1.2")) == "1.2.0"
        assert str(Version.parse("v2.0.1")) == "2.0.1"

    def test_pre_release_and_build(self):
        v = Version.parse("1.0.0-alpha.1+build5")
        assert v.pre == "alpha.1"
        assert v.build == "build5"
        assert str(v) == "1.0.0-alpha.1+build5"

    @pytest.mark.parametrize("bad", ["", "abc", "1.2.3.4", "1..2", "x1.0.0", None, 5])
    def test_invalid_versions_rejected(self, bad):
        with pytest.raises(DependencyResolutionError):
            Version.parse(bad)

    def test_negative_components_rejected(self):
        with pytest.raises(DependencyResolutionError):
            Version(-1, 0, 0)

    def test_immutable(self):
        v = Version.parse("1.0.0")
        with pytest.raises(AttributeError):
            v.major = 2
        with pytest.raises(AttributeError):
            del v.major


class TestVersionOrdering:
    def test_semver_order(self):
        assert Version.parse("1.0.0") < Version.parse("1.0.1")
        assert Version.parse("1.0.1") < Version.parse("1.1.0")
        assert Version.parse("1.9.9") < Version.parse("2.0.0")

    def test_pre_release_precedes_release(self):
        assert Version.parse("1.0.0-alpha") < Version.parse("1.0.0")
        assert Version.parse("1.0.0-alpha") < Version.parse("1.0.0-beta")
        assert Version.parse("1.0.0-alpha.1") < Version.parse("1.0.0-alpha.2")
        assert Version.parse("1.0.0-alpha") < Version.parse("1.0.0-beta.1")

    def test_numeric_identifiers_sort_numerically(self):
        assert Version.parse("1.0.0-2") < Version.parse("1.0.0-10")

    def test_build_metadata_ignored_for_precedence(self):
        assert Version.parse("1.0.0+a") == Version.parse("1.0.0+b")
        assert not (Version.parse("1.0.0+a") < Version.parse("1.0.0+b"))

    def test_equality_and_hash(self):
        a, b = Version.parse("1.2.3"), Version.parse("1.2.3")
        assert a == b and hash(a) == hash(b)
        assert a != Version.parse("1.2.4")
        assert a != "1.2.3"  # not comparable -> NotImplemented -> False

    def test_ordering_with_non_version_not_implemented(self):
        with pytest.raises(TypeError):
            Version.parse("1.0.0") < "2.0.0"


class TestConstraints:
    @pytest.mark.parametrize(
        "constraint,version,expected",
        [
            ("", "1.0.0", True),
            ("*", "9.9.9", True),
            (">=1.0.0", "1.0.0", True),
            (">=1.0.0", "0.9.9", False),
            ("<2.0.0", "1.9.9", True),
            ("<2.0.0", "2.0.0", False),
            (">=1.0.0,<2.0.0", "1.5.0", True),
            (">=1.0.0,<2.0.0", "2.0.0", False),
            ("==1.2.3", "1.2.3", True),
            ("=1.2.3", "1.2.3", True),
            ("!=1.2.3", "1.2.4", True),
            ("!=1.2.3", "1.2.3", False),
            ("~=1.4.2", "1.4.9", True),
            ("~=1.4.2", "1.5.0", False),
            ("~=1.4", "1.9.0", True),
            ("~=1.4", "2.0.0", False),
            (">1.0.0", "1.0.0", False),
            ("<=1.0.0", "1.0.0", True),
        ],
    )
    def test_satisfies(self, constraint, version, expected):
        c = VersionConstraint.parse(constraint)
        assert c.satisfies(version) is expected

    def test_none_constraint_is_any(self):
        c = VersionConstraint.parse(None)
        assert c.satisfies("0.0.1")

    @pytest.mark.parametrize("bad", [">=notaversion", "!!1.0", ">=1.0.0,<bad"])
    def test_invalid_constraints_rejected(self, bad):
        with pytest.raises(DependencyResolutionError):
            VersionConstraint.parse(bad)

    def test_non_string_constraint_rejected(self):
        with pytest.raises(DependencyResolutionError):
            VersionConstraint.parse(42)

    def test_str_roundtrip(self):
        c = VersionConstraint.parse(">=1.0.0,<2.0.0")
        assert str(c) == ">=1.0.0,<2.0.0"

    def test_equality_by_text(self):
        assert VersionConstraint.parse("*") == VersionConstraint.parse("*")
        assert hash(VersionConstraint.parse("*")) == hash(VersionConstraint.parse("*"))
