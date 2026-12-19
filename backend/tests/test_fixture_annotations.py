"""Guard: test parameters that request a conftest fixture use its real type.

Over a hundred tests once declared ``async_client: object`` and then wrote
``client: AsyncClient = async_client  # type: ignore[assignment]`` with a
function-level ``from httpx import AsyncClient``, a workaround copied from
test to test. Annotating the parameter with the type the fixture yields lets
mypy check the test body without any ignore.
"""

import ast
from pathlib import Path

TESTS_DIR = Path(__file__).resolve().parent
_GENERATOR_WRAPPERS = {"AsyncGenerator", "AsyncIterator", "Generator", "Iterator"}


def _is_fixture(decorator: ast.expr) -> bool:
    target = decorator.func if isinstance(decorator, ast.Call) else decorator
    return isinstance(target, ast.Attribute) and target.attr == "fixture"


def _yielded_type(annotation: ast.expr) -> str:
    if (
        isinstance(annotation, ast.Subscript)
        and isinstance(annotation.value, ast.Name)
        and annotation.value.id in _GENERATOR_WRAPPERS
    ):
        inner = annotation.slice
        first = inner.elts[0] if isinstance(inner, ast.Tuple) else inner
        return ast.unparse(first)
    return ast.unparse(annotation)


def _conftest_fixture_types() -> dict[str, str]:
    tree = ast.parse((TESTS_DIR / "conftest.py").read_text(encoding="utf-8"))
    return {
        node.name: _yielded_type(node.returns)
        for node in tree.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        and node.returns is not None
        and any(_is_fixture(d) for d in node.decorator_list)
    }


def test_conftest_fixture_types_are_discovered() -> None:
    fixture_types = _conftest_fixture_types()
    assert fixture_types["async_client"] == "AsyncClient"
    assert fixture_types["db_session"] == "AsyncSession"


def test_fixture_parameters_use_the_fixture_type() -> None:
    fixture_types = _conftest_fixture_types()
    mismatches = []
    for path in sorted(TESTS_DIR.glob("test_*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            for arg in node.args.args + node.args.kwonlyargs:
                expected = fixture_types.get(arg.arg)
                if expected is None or arg.annotation is None:
                    continue
                actual = ast.unparse(arg.annotation)
                if actual != expected:
                    mismatches.append(
                        f"{path.name}:{arg.lineno} {node.name}({arg.arg}: {actual})"
                        f" -> annotate as {expected}"
                    )
    assert not mismatches, (
        "Annotate fixture parameters with the type conftest.py yields instead of "
        "`object` plus a `# type: ignore[assignment]` alias:\n" + "\n".join(mismatches)
    )
