"""Flag state representation.

A configuration is a tuple of booleans in a fixed flag order, so ``(True, True, False, False)``
over ``[read_old_db, write_old_db, read_new_db, write_new_db]`` is the bit string ``1100``.
"""

from __future__ import annotations

import itertools
import re
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass

State = tuple[bool, ...]

IDENTIFIER = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
RESERVED_WORDS = frozenset({"and", "or", "not", "implies"})


class StateError(ValueError):
    """Raised for an invalid flag space or a state that does not fit it."""


def flag_name_problem(name: object) -> str | None:
    """Describe why ``name`` cannot be a flag name, or return None if it is fine."""
    if not isinstance(name, str):
        return f"flag name must be a string, got {type(name).__name__}"
    if not IDENTIFIER.fullmatch(name):
        return f"flag name {name!r} must match [A-Za-z_][A-Za-z0-9_]*"
    if name in RESERVED_WORDS:
        return f"flag name {name!r} is a reserved word in the policy language"
    return None


@dataclass(frozen=True)
class FlagSpace:
    """An ordered, duplicate-free set of Boolean flags."""

    flags: tuple[str, ...]

    def __post_init__(self) -> None:
        if not self.flags:
            raise StateError("a flag space needs at least one flag")
        for name in self.flags:
            problem = flag_name_problem(name)
            if problem:
                raise StateError(problem)
        if len(set(self.flags)) != len(self.flags):
            duplicates = sorted({f for f in self.flags if self.flags.count(f) > 1})
            raise StateError(f"duplicate flags: {', '.join(duplicates)}")

    @classmethod
    def of(cls, flags: Sequence[str]) -> FlagSpace:
        return cls(tuple(flags))

    def __len__(self) -> int:
        return len(self.flags)

    def check_state(self, state: Sequence[bool]) -> State:
        if len(state) != len(self.flags):
            raise StateError(f"state has {len(state)} values, expected {len(self.flags)}")
        if not all(isinstance(v, bool) for v in state):
            raise StateError("state values must be booleans")
        return tuple(state)

    def from_bits(self, bits: str) -> State:
        if len(bits) != len(self.flags) or set(bits) - {"0", "1"}:
            raise StateError(f"expected {len(self.flags)} characters of 0/1, got {bits!r}")
        return tuple(c == "1" for c in bits)

    def to_bits(self, state: Sequence[bool]) -> str:
        return "".join("1" if v else "0" for v in self.check_state(state))

    def from_mapping(self, values: Mapping[str, bool]) -> State:
        """Build a state from ``{flag: bool}``. Every flag must be present, none extra."""
        missing = [f for f in self.flags if f not in values]
        unknown = sorted(k for k in values if k not in self.flags)
        if missing or unknown:
            parts = []
            if missing:
                parts.append(f"missing flags: {', '.join(missing)}")
            if unknown:
                parts.append(f"unknown flags: {', '.join(map(str, unknown))}")
            raise StateError("; ".join(parts))
        return self.check_state([values[f] for f in self.flags])

    def to_mapping(self, state: Sequence[bool]) -> dict[str, bool]:
        return dict(zip(self.flags, self.check_state(state), strict=True))

    def neighbours(self, state: State) -> Iterator[tuple[str, State]]:
        """Yield every state reachable by flipping exactly one flag, with the flag flipped."""
        self.check_state(state)
        for i, flag in enumerate(self.flags):
            yield flag, state[:i] + (not state[i],) + state[i + 1 :]

    def diff(self, a: State, b: State) -> tuple[str, ...]:
        """Names of the flags whose values differ between two states."""
        self.check_state(a)
        self.check_state(b)
        return tuple(f for f, x, y in zip(self.flags, a, b, strict=True) if x != y)

    def all_states(self) -> Iterator[State]:
        """Every configuration (2**n of them). Only for small spaces, tests and tooling."""
        return itertools.product((False, True), repeat=len(self.flags))
