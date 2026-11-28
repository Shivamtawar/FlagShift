from pathlib import Path

import pytest
import yaml

from backend.core.config import (
    ConfigError,
    ExecutionSettings,
    GuardSpec,
    load_config,
    parse_config,
)

DEMO_CONFIG = Path(__file__).resolve().parent.parent / "demo" / "flagshift.yaml"


def valid_raw():
    return {
        "version": "1.0",
        "environment": "production",
        "flags": ["a", "b"],
        "invariants": [{"name": "either", "expression": "a or b"}],
        "target": {"a": False, "b": True},
    }


def parse_raw(raw):
    return parse_config(yaml.safe_dump(raw))


def errors_for(raw):
    with pytest.raises(ConfigError) as info:
        parse_raw(raw)
    return info.value.errors


def test_demo_config_loads():
    config = load_config(DEMO_CONFIG)
    assert config.environment == "production"
    assert config.space.flags == ("read_old_db", "write_old_db", "read_new_db", "write_new_db")
    assert config.space.to_bits(config.target) == "0011"
    assert [i.name for i in config.policies.invariants] == [
        "read_availability",
        "write_availability",
        "new_database_dependency",
        "old_database_dependency",
    ]
    assert config.guards == (GuardSpec("read_new_db", "enabling", "database_sync_complete"),)
    assert config.execution == ExecutionSettings(True, True, True, True)


def test_demo_config_target_is_safe_and_policies_satisfiable():
    config = load_config(DEMO_CONFIG)
    assert config.policies.is_safe(config.target)
    assert config.policies.check_satisfiable().satisfiable


def test_optional_sections_default_safely():
    config = parse_raw(valid_raw())
    assert config.guards == ()
    assert config.execution == ExecutionSettings()
    assert config.execution.dry_run and config.execution.approval_required


def test_execution_overrides():
    raw = valid_raw() | {"execution": {"dry_run": False}}
    config = parse_raw(raw)
    assert config.execution.dry_run is False
    assert config.execution.stop_on_drift is True


def test_unknown_top_level_key_is_rejected():
    errors = errors_for(valid_raw() | {"invariant": []})
    assert any("unknown top-level key 'invariant'" in e for e in errors)


@pytest.mark.parametrize("key", ["version", "environment", "flags", "invariants", "target"])
def test_missing_required_keys(key):
    raw = valid_raw()
    del raw[key]
    assert f"missing required key '{key}'" in errors_for(raw)


def test_unquoted_version_gets_a_hint():
    with pytest.raises(ConfigError, match="quote it"):
        parse_config(
            "version: 1.0\nenvironment: e\nflags: [a]\n"
            "invariants: [{name: x, expression: a}]\ntarget: {a: true}\n"
        )


def test_wrong_version():
    assert any("unsupported version" in e for e in errors_for(valid_raw() | {"version": "2.0"}))


def test_duplicate_yaml_keys_are_rejected():
    text = (
        "version: '1.0'\nenvironment: e\nflags: [a]\ninvariants: [{name: x, expression: a}]\n"
        "target: {a: true, a: false}\n"
    )
    with pytest.raises(ConfigError, match="duplicate key 'a'"):
        parse_config(text)


def test_unsafe_yaml_tags_are_rejected():
    with pytest.raises(ConfigError, match="invalid YAML"):
        parse_config("version: !!python/object/apply:os.system ['echo hi']\n")


@pytest.mark.parametrize("text", ["", "- a\n- b\n", "just a string", "a: [unclosed"])
def test_non_config_documents(text):
    with pytest.raises(ConfigError):
        parse_config(text)


def test_bad_flag_names_and_duplicates():
    assert any("reserved" in e for e in errors_for(valid_raw() | {"flags": ["a", "and"]}))
    assert any("duplicate flags" in e for e in errors_for(valid_raw() | {"flags": ["a", "a"]}))
    assert any("non-empty list" in e for e in errors_for(valid_raw() | {"flags": []}))


def test_invariant_errors_name_the_invariant_and_position():
    raw = valid_raw() | {"invariants": [{"name": "bad", "expression": "a and zzz"}]}
    (error,) = errors_for(raw)
    assert "invariants[0] (bad)" in error
    assert "unknown flag 'zzz'" in error
    assert "position 6" in error


def test_invariant_structure_errors():
    raw = valid_raw() | {
        "invariants": [
            {"name": "ok", "expression": "a"},
            {"name": "ok", "expression": "b"},
            {"name": "x", "expression": 5},
            {"name": "y", "expression": "a", "extra": 1},
            "a or b",
            {"name": "bad name", "expression": "a"},
        ]
    }
    joined = "\n".join(errors_for(raw))
    assert "duplicate invariant name" in joined
    assert "expression must be a string" in joined
    assert "unknown keys: extra" in joined
    assert "must be a mapping" in joined
    assert "name must match" in joined


def test_empty_invariants_rejected():
    assert any("non-empty list" in e for e in errors_for(valid_raw() | {"invariants": []}))


def test_target_must_be_complete_and_boolean():
    assert any("missing flags: b" in e for e in errors_for(valid_raw() | {"target": {"a": True}}))
    assert any(
        "unknown flags: z" in e
        for e in errors_for(valid_raw() | {"target": {"a": True, "b": True, "z": True}})
    )
    assert any(
        "true or false" in e for e in errors_for(valid_raw() | {"target": {"a": "yes", "b": 1}})
    )


@pytest.mark.parametrize(
    ("guard", "fragment"),
    [
        ({"flag": "nope", "when": "enabling", "check": "x"}, "unknown flag 'nope'"),
        ({"flag": "a", "when": "sometimes", "check": "x"}, "when must be one of"),
        ({"flag": "a", "when": "enabling", "check": "rm -rf /"}, "registered guard"),
        ({"flag": "a", "when": "enabling", "check": "x", "run": "y"}, "unknown keys: run"),
    ],
)
def test_guard_errors(guard, fragment):
    assert any(fragment in e for e in errors_for(valid_raw() | {"transition_guards": [guard]}))


def test_execution_errors():
    unknown = errors_for(valid_raw() | {"execution": {"dryrun": True}})
    assert any("unknown setting 'dryrun'" in e for e in unknown)
    not_bool = errors_for(valid_raw() | {"execution": {"dry_run": "no"}})
    assert any("must be true or false" in e for e in not_bool)


def test_all_problems_are_reported_together():
    raw = {
        "version": "9",
        "environment": "",
        "flags": ["a", "b"],
        "invariants": [{"name": "x", "expression": "a and ("}],
        "target": {"a": True},
    }
    errors = errors_for(raw)
    assert len(errors) >= 4


def test_load_config_missing_file(tmp_path):
    with pytest.raises(ConfigError, match="cannot read"):
        load_config(tmp_path / "nope.yaml")
