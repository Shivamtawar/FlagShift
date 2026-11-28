"""Loading and validation of ``flagshift.yaml``.

The loader is strict because a safety tool should fail loudly on a typo: unknown keys, duplicate
keys, non-boolean flag values and unknown flags in expressions are all errors, and every problem
found is reported together. YAML is read with a safe loader, and policy expressions are parsed by
the restricted parser, never executed.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from backend.core.constraints import Invariant, PolicySet
from backend.core.policy_parser import PolicyParseError
from backend.core.state import IDENTIFIER, FlagSpace, State, StateError, flag_name_problem

SUPPORTED_VERSION = "1.0"
GUARD_WHEN = ("enabling", "disabling")
TOP_LEVEL_REQUIRED = ("version", "environment", "flags", "invariants", "target")
TOP_LEVEL_OPTIONAL = ("transition_guards", "execution")
EXECUTION_DEFAULTS = {
    "dry_run": True,
    "verify_after_each_step": True,
    "stop_on_drift": True,
    "approval_required": True,
}


class ConfigError(ValueError):
    """The config is invalid. ``errors`` lists every problem found."""

    def __init__(self, errors: list[str]) -> None:
        super().__init__("\n".join(errors))
        self.errors = errors


@dataclass(frozen=True)
class GuardSpec:
    """A readiness check required before a flag change. ``check`` names a registered guard."""

    flag: str
    when: str
    check: str


@dataclass(frozen=True)
class ExecutionSettings:
    dry_run: bool = True
    verify_after_each_step: bool = True
    stop_on_drift: bool = True
    approval_required: bool = True


@dataclass(frozen=True)
class FlagShiftConfig:
    version: str
    environment: str
    space: FlagSpace
    policies: PolicySet
    target: State
    guards: tuple[GuardSpec, ...] = field(default_factory=tuple)
    execution: ExecutionSettings = field(default_factory=ExecutionSettings)


class _UniqueKeyLoader(yaml.SafeLoader):
    """SafeLoader that rejects duplicate mapping keys instead of silently keeping the last."""

    def construct_mapping(self, node: yaml.MappingNode, deep: bool = False) -> dict[Any, Any]:
        seen: set[Any] = set()
        for key_node, _ in node.value:
            key = self.construct_object(key_node, deep=deep)
            try:
                if key in seen:
                    raise yaml.constructor.ConstructorError(
                        None, None, f"duplicate key {key!r}", key_node.start_mark
                    )
                seen.add(key)
            except TypeError:
                break  # unhashable key; the base class reports it
        return super().construct_mapping(node, deep)


def load_config(path: str | Path) -> FlagShiftConfig:
    path = Path(path)
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ConfigError([f"cannot read {path}: {exc.strerror or exc}"]) from exc
    return parse_config(text, source=str(path))


def parse_config(text: str, source: str = "<string>") -> FlagShiftConfig:
    try:
        raw = yaml.load(text, Loader=_UniqueKeyLoader)  # noqa: S506 - safe subclass
    except yaml.YAMLError as exc:
        raise ConfigError([f"{source}: invalid YAML: {exc}"]) from exc
    return _build(raw)


def _build(raw: object) -> FlagShiftConfig:
    errors: list[str] = []
    if not isinstance(raw, Mapping):
        raise ConfigError(["config must be a YAML mapping at the top level"])

    for key in raw:
        if key not in TOP_LEVEL_REQUIRED + TOP_LEVEL_OPTIONAL:
            errors.append(f"unknown top-level key {key!r}")
    for key in TOP_LEVEL_REQUIRED:
        if key not in raw:
            errors.append(f"missing required key {key!r}")

    version = _check_version(raw.get("version"), errors) if "version" in raw else None
    environment = None
    if "environment" in raw:
        environment = _check_environment(raw["environment"], errors)
    space = _check_flags(raw.get("flags"), errors) if "flags" in raw else None

    policies = target = None
    guards: tuple[GuardSpec, ...] = ()
    if space is not None:
        if "invariants" in raw:
            policies = _check_invariants(raw["invariants"], space, errors)
        if "target" in raw:
            target = _check_target(raw["target"], space, errors)
        guards = _check_guards(raw.get("transition_guards", []), space, errors)
    execution = _check_execution(raw.get("execution", {}), errors)

    if errors:
        raise ConfigError(errors)
    assert version and environment and space and policies and target is not None
    return FlagShiftConfig(version, environment, space, policies, target, guards, execution)


def _check_version(value: object, errors: list[str]) -> str | None:
    if not isinstance(value, str):
        errors.append(f"version must be the string '{SUPPORTED_VERSION}' (quote it in YAML)")
        return None
    if value != SUPPORTED_VERSION:
        errors.append(f"unsupported version {value!r}, expected '{SUPPORTED_VERSION}'")
        return None
    return value


def _check_environment(value: object, errors: list[str]) -> str | None:
    if not isinstance(value, str) or not value.strip():
        errors.append("environment must be a non-empty string")
        return None
    return value


def _check_flags(value: object, errors: list[str]) -> FlagSpace | None:
    if not isinstance(value, list) or not value:
        errors.append("flags must be a non-empty list of flag names")
        return None
    problems = [p for name in value if (p := flag_name_problem(name))]
    errors.extend(f"flags: {p}" for p in problems)
    if problems:
        return None
    try:
        return FlagSpace(tuple(value))
    except StateError as exc:
        errors.append(f"flags: {exc}")
        return None


def _check_invariants(value: object, space: FlagSpace, errors: list[str]) -> PolicySet | None:
    if not isinstance(value, list) or not value:
        errors.append("invariants must be a non-empty list")
        return None
    parsed: list[Invariant] = []
    seen: set[str] = set()
    ok = True
    for i, item in enumerate(value):
        where = f"invariants[{i}]"
        if not isinstance(item, Mapping):
            errors.append(f"{where} must be a mapping with 'name' and 'expression'")
            ok = False
            continue
        unknown = sorted(str(k) for k in item if k not in ("name", "expression"))
        if unknown:
            errors.append(f"{where} has unknown keys: {', '.join(unknown)}")
            ok = False
        name, expression = item.get("name"), item.get("expression")
        if not isinstance(name, str) or not IDENTIFIER.fullmatch(name):
            errors.append(f"{where}: name must match [A-Za-z_][A-Za-z0-9_]*, got {name!r}")
            ok = False
            continue
        where = f"invariants[{i}] ({name})"
        if name in seen:
            errors.append(f"{where}: duplicate invariant name")
            ok = False
            continue
        seen.add(name)
        if not isinstance(expression, str):
            errors.append(f"{where}: expression must be a string")
            ok = False
            continue
        try:
            parsed.append(Invariant.from_expression(name, expression, space.flags))
        except PolicyParseError as exc:
            errors.append(f"{where}: {exc}")
            ok = False
    return PolicySet(space, parsed) if ok else None


def _check_target(value: object, space: FlagSpace, errors: list[str]) -> State | None:
    if not isinstance(value, Mapping):
        errors.append("target must be a mapping of flag name to true/false")
        return None
    bad = [k for k, v in value.items() if not isinstance(v, bool)]
    if bad:
        errors.append(f"target: values must be true or false, not for: {', '.join(map(str, bad))}")
        return None
    try:
        return space.from_mapping(value)
    except StateError as exc:
        errors.append(f"target: {exc}")
        return None


def _check_guards(value: object, space: FlagSpace, errors: list[str]) -> tuple[GuardSpec, ...]:
    if not isinstance(value, list):
        errors.append("transition_guards must be a list")
        return ()
    guards: list[GuardSpec] = []
    for i, item in enumerate(value):
        where = f"transition_guards[{i}]"
        if not isinstance(item, Mapping):
            errors.append(f"{where} must be a mapping with 'flag', 'when' and 'check'")
            continue
        problems = len(errors)
        unknown = sorted(str(k) for k in item if k not in ("flag", "when", "check"))
        if unknown:
            errors.append(f"{where} has unknown keys: {', '.join(unknown)}")
        flag, when, check = item.get("flag"), item.get("when"), item.get("check")
        if flag not in space.flags:
            errors.append(f"{where}: unknown flag {flag!r}")
        if when not in GUARD_WHEN:
            errors.append(f"{where}: when must be one of {', '.join(GUARD_WHEN)}, got {when!r}")
        if not isinstance(check, str) or not IDENTIFIER.fullmatch(check):
            errors.append(f"{where}: check must name a registered guard, got {check!r}")
        if len(errors) == problems:
            guards.append(GuardSpec(flag, when, check))
    return tuple(guards)


def _check_execution(value: object, errors: list[str]) -> ExecutionSettings:
    if value is None:
        value = {}
    if not isinstance(value, Mapping):
        errors.append("execution must be a mapping")
        return ExecutionSettings()
    settings = dict(EXECUTION_DEFAULTS)
    for key, setting in value.items():
        if key not in EXECUTION_DEFAULTS:
            errors.append(f"execution: unknown setting {key!r}")
        elif not isinstance(setting, bool):
            errors.append(f"execution.{key} must be true or false, got {setting!r}")
        else:
            settings[key] = setting
    return ExecutionSettings(**settings)
