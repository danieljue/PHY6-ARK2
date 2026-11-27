"""Static resolution test for the strategy package.

Why this exists: the 2026-11-24 registry refactor split one module into eleven, and
five of them used ``_hits()`` without importing it. Every unit test passed -- the
contract tests assert *which* strategies exist, never that their bodies run -- and the
first live ``download_pending`` after deploy died with

    NameError: name '_hits' is not defined

inside ``run_queue``, i.e. downloads were completely broken while the suite was green.

This walks the bytecode of every function in the package and asserts that each name it
loads as a global actually resolves in that module's namespace. It is not a substitute
for behavioural tests: it catches one specific failure, the one that ships silently
because nothing calls the function under test.
"""

import builtins
import dis
import importlib
import inspect
import pkgutil

import download.src.strategies as strategies_package
import pytest


def _modules_in_package():
    """Every real module under download.src.strategies."""
    found = []
    for info in pkgutil.iter_modules(
        strategies_package.__path__, prefix="download.src.strategies."
    ):
        module = importlib.import_module(info.name)
        found.append(module)
    return found


def _undefined_globals(module):
    """Names loaded as globals that resolve neither in the module nor in builtins."""
    source = inspect.getsource(module)
    code = compile(source, module.__file__, "exec")
    missing = set()

    def walk(code_object):
        for instruction in dis.get_instructions(code_object):
            if instruction.opname not in {"LOAD_GLOBAL", "LOAD_NAME"}:
                continue
            name = instruction.argval
            if name in module.__dict__ or hasattr(builtins, name):
                continue
            missing.add((name, code_object.co_name))
        for constant in code_object.co_consts:
            if hasattr(constant, "co_code"):
                walk(constant)

    walk(code)
    return missing


@pytest.mark.parametrize(
    "module", _modules_in_package(), ids=lambda m: m.__name__.rsplit(".", 1)[-1]
)
def test_every_global_in_the_package_resolves(module):
    """A module that loads an undefined global raises NameError the first time it runs."""
    missing = _undefined_globals(module)
    assert not missing, f"{module.__name__} loads undefined globals: " + ", ".join(
        f"{name} (in {func})" for name, func in sorted(missing)
    )
