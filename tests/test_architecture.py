"""tests/test_architecture.py — architectural boundary and rule tests.

Enforces:
B11: Only app/api/v1/auth.py may import get_db from app.db.session.
All other API route modules under app/api/ MUST import and depend on get_tenant_db
(the RLS-enforced database session dependency).
"""

import ast
from pathlib import Path


def test_only_auth_endpoint_imports_unscoped_get_db() -> None:
    """Verify via AST that only app/api/v1/auth.py imports get_db."""
    repo_root = Path(__file__).resolve().parent.parent
    api_dir = repo_root / "app" / "api"
    auth_file = (api_dir / "v1" / "auth.py").resolve()

    offending_files: list[str] = []

    for py_file in api_dir.rglob("*.py"):
        resolved_file = py_file.resolve()
        content = py_file.read_text(encoding="utf-8")
        tree = ast.parse(content, filename=str(py_file))

        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom):
                # Check for: from app.db.session import ... get_db ...
                if node.module and (
                    "app.db.session" in node.module or node.module == "db.session"
                ):
                    for alias in node.names:
                        if alias.name == "get_db":
                            if resolved_file != auth_file:
                                offending_files.append(
                                    f"{py_file.relative_to(repo_root)} (line {node.lineno})"
                                )
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name == "app.db.session.get_db":
                        if resolved_file != auth_file:
                            offending_files.append(
                                f"{py_file.relative_to(repo_root)} (line {node.lineno})"
                            )

    assert not offending_files, (
        "Security architecture violation! Only app/api/v1/auth.py is permitted "
        "to import get_db. The following unauthorized routes import get_db:\n"
        + "\n".join(offending_files)
    )
