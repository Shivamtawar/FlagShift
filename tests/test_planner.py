import itertools
import random
from pathlib import Path

import pytest
from helpers import random_expression

from backend.core.config import GuardSpec, load_config
from backend.core.constraints import PolicySet
from backend.core.planner import (
    PlannerError,
    PlanStatus,
    format_plan,
    plan,
    plan_config,
)
from backend.core.state import FlagSpace

DEMO_CONFIG = Path(__file__).resolve().parent.parent / "demo" / "flagshift.yaml"


def run(space, policies, start, target, **options):
    return plan(policies, space.from_bits(start), space.from_bits(target), **options)


def path_bits(space, result):
    return [space.to_bits(s) for s in result.path]


# --- the spec's example migration -------------------------------------------------------


def test_database_migration_finds_the_spec_path(db_space, db_policies):
    result = run(db_space, db_policies, "1100", "0011")
    assert result.status is PlanStatus.FOUND
    assert path_bits(db_space, result) == ["1100", "1101", "1111", "0111", "0011"]
    assert [(s.flag, s.from_value, s.to_value) for s in result.steps] == [
        ("write_new_db", False, True),
        ("read_new_db", False, True),
        ("read_old_db", True, False),
        ("write_old_db", True, False),
    ]
    assert [s.index for s in result.steps] == [1, 2, 3, 4]
    assert result.bridging_flags == ()
    assert result.found


def test_start_equal_to_target_needs_no_steps(db_space, db_policies):
    result = run(db_space, db_policies, "1100", "1100")
    assert result.status is PlanStatus.FOUND
    assert result.path == (db_space.from_bits("1100"),)
    assert result.steps == ()
    assert "No transitions needed" in format_plan(result)


def test_reverse_migration_is_also_found(db_space, db_policies):
    result = run(db_space, db_policies, "0011", "1100")
    assert path_bits(db_space, result) == ["0011", "0111", "1111", "1101", "1100"]


def test_planning_is_deterministic(db_space, db_policies):
    first = run(db_space, db_policies, "1100", "0011")
    again = plan(db_policies, db_space.from_bits("1100"), db_space.from_bits("0011"))
    assert first.path == again.path


# --- invalid endpoints --------------------------------------------------------------------


def test_invalid_start_is_rejected_before_any_search(db_space, db_policies):
    result = run(db_space, db_policies, "1000", "0011")
    assert result.status is PlanStatus.INVALID_ENDPOINT
    assert result.path == () and result.steps == ()
    assert result.states_visited == 0
    assert list(result.endpoint_violations) == ["start"]
    assert [v.name for v in result.endpoint_violations["start"]] == [
        "write_availability",
        "old_database_dependency",
    ]
    assert "start state 1000 breaks write_availability, old_database_dependency" in result.detail


def test_invalid_target_is_rejected(db_space, db_policies):
    result = run(db_space, db_policies, "1100", "0101")
    assert result.status is PlanStatus.INVALID_ENDPOINT
    assert list(result.endpoint_violations) == ["target"]
    assert [v.name for v in result.endpoint_violations["target"]] == ["read_availability"]


def test_both_endpoints_invalid_reports_both(db_space, db_policies):
    result = run(db_space, db_policies, "0000", "1000")
    assert result.status is PlanStatus.INVALID_ENDPOINT
    assert set(result.endpoint_violations) == {"start", "target"}


def test_contradictory_policies_report_the_conflict(db_space):
    config = load_config(DEMO_CONFIG)
    policies = PolicySet.from_expressions(
        db_space,
        [("reads_on", "read_old_db"), ("reads_off", "not read_old_db")],
    )
    broken = type(config)(config.version, config.environment, config.space, policies, config.target)
    result = plan_config(broken, config.space.from_bits("1100"))
    assert result.status is PlanStatus.INVALID_ENDPOINT
    assert result.conflicting_invariants == ("reads_on", "reads_off")
    assert "unsatisfiable" in result.detail


def test_plan_config_without_contradiction_leaves_result_alone(db_space):
    config = load_config(DEMO_CONFIG)
    result = plan_config(config, config.space.from_bits("1000"))
    assert result.status is PlanStatus.INVALID_ENDPOINT
    assert result.conflicting_invariants == ()


# --- impossible transitions ---------------------------------------------------------------


def test_no_dual_writes_gives_no_path_after_exhaustive_search(db_space, no_dual_write_policies):
    result = run(db_space, no_dual_write_policies, "1100", "0011")
    assert result.status is PlanStatus.NO_PATH
    assert result.path == ()
    assert result.states_visited == 1  # 1100 has no safe neighbour to expand into
    assert "exhaustive" in result.detail
    assert not result.found


def test_no_path_never_relaxes_policies(db_space, no_dual_write_policies):
    before = no_dual_write_policies.invariants
    run(db_space, no_dual_write_policies, "1100", "0011")
    assert no_dual_write_policies.invariants == before


# --- search budgets -----------------------------------------------------------------------


def test_state_limit_boundary(db_space, db_policies):
    # The migration discovers exactly five states.
    assert run(db_space, db_policies, "1100", "0011", max_states=5).status is PlanStatus.FOUND
    limited = run(db_space, db_policies, "1100", "0011", max_states=4)
    assert limited.status is PlanStatus.SEARCH_LIMIT
    assert limited.path == ()
    assert "state limit of 4" in limited.detail


def test_search_limit_is_not_reported_as_no_path(db_space, db_policies):
    result = run(db_space, db_policies, "1100", "0011", max_states=1)
    assert result.status is PlanStatus.SEARCH_LIMIT
    text = format_plan(result)
    assert "inconclusive" in text
    assert "No safe path exists" not in text


def test_max_states_must_be_positive(db_space, db_policies):
    with pytest.raises(ValueError):
        run(db_space, db_policies, "1100", "0011", max_states=0)


def test_deadline_returns_search_limit(db_space, db_policies):
    ticks = itertools.count()
    result = run(
        db_space, db_policies, "1100", "0011", deadline_seconds=0, clock=lambda: next(ticks)
    )
    assert result.status is PlanStatus.SEARCH_LIMIT
    assert "deadline" in result.detail


def test_generous_deadline_does_not_interfere(db_space, db_policies):
    result = run(db_space, db_policies, "1100", "0011", deadline_seconds=60)
    assert result.status is PlanStatus.FOUND


# --- bridging flags -----------------------------------------------------------------------


@pytest.fixture
def bridge():
    space = FlagSpace.of(["a", "b", "c"])
    policies = PolicySet.from_expressions(
        space, [("some_on", "a or b"), ("both_need_bridge", "(a and b) implies c")]
    )
    return space, policies


def test_path_may_change_a_flag_that_is_equal_at_both_ends(bridge):
    space, policies = bridge
    # a->b directly is impossible: 110 breaks the bridge rule and 000 breaks some_on.
    result = run(space, policies, "100", "010")
    assert result.status is PlanStatus.FOUND
    assert path_bits(space, result) == ["100", "101", "111", "011", "010"]
    assert result.bridging_flags == ("c",)
    assert "Temporarily changes and restores: c" in format_plan(result)


# --- validator failures -------------------------------------------------------------------


def test_validator_error_is_raised_not_reported_as_a_verdict(db_space):
    class Broken(PolicySet):
        def is_safe(self, state):
            raise RuntimeError("solver crashed")

    policies = Broken.from_expressions(db_space, [("r", "read_old_db or read_new_db")])
    with pytest.raises(PlannerError, match="solver crashed"):
        run(db_space, policies, "1100", "0011")


# --- explanations -------------------------------------------------------------------------


def test_format_matches_the_spec_style(db_space, db_policies):
    guards = (GuardSpec("read_new_db", "enabling", "database_sync_complete"),)
    text = format_plan(run(db_space, db_policies, "1100", "0011"), guards)
    assert text.splitlines() == [
        "Current state: 1100",
        "Target state:  0011",
        "",
        "Safe transition plan:",
        "  1. write_new_db: OFF -> ON",
        "  2. read_new_db:  OFF -> ON (guard required: database_sync_complete)",
        "  3. read_old_db:  ON  -> OFF",
        "  4. write_old_db: ON  -> OFF",
        "",
        "4 transitions, 0 policy violations.",
        "This plan is conditional on the listed guards passing when each step is executed.",
    ]


def test_guard_only_applies_in_its_direction(db_space, db_policies):
    guards = (GuardSpec("read_new_db", "disabling", "x"),)
    text = format_plan(run(db_space, db_policies, "1100", "0011"), guards)
    assert "guard required" not in text


def test_format_for_no_path_and_invalid(db_space, no_dual_write_policies, db_policies):
    no_path = format_plan(run(db_space, no_dual_write_policies, "1100", "0011"))
    assert "No safe path exists" in no_path
    assert "Policies were not weakened" in no_path
    invalid = format_plan(run(db_space, db_policies, "1000", "0011"))
    assert "Cannot plan" in invalid
    assert "nothing will be executed" in invalid


def test_plan_config_uses_the_config_target():
    config = load_config(DEMO_CONFIG)
    result = plan_config(config, config.space.from_bits("1100"))
    assert result.status is PlanStatus.FOUND
    assert config.space.to_bits(result.path[-1]) == "0011"
    assert result.format(config.guards).count("guard required") == 1


# --- property test against an independent reference ---------------------------------------


def reference_distances(space, policies, start):
    """Bellman-Ford style relaxation, structured differently from the planner's BFS."""
    safe = {s for s in space.all_states() if not policies.violations(s)}
    dist = {start: 0}
    changed = True
    while changed:
        changed = False
        for state in safe:
            if state not in dist:
                continue
            for _, nxt in space.neighbours(state):
                if nxt in safe and dist.get(nxt, 10**9) > dist[state] + 1:
                    dist[nxt] = dist[state] + 1
                    changed = True
    return dist


def test_planner_matches_reference_on_random_policies():
    space = FlagSpace.of(["p", "q", "r", "s", "t"])
    rng = random.Random(2024)
    outcomes = {PlanStatus.FOUND: 0, PlanStatus.NO_PATH: 0}
    for _ in range(150):
        policies = PolicySet.from_expressions(
            space, [(f"inv{i}", random_expression(rng, list(space.flags))) for i in range(2)]
        )
        safe = [s for s in space.all_states() if policies.is_safe(s)]
        if len(safe) < 2:
            continue
        start, target = rng.sample(safe, 2)
        result = plan(policies, start, target)
        expected = reference_distances(space, policies, start)
        if target in expected:
            assert result.status is PlanStatus.FOUND
            path = result.path
            assert path[0] == start and path[-1] == target
            assert len(path) - 1 == expected[target]  # shortest
            assert len(set(path)) == len(path)  # no repeated states
            assert all(policies.is_safe(s) for s in path)  # every step safe
            assert all(len(space.diff(a, b)) == 1 for a, b in zip(path, path[1:], strict=False))
        else:
            assert result.status is PlanStatus.NO_PATH
        outcomes[result.status] += 1
    assert all(outcomes.values()), f"random cases should hit both outcomes: {outcomes}"
