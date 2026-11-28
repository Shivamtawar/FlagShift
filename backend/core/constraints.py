"""Safety invariants over flag states.

Invariants are checked two ways. The AST evaluator is fast and drives the planner. Z3 compiles
the same AST and is the formal reference: it explains violations, detects contradictory policy
sets, and is cross-checked against the evaluator in the tests. Z3 validates declared invariants
only; it says nothing about the correctness of application code.
"""

from __future__ import annotations

from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass

import z3

from backend.core.policy_parser import And, Expr, Implies, Not, Or, Var, parse_expression
from backend.core.state import FlagSpace, State


def evaluate(expr: Expr, assignment: Mapping[str, bool]) -> bool:
    """Evaluate an expression under a ``{flag: bool}`` assignment."""
    match expr:
        case Var(name):
            return assignment[name]
        case Not(operand):
            return not evaluate(operand, assignment)
        case And(left, right):
            return evaluate(left, assignment) and evaluate(right, assignment)
        case Or(left, right):
            return evaluate(left, assignment) or evaluate(right, assignment)
        case Implies(left, right):
            return (not evaluate(left, assignment)) or evaluate(right, assignment)
    raise TypeError(f"not an expression: {expr!r}")


def to_z3(expr: Expr, variables: Mapping[str, z3.BoolRef]) -> z3.BoolRef:
    """Compile an expression to a Z3 Boolean formula."""
    match expr:
        case Var(name):
            return variables[name]
        case Not(operand):
            return z3.Not(to_z3(operand, variables))
        case And(left, right):
            return z3.And(to_z3(left, variables), to_z3(right, variables))
        case Or(left, right):
            return z3.Or(to_z3(left, variables), to_z3(right, variables))
        case Implies(left, right):
            return z3.Implies(to_z3(left, variables), to_z3(right, variables))
    raise TypeError(f"not an expression: {expr!r}")


@dataclass(frozen=True)
class Invariant:
    name: str
    expression: str
    ast: Expr

    @classmethod
    def from_expression(cls, name: str, expression: str, flags: Collection[str]) -> Invariant:
        return cls(name, expression, parse_expression(expression, flags))


@dataclass(frozen=True)
class Violation:
    name: str
    expression: str


@dataclass(frozen=True)
class SatisfiabilityResult:
    """Whether any state satisfies every invariant.

    If satisfiable, ``example`` is one safe state. If not, ``conflicting`` is a minimal set of
    invariant names that cannot hold together.
    """

    satisfiable: bool
    example: State | None = None
    conflicting: tuple[str, ...] = ()


class PolicySet:
    """A flag space plus the invariants that every state on a path must satisfy."""

    def __init__(self, space: FlagSpace, invariants: Iterable[Invariant]) -> None:
        self.space = space
        self.invariants = tuple(invariants)
        names = [inv.name for inv in self.invariants]
        if len(set(names)) != len(names):
            dupes = sorted({n for n in names if names.count(n) > 1})
            raise ValueError(f"duplicate invariant names: {', '.join(dupes)}")
        self._safe_cache: dict[State, bool] = {}

    @classmethod
    def from_expressions(
        cls, space: FlagSpace, expressions: Iterable[tuple[str, str]]
    ) -> PolicySet:
        return cls(space, [Invariant.from_expression(n, e, space.flags) for n, e in expressions])

    def violations(self, state: State) -> tuple[Violation, ...]:
        """The invariants ``state`` breaks, in declaration order (fast evaluator)."""
        assignment = self.space.to_mapping(state)
        return tuple(
            Violation(inv.name, inv.expression)
            for inv in self.invariants
            if not evaluate(inv.ast, assignment)
        )

    def is_safe(self, state: State) -> bool:
        """True if ``state`` breaks no invariant. Results are cached per state."""
        cached = self._safe_cache.get(state)
        if cached is None:
            cached = not self.violations(state)
            self._safe_cache[state] = cached
        return cached

    def _z3_variables(self) -> dict[str, z3.BoolRef]:
        return {flag: z3.Bool(flag) for flag in self.space.flags}

    def z3_violations(self, state: State) -> tuple[Violation, ...]:
        """Same as ``violations`` but decided by Z3. Used as the formal reference."""
        variables = self._z3_variables()
        solver = z3.Solver()
        for flag, value in self.space.to_mapping(state).items():
            solver.add(variables[flag] == value)
        broken = []
        for inv in self.invariants:
            solver.push()
            solver.add(z3.Not(to_z3(inv.ast, variables)))
            if solver.check() == z3.sat:
                broken.append(Violation(inv.name, inv.expression))
            solver.pop()
        return tuple(broken)

    def check_satisfiable(self) -> SatisfiabilityResult:
        """Is there any state that satisfies all invariants at once?

        An unsatisfiable set means no state, including the target, can ever be valid.
        """
        variables = self._z3_variables()
        formulas = [to_z3(inv.ast, variables) for inv in self.invariants]
        solver = z3.Solver()
        for formula in formulas:
            solver.add(formula)
        if solver.check() == z3.sat:
            model = solver.model()
            example = tuple(
                z3.is_true(model.eval(variables[flag], model_completion=True))
                for flag in self.space.flags
            )
            return SatisfiabilityResult(True, example=example)
        return SatisfiabilityResult(False, conflicting=self._minimal_conflict(formulas))

    def _minimal_conflict(self, formulas: list[z3.BoolRef]) -> tuple[str, ...]:
        """Drop invariants one at a time while the rest stay unsatisfiable."""
        keep = list(range(len(formulas)))
        for i in list(keep):
            trial = [j for j in keep if j != i]
            solver = z3.Solver()
            for j in trial:
                solver.add(formulas[j])
            if solver.check() == z3.unsat:
                keep = trial
        return tuple(self.invariants[i].name for i in keep)
