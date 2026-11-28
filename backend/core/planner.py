"""Transition planner: breadth-first search over safe flag states.

Every configuration is a node and two nodes are adjacent when exactly one flag differs. Unsafe
nodes are never entered. With equal cost per flag change, BFS returns a shortest safe path. The
graph is generated lazily, so only reachable safe states are ever visited.

The four outcomes are deliberately distinct:

* ``FOUND``: a shortest safe path exists and is returned.
* ``INVALID_ENDPOINT``: the start or target already breaks an invariant, so nothing is searched.
* ``NO_PATH``: the search was exhaustive and the target is unreachable through safe states.
* ``SEARCH_LIMIT``: a state or time budget ran out. This is inconclusive, not proof of
  impossibility.

The planner never relaxes a policy to find a path. Guards (runtime readiness checks) are not
modelled here, so a returned path is conditional on them passing when it is executed.
"""

from __future__ import annotations

import time
from collections import deque
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field, replace
from enum import StrEnum

from backend.core.config import FlagShiftConfig, GuardSpec
from backend.core.constraints import PolicySet, Violation
from backend.core.state import FlagSpace, State

DEFAULT_MAX_STATES = 10_000


class PlanStatus(StrEnum):
    FOUND = "FOUND"
    INVALID_ENDPOINT = "INVALID_ENDPOINT"
    NO_PATH = "NO_PATH"
    SEARCH_LIMIT = "SEARCH_LIMIT"


class PlannerError(RuntimeError):
    """The policy validator failed. This is never reported as a planning verdict."""


@dataclass(frozen=True)
class Step:
    """One single-flag change on a plan. ``index`` starts at 1."""

    index: int
    flag: str
    from_value: bool
    to_value: bool
    before: State
    after: State


@dataclass(frozen=True)
class PlanResult:
    status: PlanStatus
    space: FlagSpace
    start: State
    target: State
    path: tuple[State, ...] = ()
    steps: tuple[Step, ...] = ()
    bridging_flags: tuple[str, ...] = ()
    states_visited: int = 0
    detail: str = ""
    endpoint_violations: dict[str, tuple[Violation, ...]] = field(default_factory=dict)
    conflicting_invariants: tuple[str, ...] = ()

    @property
    def found(self) -> bool:
        return self.status is PlanStatus.FOUND

    def format(self, guards: Sequence[GuardSpec] = ()) -> str:
        return format_plan(self, guards)


def plan(
    policies: PolicySet,
    start: State,
    target: State,
    *,
    max_states: int = DEFAULT_MAX_STATES,
    deadline_seconds: float | None = None,
    clock: Callable[[], float] = time.monotonic,
) -> PlanResult:
    """Find a shortest sequence of single-flag changes from ``start`` to ``target``.

    ``max_states`` caps how many distinct safe states are held at once, including the start.
    ``deadline_seconds`` caps wall-clock time. Hitting either returns SEARCH_LIMIT.
    A failure inside the policy validator raises PlannerError rather than returning a verdict.
    """
    if max_states < 1:
        raise ValueError("max_states must be at least 1")
    space = policies.space
    start = space.check_state(start)
    target = space.check_state(target)

    def guarded(fn, state):
        try:
            return fn(state)
        except Exception as exc:
            raise PlannerError(
                f"policy validation failed for state {space.to_bits(state)}: {exc}"
            ) from exc

    def result(status: PlanStatus, **fields) -> PlanResult:
        return PlanResult(status, space, start, target, **fields)

    bad = {
        label: guarded(policies.violations, state)
        for label, state in (("start", start), ("target", target))
        if not guarded(policies.is_safe, state)
    }
    if bad:
        described = "; ".join(
            f"{label} state {space.to_bits(state)} breaks {', '.join(v.name for v in bad[label])}"
            for label, state in (("start", start), ("target", target))
            if label in bad
        )
        return result(PlanStatus.INVALID_ENDPOINT, detail=described, endpoint_violations=bad)

    if start == target:
        return _found(result, space, [start], visited=1)

    started_at = clock()
    parent: dict[State, State | None] = {start: None}
    queue = deque([start])
    while queue:
        if deadline_seconds is not None and clock() - started_at > deadline_seconds:
            return result(
                PlanStatus.SEARCH_LIMIT,
                states_visited=len(parent),
                detail=f"deadline of {deadline_seconds}s exceeded",
            )
        state = queue.popleft()
        for _, nxt in space.neighbours(state):
            if nxt in parent or not guarded(policies.is_safe, nxt):
                continue
            if len(parent) >= max_states:
                return result(
                    PlanStatus.SEARCH_LIMIT,
                    states_visited=len(parent),
                    detail=f"state limit of {max_states} reached",
                )
            parent[nxt] = state
            if nxt == target:
                return _found(result, space, _trace(parent, nxt), visited=len(parent))
            queue.append(nxt)
    return result(
        PlanStatus.NO_PATH,
        states_visited=len(parent),
        detail=(
            f"exhaustive search of {len(parent)} reachable safe "
            f"state{'s' if len(parent) != 1 else ''} found no path to the target"
        ),
    )


def plan_config(config: FlagShiftConfig, current: State, **options) -> PlanResult:
    """Plan from ``current`` to the config's target under the config's policies.

    If an endpoint is invalid because the policy set can never be satisfied, the result names
    the smallest group of invariants that contradict each other.
    """
    outcome = plan(config.policies, current, config.target, **options)
    if outcome.status is PlanStatus.INVALID_ENDPOINT:
        satisfiable = config.policies.check_satisfiable()
        if not satisfiable.satisfiable:
            names = ", ".join(satisfiable.conflicting)
            return replace(
                outcome,
                detail=f"policy set is unsatisfiable: no state satisfies all of {names}",
                conflicting_invariants=satisfiable.conflicting,
            )
    return outcome


def _trace(parent: dict[State, State | None], end: State) -> list[State]:
    path: list[State] = []
    node: State | None = end
    while node is not None:
        path.append(node)
        node = parent[node]
    return path[::-1]


def _found(result, space: FlagSpace, path: list[State], visited: int) -> PlanResult:
    steps = []
    for i, (before, after) in enumerate(zip(path, path[1:], strict=False), start=1):
        (flag,) = space.diff(before, after)
        pos = space.flags.index(flag)
        steps.append(Step(i, flag, before[pos], after[pos], before, after))
    endpoint_diff = set(space.diff(path[0], path[-1]))
    touched = {s.flag for s in steps}
    bridging = tuple(f for f in space.flags if f in touched and f not in endpoint_diff)
    return result(
        PlanStatus.FOUND,
        path=tuple(path),
        steps=tuple(steps),
        bridging_flags=bridging,
        states_visited=visited,
        detail=f"{len(steps)} transition(s)",
    )


def _on_off(value: bool) -> str:
    return "ON" if value else "OFF"


def format_plan(result: PlanResult, guards: Sequence[GuardSpec] = ()) -> str:
    """Render a result as plain text for the CLI, API and logs."""
    space = result.space
    lines = [
        f"Current state: {space.to_bits(result.start)}",
        f"Target state:  {space.to_bits(result.target)}",
        "",
    ]
    if result.status is PlanStatus.INVALID_ENDPOINT:
        lines.append(f"Cannot plan: {result.detail}.")
        lines.append("Nothing was searched and nothing will be executed.")
    elif result.status is PlanStatus.NO_PATH:
        lines.append(f"No safe path exists: {result.detail}.")
        lines.append(
            "Policies were not weakened. Revise the architecture, add a bridging mechanism, "
            "or change the policies explicitly."
        )
    elif result.status is PlanStatus.SEARCH_LIMIT:
        lines.append(f"Search stopped: {result.detail}.")
        lines.append("This is inconclusive. It does not mean that no safe path exists.")
    else:
        lines.extend(_format_found(result, guards))
    return "\n".join(lines)


def _format_found(result: PlanResult, guards: Sequence[GuardSpec]) -> list[str]:
    if not result.steps:
        return ["Already at the target state. No transitions needed."]
    width = max(len(s.flag) for s in result.steps)
    applied_guards: set[str] = set()
    lines = ["Safe transition plan:"]
    for step in result.steps:
        required = [
            g.check
            for g in guards
            if g.flag == step.flag and g.when == ("enabling" if step.to_value else "disabling")
        ]
        applied_guards.update(required)
        note = f" (guard required: {', '.join(required)})" if required else ""
        lines.append(
            f"  {step.index}. {step.flag + ':':<{width + 1}} "
            f"{_on_off(step.from_value):<3} -> {_on_off(step.to_value)}{note}"
        )
    lines.append("")
    count = len(result.steps)
    lines.append(f"{count} transition{'s' if count != 1 else ''}, 0 policy violations.")
    if result.bridging_flags:
        lines.append(
            f"Temporarily changes and restores: {', '.join(result.bridging_flags)} "
            "(needed to avoid unsafe intermediate states)."
        )
    if applied_guards:
        lines.append(
            "This plan is conditional on the listed guards passing when each step is executed."
        )
    return lines
