"""Guard: every documented ADMIN_PASSWORD_HASH recipe prompts with getpass.

Commit bd82325 moved the env templates and docs to a getpass prompt, but
.env.production.example and the Settings startup error kept telling operators
to type the plaintext into ``hash_password('your-password')``, which leaks it
into shell history. These checks keep every copy on the canonical command.
"""

import re
from pathlib import Path

import pytest
from app.auth.hashing import ADMIN_PASSWORD_HASH_COMMAND
from app.config import Settings
from pydantic import ValidationError

REPO_ROOT = Path(__file__).resolve().parents[2]
RECIPE_MARKER = "from app.auth.hashing import hash_password"
LITERAL_PASSWORD_CALL = re.compile(r"""hash_password\(\s*['"]""")


def _documented_sources() -> list[Path]:
    patterns = (".env*.example", "backend/.env*.example", "*.md", "docs/**/*.md", ".github/**/*.md")
    paths = {p for pattern in patterns for p in REPO_ROOT.glob(pattern)}
    paths |= set((REPO_ROOT / "backend" / "app").rglob("*.py"))
    return sorted(paths)


def test_no_documented_recipe_passes_a_plaintext_literal() -> None:
    offenders = [
        f"{path.relative_to(REPO_ROOT)}:{lineno}"
        for path in _documented_sources()
        for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1)
        if LITERAL_PASSWORD_CALL.search(line)
    ]
    assert not offenders, (
        "Admin hash recipes must not take the password as a literal argument "
        f"(it lands in shell history). Use ADMIN_PASSWORD_HASH_COMMAND instead: {offenders}"
    )


def test_every_documented_recipe_is_the_canonical_command() -> None:
    drifted = [
        f"{path.relative_to(REPO_ROOT)}:{lineno}"
        for path in _documented_sources()
        if path.suffix != ".py"
        for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1)
        if RECIPE_MARKER in line and ADMIN_PASSWORD_HASH_COMMAND not in line
    ]
    assert not drifted, (
        "Admin hash recipes drifted from app.auth.hashing.ADMIN_PASSWORD_HASH_COMMAND; "
        f"copy that exact command: {drifted}"
    )


def test_startup_error_quotes_the_canonical_command(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ADMIN_PASSWORD_HASH", "not-a-bcrypt-hash")

    with pytest.raises(ValidationError) as exc_info:
        Settings(_env_file=None)

    assert ADMIN_PASSWORD_HASH_COMMAND in str(exc_info.value)
