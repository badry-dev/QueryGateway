"""Guard: test parameters that request a conftest fixture use its real type.

Over a hundred tests once declared ``async_client: object`` and then wrote
``client: AsyncClient = async_client  # type: ignore[assignment]`` with a
function-level ``from httpx import AsyncClient``, a workaround copied from
test to test. Annotating the parameter with the type the fixture yields lets
mypy check the test body without any ignore.
"""

import ast
from collections.abc import Iterator
from pathlib import Path

TESTS_DIR = Path(__file__).resolve().parent
_GENERATOR_WRAPPERS = {"AsyncGenerator", "AsyncIterator", "Generator", "Iterator"}

_FunctionNode = ast.FunctionDef | ast.AsyncFunctionDef


def _is_fixture(decorator: ast.expr) -> bool:
    target = decorator.func if isinstance(decorator, ast.Call) else decorator
    return (isinstance(target, ast.Attribute) and target.attr == "fixture") or (
        isinstance(target, ast.Name) and target.id == "fixture"
    )


def _import_aliases(tree: ast.Module) -> dict[str, str]:
    """Map each module-level imported name to the dotted path it refers to."""
    aliases: dict[str, str] = {}
    for node in tree.body:
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.asname is not None:
                    aliases[alias.asname] = alias.name
                else:
                    root = alias.name.partition(".")[0]
                    aliases[root] = root
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            for alias in node.names:
                aliases[alias.asname or alias.name] = f"{node.module}.{alias.name}"
    return aliases


class _AliasResolver(ast.NodeTransformer):
    def __init__(self, aliases: dict[str, str]) -> None:
        self.aliases = aliases

    def visit_Name(self, node: ast.Name) -> ast.expr:
        return ast.parse(self.aliases.get(node.id, node.id), mode="eval").body


def _qualified_name(annotation: ast.expr, aliases: dict[str, str]) -> str:
    """Spell an annotation with import aliases resolved to dotted paths.

    ``AsyncClient`` after ``from httpx import AsyncClient`` and
    ``httpx.AsyncClient`` after ``import httpx`` both become
    ``httpx.AsyncClient``.
    """
    if isinstance(annotation, ast.Constant) and isinstance(annotation.value, str):
        return _qualified_name(ast.parse(annotation.value, mode="eval").body, aliases)
    copy = ast.parse(ast.unparse(annotation), mode="eval").body
    return ast.unparse(_AliasResolver(aliases).visit(copy))


def _yielded_type(annotation: ast.expr) -> ast.expr:
    if (
        isinstance(annotation, ast.Subscript)
        and isinstance(annotation.value, ast.Name)
        and annotation.value.id in _GENERATOR_WRAPPERS
    ):
        inner = annotation.slice
        return inner.elts[0] if isinstance(inner, ast.Tuple) else inner
    return annotation


def _conftest_fixture_types() -> dict[str, str]:
    tree = ast.parse((TESTS_DIR / "conftest.py").read_text(encoding="utf-8"))
    aliases = _import_aliases(tree)
    return {
        node.name: _qualified_name(_yielded_type(node.returns), aliases)
        for node in tree.body
        if isinstance(node, _FunctionNode)
        and node.returns is not None
        and any(_is_fixture(d) for d in node.decorator_list)
    }


def _fixture_requesters(tree: ast.Module) -> Iterator[_FunctionNode]:
    """Yield the functions pytest resolves fixtures for: tests and fixtures.

    Only module-level functions and methods of ``Test*`` classes are
    collected, so helpers (and functions nested inside tests) whose
    parameters merely share a fixture's name are not fixture requests.
    """
    candidates: list[ast.stmt] = list(tree.body)
    for node in tree.body:
        if isinstance(node, ast.ClassDef) and node.name.startswith("Test"):
            candidates.extend(node.body)
    for node in candidates:
        if isinstance(node, _FunctionNode) and (
            node.name.startswith("test") or any(_is_fixture(d) for d in node.decorator_list)
        ):
            yield node


def _requested_fixture_args(node: _FunctionNode) -> list[ast.arg]:
    """Parameters pytest fills from fixtures; those with defaults are not."""
    positional = node.args.posonlyargs + node.args.args
    without_default = positional[: len(positional) - len(node.args.defaults)]
    keyword_only = [
        arg
        for arg, default in zip(node.args.kwonlyargs, node.args.kw_defaults, strict=True)
        if default is None
    ]
    return without_default + keyword_only


def _annotation_mismatches(source: str, filename: str, fixture_types: dict[str, str]) -> list[str]:
    tree = ast.parse(source)
    aliases = _import_aliases(tree)
    mismatches = []
    for node in _fixture_requesters(tree):
        for arg in _requested_fixture_args(node):
            expected = fixture_types.get(arg.arg)
            if expected is None:
                continue
            if arg.annotation is None:
                mismatches.append(
                    f"{filename}:{arg.lineno} {node.name}({arg.arg}) is missing an annotation"
                    f" -> annotate as {expected}"
                )
                continue
            actual = _qualified_name(arg.annotation, aliases)
            if actual != expected:
                mismatches.append(
                    f"{filename}:{arg.lineno} {node.name}({arg.arg}: {actual})"
                    f" -> annotate as {expected}"
                )
    return mismatches


def test_conftest_fixture_types_are_discovered() -> None:
    fixture_types = _conftest_fixture_types()
    assert fixture_types["async_client"] == "httpx.AsyncClient"
    assert fixture_types["db_session"] == "sqlalchemy.ext.asyncio.AsyncSession"


def test_guard_flags_unannotated_fixture_parameters() -> None:
    source = "async def test_x(async_client) -> None: ...\n"
    fixture_types = {"async_client": "httpx.AsyncClient"}
    [mismatch] = _annotation_mismatches(source, "t.py", fixture_types)
    assert "missing an annotation" in mismatch


def test_guard_ignores_helpers_that_reuse_fixture_names() -> None:
    source = (
        "def _build_payload(engine: str) -> None: ...\n"
        "async def test_x() -> None:\n"
        "    def inner(engine: str) -> None: ...\n"
        "class Helper:\n"
        "    def test_like(self, engine: str) -> None: ...\n"
        "def test_default(engine: str = 'x') -> None: ...\n"
    )
    fixture_types = {"engine": "sqlalchemy.ext.asyncio.AsyncEngine"}
    assert _annotation_mismatches(source, "t.py", fixture_types) == []


def test_guard_accepts_equivalent_import_spellings() -> None:
    fixture_types = {"async_client": "httpx.AsyncClient"}
    sources = [
        "from httpx import AsyncClient\nasync def test_x(async_client: AsyncClient) -> None: ...\n",
        "import httpx\nasync def test_x(async_client: httpx.AsyncClient) -> None: ...\n",
        "import httpx as hx\nasync def test_x(async_client: hx.AsyncClient) -> None: ...\n",
        "from httpx import AsyncClient as C\nasync def test_x(async_client: C) -> None: ...\n",
        "from httpx import AsyncClient\n"
        "class TestX:\n"
        "    async def test_x(self, async_client: 'AsyncClient') -> None: ...\n",
    ]
    for source in sources:
        assert _annotation_mismatches(source, "t.py", fixture_types) == [], source


def test_guard_rejects_wrong_fixture_types() -> None:
    fixture_types = {"async_client": "httpx.AsyncClient"}
    sources = [
        "async def test_x(async_client: object) -> None: ...\n",
        "from starlette.testclient import TestClient as AsyncClient\n"
        "async def test_x(async_client: AsyncClient) -> None: ...\n",
        "class TestX:\n    async def test_x(self, async_client: object) -> None: ...\n",
    ]
    for source in sources:
        assert len(_annotation_mismatches(source, "t.py", fixture_types)) == 1, source


def test_fixture_parameters_use_the_fixture_type() -> None:
    fixture_types = _conftest_fixture_types()
    mismatches = []
    for path in sorted(TESTS_DIR.glob("test_*.py")):
        source = path.read_text(encoding="utf-8")
        mismatches.extend(_annotation_mismatches(source, path.name, fixture_types))
    assert not mismatches, (
        "Annotate fixture parameters with the type conftest.py yields instead of "
        "`object` plus a `# type: ignore[assignment]` alias:\n" + "\n".join(mismatches)
    )
