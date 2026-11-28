import pytest

from backend.core.state import FlagSpace, StateError, flag_name_problem


@pytest.fixture
def space():
    return FlagSpace.of(["a", "b", "c"])


def test_bits_round_trip(space):
    state = space.from_bits("101")
    assert state == (True, False, True)
    assert space.to_bits(state) == "101"


@pytest.mark.parametrize("bits", ["10", "1011", "1a1", "", "1 1"])
def test_from_bits_rejects_bad_input(space, bits):
    with pytest.raises(StateError):
        space.from_bits(bits)


def test_mapping_round_trip(space):
    state = space.from_mapping({"c": True, "a": False, "b": True})
    assert state == (False, True, True)
    assert space.to_mapping(state) == {"a": False, "b": True, "c": True}


def test_mapping_must_match_flags_exactly(space):
    with pytest.raises(StateError, match="missing flags: c"):
        space.from_mapping({"a": True, "b": False})
    with pytest.raises(StateError, match="unknown flags: z"):
        space.from_mapping({"a": True, "b": False, "c": True, "z": True})


def test_mapping_values_must_be_booleans(space):
    with pytest.raises(StateError, match="booleans"):
        space.from_mapping({"a": 1, "b": 0, "c": 1})


def test_check_state_rejects_wrong_length(space):
    with pytest.raises(StateError):
        space.check_state((True, False))


def test_neighbours_flip_exactly_one_flag(space):
    state = (True, False, True)
    found = list(space.neighbours(state))
    assert [flag for flag, _ in found] == ["a", "b", "c"]
    for flag, nxt in found:
        assert space.diff(state, nxt) == (flag,)


def test_diff(space):
    assert space.diff((True, True, False), (False, True, True)) == ("a", "c")
    assert space.diff((True, True, False), (True, True, False)) == ()


def test_all_states_is_complete_and_ascending(space):
    states = list(space.all_states())
    assert len(states) == 8 == len(set(states))
    assert [space.to_bits(s) for s in states] == [format(i, "03b") for i in range(8)]


@pytest.mark.parametrize(
    "flags", [[], ["a", "a"], ["and"], ["not"], ["1a"], ["a-b"], ["a b"], [""], ["a", 3]]
)
def test_invalid_flag_spaces(flags):
    with pytest.raises(StateError):
        FlagSpace.of(flags)


def test_flag_name_problem():
    assert flag_name_problem("read_old_db") is None
    assert flag_name_problem("implies")
    assert flag_name_problem("flag.name")
    assert flag_name_problem(5)
