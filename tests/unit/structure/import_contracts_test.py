"""
Keeps .importlinter complete: every module directly under app/ and app/routers/ must be
named in a contract, so a new package cannot stay outside the import rules by omission.
The contracts themselves are checked by `lint-imports` (git hook and CI job import-contracts).
"""

import configparser
from pathlib import Path

import pytest

CONTRACTS_PATH = ".importlinter"

# Number of `ignore_imports` entries in .importlinter: the known violations still to be fixed.
# This number only goes down. Lower it in the same change that removes entries; never raise it.
KNOWN_VIOLATIONS = 19

# Modules allowed to import the HTTP layer; deliberately not constrained by a contract.
APP_FACTORY_MODULES = {"app.wdms_app", "app.lifespan", "app.middleware"}


def _children(package_dir: str, package: str) -> set[str]:
    children = set()
    for entry in Path(package_dir).iterdir():
        if entry.name.startswith("_"):
            continue
        if entry.suffix == ".py" or (entry / "__init__.py").exists():
            children.add(f"{package}.{entry.stem}")
    return children


@pytest.fixture(scope="module")
def contracts() -> configparser.ConfigParser:
    config = configparser.ConfigParser()
    assert config.read(CONTRACTS_PATH), f"{CONTRACTS_PATH} not found"
    return config


@pytest.fixture(scope="module")
def contract_modules(contracts) -> set[str]:
    config = contracts
    names = set()
    for section in config.sections():
        for key in ("modules", "source_modules", "forbidden_modules"):
            names.update(config.get(section, key, fallback="").split())
    return names


@pytest.mark.parametrize("package_dir, package", [("app", "app"), ("app/routers", "app.routers")])
def test_every_module_is_covered_by_a_contract(contract_modules, package_dir, package):
    uncovered = _children(package_dir, package) - contract_modules - APP_FACTORY_MODULES
    assert not uncovered, (
        f"{sorted(uncovered)} are not named in any contract in {CONTRACTS_PATH}. "
        "Add each to the contract that fits (feature router, shared router code, or a lower layer)."
    )


def test_contracts_name_only_existing_modules(contract_modules):
    missing = sorted(
        name for name in contract_modules
        if not (Path(name.replace(".", "/")).is_dir() or Path(name.replace(".", "/") + ".py").is_file())
    )
    assert not missing, f"{CONTRACTS_PATH} names modules that do not exist: {missing}"


def test_known_violations_only_shrink(contracts):
    ignored = sum(
        contracts.get(section, "ignore_imports", fallback="").count("->")
        for section in contracts.sections()
    )
    assert ignored <= KNOWN_VIOLATIONS, (
        f"{CONTRACTS_PATH} has {ignored} ignore_imports entries, more than the {KNOWN_VIOLATIONS} known violations. "
        "Fix the import instead of ignoring it."
    )
    assert ignored == KNOWN_VIOLATIONS, (
        f"{CONTRACTS_PATH} is down to {ignored} ignore_imports entries: "
        f"lower KNOWN_VIOLATIONS in this test from {KNOWN_VIOLATIONS} to {ignored}."
    )
