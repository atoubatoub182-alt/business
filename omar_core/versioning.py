"""Semantic versioning and version-constraint support (stdlib only).

Implements a pragmatic subset of SemVer 2.0:

* ``Version`` — ``MAJOR.MINOR.PATCH`` with optional pre-release
  (``-alpha.1``) and build metadata (``+build``; ignored for precedence).
  Short forms ``1`` and ``1.2`` are accepted and normalised.
* ``VersionConstraint`` — comma-separated clauses, e.g.
  ``">=1.0.0,<2.0.0"``.  Supported operators: ``>=``, ``<=``, ``>``,
  ``<``, ``==``, ``!=``, ``=``, ``~=`` (compatible release), ``*``
  (any) and the empty constraint (any).

No third-party dependency (``packaging`` is intentionally not used so
the core works in a bare interpreter).
"""

from __future__ import annotations

import re
from functools import total_ordering

from .errors import DependencyResolutionError

_VERSION_RE = re.compile(
    r"^\s*v?(?P<major>\d+)(?:\.(?P<minor>\d+))?(?:\.(?P<patch>\d+))?"
    r"(?:-(?P<pre>[0-9A-Za-z.-]+))?(?:\+(?P<build>[0-9A-Za-z.-]+))?\s*$"
)

_CLAUSE_RE = re.compile(r"^\s*(>=|<=|==|!=|~=|>|<|=)?\s*(.+?)\s*$")


def _pre_key(pre: str | None) -> tuple:
    """Sort key for pre-release identifiers (SemVer precedence rules)."""
    if pre is None:
        # A release outranks any pre-release of the same core version.
        return (1,)
    parts: list[tuple] = []
    for ident in pre.split("."):
        if ident.isdigit():
            parts.append((0, int(ident), ""))
        else:
            parts.append((1, 0, ident))
    return (0, tuple(parts))


@total_ordering
class Version:
    """An immutable semantic version."""

    __slots__ = ("major", "minor", "patch", "pre", "build")

    def __init__(
        self,
        major: int,
        minor: int = 0,
        patch: int = 0,
        pre: str | None = None,
        build: str | None = None,
    ) -> None:
        if major < 0 or minor < 0 or patch < 0:
            raise DependencyResolutionError(
                f"Version components must be non-negative: {major}.{minor}.{patch}",
                context={"major": major, "minor": minor, "patch": patch},
            )
        object.__setattr__(self, "major", int(major))
        object.__setattr__(self, "minor", int(minor))
        object.__setattr__(self, "patch", int(patch))
        object.__setattr__(self, "pre", pre)
        object.__setattr__(self, "build", build)

    # -- construction -----------------------------------------------------
    @classmethod
    def parse(cls, text: str) -> "Version":
        if not isinstance(text, str):
            raise DependencyResolutionError(
                f"Version must be a string, got {type(text).__name__}",
                context={"value": repr(text)},
            )
        m = _VERSION_RE.match(text)
        if not m:
            raise DependencyResolutionError(
                f"Invalid semantic version: {text!r}",
                context={"value": text},
            )
        return cls(
            int(m.group("major")),
            int(m.group("minor") or 0),
            int(m.group("patch") or 0),
            m.group("pre"),
            m.group("build"),
        )

    # -- immutability -----------------------------------------------------
    def __setattr__(self, name, value):  # pragma: no cover - guard
        raise AttributeError("Version is immutable")

    def __delattr__(self, name):  # pragma: no cover - guard
        raise AttributeError("Version is immutable")

    # -- comparison -------------------------------------------------------
    def _key(self) -> tuple:
        return (self.major, self.minor, self.patch, _pre_key(self.pre))

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, Version):
            return NotImplemented
        return self._key() == other._key()

    def __lt__(self, other: object) -> bool:
        if not isinstance(other, Version):
            return NotImplemented
        return self._key() < other._key()

    def __hash__(self) -> int:
        return hash((self.major, self.minor, self.patch, self.pre))

    def __str__(self) -> str:
        s = f"{self.major}.{self.minor}.{self.patch}"
        if self.pre:
            s += f"-{self.pre}"
        if self.build:
            s += f"+{self.build}"
        return s

    def __repr__(self) -> str:  # pragma: no cover - trivial
        return f"Version({str(self)!r})"


class VersionConstraint:
    """A comma-separated set of version clauses (all must hold)."""

    __slots__ = ("_clauses", "_raw")

    def __init__(self, clauses: tuple[tuple[str, Version], ...], raw: str) -> None:
        object.__setattr__(self, "_clauses", clauses)
        object.__setattr__(self, "_raw", raw)

    def __setattr__(self, name, value):  # pragma: no cover - guard
        raise AttributeError("VersionConstraint is immutable")

    @classmethod
    def parse(cls, text: str | None) -> "VersionConstraint":
        if text is None:
            return cls((), "*")
        if not isinstance(text, str):
            raise DependencyResolutionError(
                f"Version constraint must be a string, got {type(text).__name__}",
                context={"value": repr(text)},
            )
        raw = text.strip()
        if raw in ("", "*"):
            return cls((), "*")
        clauses: list[tuple[str, Version]] = []
        for part in raw.split(","):
            part = part.strip()
            if not part or part == "*":
                continue
            m = _CLAUSE_RE.match(part)
            if not m:
                raise DependencyResolutionError(
                    f"Invalid version constraint clause: {part!r}",
                    context={"constraint": text, "clause": part},
                )
            op = m.group(1) or "=="
            if op == "=":
                op = "=="
            try:
                ver = Version.parse(m.group(2))
            except DependencyResolutionError as exc:
                raise DependencyResolutionError(
                    f"Invalid version in constraint {text!r}: {exc.message}",
                    context={"constraint": text, "clause": part},
                ) from exc
            clauses.append((op, ver))
        return cls(tuple(clauses), raw)

    @property
    def clauses(self) -> tuple[tuple[str, Version], ...]:
        return self._clauses

    def satisfies(self, version: Version | str) -> bool:
        if isinstance(version, str):
            version = Version.parse(version)
        for op, bound in self._clauses:
            if op == ">=" and not version >= bound:
                return False
            if op == "<=" and not version <= bound:
                return False
            if op == ">" and not version > bound:
                return False
            if op == "<" and not version < bound:
                return False
            if op == "==" and not version == bound:
                return False
            if op == "!=" and not version != bound:
                return False
            if op == "~=":
                # Compatible release: >= bound and < next minor (if patch
                # present) or < next major (if only major.minor given).
                # We approximate with the bound's precision: bump the
                # last specified component.  Since Version normalises
                # missing parts to 0 we use patch-aware rule:
                #   ~=1.4.2 -> >=1.4.2, <1.5.0
                #   ~=1.4   -> >=1.4.0, <2.0.0  (detected via raw text)
                if not version >= bound:
                    return False
                # Reconstruct precision from the raw clause text.
                upper = self._compatible_upper(bound)
                if not version < upper:
                    return False
        return True

    def _compatible_upper(self, bound: Version) -> Version:
        # Find the raw version text for this bound to infer precision.
        # Fallback: treat as patch-level (>=x.y.z, <x.(y+1).0).
        for op, ver in self._clauses:
            if op == "~=" and ver == bound:
                # Count dots in the original raw string segment.
                # Simplest robust rule: if the raw constraint mentions
                # the bound with one dot, bump major; else bump minor.
                raw = self._raw
                # Locate the version token after ~=
                idx = raw.find("~=")
                token = raw[idx + 2 :].split(",")[0].strip().lstrip("v")
                dots = token.split("-")[0].split("+")[0].count(".")
                if dots <= 1:
                    return Version(bound.major + 1, 0, 0)
                return Version(bound.major, bound.minor + 1, 0)
        return Version(bound.major, bound.minor + 1, 0)

    def __str__(self) -> str:
        return self._raw

    def __repr__(self) -> str:  # pragma: no cover - trivial
        return f"VersionConstraint({self._raw!r})"

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, VersionConstraint):
            return NotImplemented
        return self._raw == other._raw

    def __hash__(self) -> int:
        return hash(self._raw)
