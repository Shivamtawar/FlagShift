import random

import pytest
from helpers import random_expression

from backend.core.constraints import Invariant, PolicySet
from backend.core.state import FlagSpace


def bits(space, states):
    return sorted(space.to_bits(s) for s in states)


def safe_bits(space, policies):
    return bits(space, (s for s in space.all_states() if policies.is_safe(s)))


def test_database_policy_safe_states(db_space, db_policies):
    # The five safe configurations include every step of the spec's example migration.
    assert safe_bits(db_space, db_policies) == ["0011", "0111", "1100", "1101", "1111"]


def test_spec_endpoints_are_valid_and_example_unsafe_states_are_not(db_space, db_policies):
    for good in ("1100", "0011"):
        assert db_policies.is_safe(db_space.from_bits(good))
    for bad in ("1000", "1001", "0101"):  # the invalid nodes drawn in the spec's graph
        assert not db_policies.is_safe(db_space.from_bits(bad))


@pytest.mark.parametrize(
    ("state", "broken"),
    [
        ("0101", ["read_availability"]),
        ("1001", ["old_database_dependency"]),
        ("1000", ["write_availability", "old_database_dependency"]),
        ("0000", ["read_availability", "write_availability"]),
        ("1100", []),
    ],
)
def test_violations_name_the_broken_invariants(db_space, db_policies, state, broken):
    found = db_policies.violations(db_space.from_bits(state))
    assert [v.name for v in found] == broken
    assert all(v.expression for v in found)


def test_no_dual_writes_keeps_endpoints_valid_but_removes_every_bridge_state(
    db_space, no_dual_write_policies
):
    # Both endpoints stay valid, but 1101, 1111 and 0111 each have two write flags on.
    assert safe_bits(db_space, no_dual_write_policies) == ["0011", "1100"]
    assert no_dual_write_policies.check_satisfiable().satisfiable
    # So the start state has no safe neighbour: the spec's impossible-transition case.
    start = db_space.from_bits("1100")
    assert not any(no_dual_write_policies.is_safe(n) for _, n in db_space.neighbours(start))


def test_z3_agrees_with_evaluator_on_every_state(db_space, db_policies, no_dual_write_policies):
    for policies in (db_policies, no_dual_write_policies):
        for state in db_space.all_states():
            assert policies.z3_violations(state) == policies.violations(state)


def test_z3_agrees_with_evaluator_on_random_policies():
    space = FlagSpace.of(["p", "q", "r", "s"])
    rng = random.Random(1234)
    for _ in range(60):
        policies = PolicySet.from_expressions(
            space, [(f"inv{i}", random_expression(rng, list(space.flags))) for i in range(3)]
        )
        for state in space.all_states():
            assert policies.z3_violations(state) == policies.violations(state)


def test_satisfiable_set_returns_a_safe_example(db_space, db_policies):
    result = db_policies.check_satisfiable()
    assert result.satisfiable
    assert result.conflicting == ()
    assert db_policies.is_safe(result.example)


def test_contradictory_policies_are_unsatisfiable_with_minimal_conflict(db_space):
    policies = PolicySet.from_expressions(
        db_space,
        [
            ("reads_on", "read_old_db"),
            ("harmless", "write_old_db or write_new_db"),
            ("reads_off", "not read_old_db"),
        ],
    )
    result = policies.check_satisfiable()
    assert not result.satisfiable
    assert result.example is None
    assert result.conflicting == ("reads_on", "reads_off")
    assert not any(policies.is_safe(s) for s in db_space.all_states())


def test_policy_set_rejects_duplicate_names(db_space):
    with pytest.raises(ValueError, match="duplicate invariant names: x"):
        PolicySet.from_expressions(db_space, [("x", "read_old_db"), ("x", "read_new_db")])


def test_invariant_with_unknown_flag_is_rejected(db_space):
    with pytest.raises(ValueError, match="unknown flag 'nope'"):
        Invariant.from_expression("bad", "read_old_db or nope", db_space.flags)


def test_is_safe_matches_violations_and_caches(db_space, db_policies):
    state = db_space.from_bits("0101")
    assert db_policies.is_safe(state) is False
    assert db_policies.is_safe(state) is False
    assert state in db_policies._safe_cache
