import pytest

from backend.core.constraints import PolicySet
from backend.core.state import FlagSpace

DB_FLAGS = ("read_old_db", "write_old_db", "read_new_db", "write_new_db")
DB_INVARIANTS = [
    ("read_availability", "read_old_db or read_new_db"),
    ("write_availability", "write_old_db or write_new_db"),
    ("new_database_dependency", "read_new_db implies write_new_db"),
    ("old_database_dependency", "read_old_db implies write_old_db"),
]
NO_DUAL_WRITES = ("no_dual_writes", "not (write_old_db and write_new_db)")


@pytest.fixture
def db_space() -> FlagSpace:
    return FlagSpace.of(DB_FLAGS)


@pytest.fixture
def db_policies(db_space) -> PolicySet:
    return PolicySet.from_expressions(db_space, DB_INVARIANTS)


@pytest.fixture
def no_dual_write_policies(db_space) -> PolicySet:
    return PolicySet.from_expressions(db_space, [*DB_INVARIANTS, NO_DUAL_WRITES])
