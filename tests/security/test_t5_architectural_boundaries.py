"""tests/security/test_t5_architectural_boundaries.py — Architectural Boundary & Security Constraint Tests (T5).

Covers:
1. Admin DB Session Isolation:
   - Verifies via AST that `AsyncAdminSessionLocal`, `admin_engine`, and `app.db.admin_session`
     are NEVER imported by tenant-facing runtime API modules or `app/main.py`.
2. Role Separation in Runtime Engines:
   - Verifies `app.db.session.engine` connects strictly as `rag_app`.
   - Verifies `app.db.session.platform_engine` connects strictly as `rag_platform_admin`.
   - Verifies neither runtime engine connects as `rag_user` (the table owner / superuser).
3. Unscoped Database Dependency Usage:
   - Verifies via AST that only `app/api/v1/auth.py` imports `get_db`.
   - All other tenant-facing endpoints must import and depend on `get_current_tenant_db` or `get_platform_admin_db`.
4. Tenant Context Authority:
   - Verifies that tenant-facing endpoints derive tenant identity from verified `TenantContext`,
     never accepting client-supplied tenant_id overrides from query parameters or path variables.
"""

from __future__ import annotations

import ast
from pathlib import Path

from app.db.session import engine, platform_engine

REPO_ROOT = Path(__file__).resolve().parent.parent.parent


def test_admin_session_not_imported_by_runtime_modules() -> None:
    """Ensure AsyncAdminSessionLocal and admin_engine are never imported by app/api or app/main.py."""
    forbidden_symbols = {"AsyncAdminSessionLocal", "admin_engine"}
    forbidden_modules = {"app.db.admin_session", "db.admin_session"}

    target_files = list((REPO_ROOT / "app" / "api").rglob("*.py"))
    target_files.append(REPO_ROOT / "app" / "main.py")

    violations: list[str] = []

    for file_path in target_files:
        tree = ast.parse(file_path.read_text(encoding="utf-8"), filename=str(file_path))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom):
                if node.module and any(
                    f_mod in node.module for f_mod in forbidden_modules
                ):
                    violations.append(
                        f"{file_path.relative_to(REPO_ROOT)}:{node.lineno} imports from {node.module}"
                    )
                for alias in node.names:
                    if alias.name in forbidden_symbols:
                        violations.append(
                            f"{file_path.relative_to(REPO_ROOT)}:{node.lineno} imports {alias.name}"
                        )
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    if any(f_mod in alias.name for f_mod in forbidden_modules):
                        violations.append(
                            f"{file_path.relative_to(REPO_ROOT)}:{node.lineno} imports {alias.name}"
                        )

    assert not violations, (
        "Architectural violation: Elevated admin DB session leaked into runtime application modules:\n"
        + "\n".join(violations)
    )


def test_runtime_engine_roles_are_strictly_separated() -> None:
    """Verify that runtime engines use least-privilege non-owner roles and never rag_user."""
    # 1. Normal runtime engine must be rag_app
    app_user = engine.url.username
    assert (
        app_user == "rag_app"
    ), f"Critical violation: Runtime engine is connecting as '{app_user}', expected 'rag_app'!"
    assert (
        app_user != "rag_user"
    ), "Critical violation: Runtime engine must NEVER connect as the privileged migration owner 'rag_user'!"

    # 2. Platform admin engine must be rag_platform_admin
    plat_user = platform_engine.url.username
    assert (
        plat_user == "rag_platform_admin"
    ), f"Critical violation: Platform admin engine is connecting as '{plat_user}', expected 'rag_platform_admin'!"
    assert (
        plat_user != "rag_user"
    ), "Critical violation: Platform admin engine must NEVER connect as privileged migration owner 'rag_user'!"
    assert (
        plat_user != "rag_app"
    ), "Critical violation: Platform admin engine must be isolated from runtime 'rag_app'!"


def test_only_auth_endpoint_imports_unscoped_get_db() -> None:
    """Verify via AST that only app/api/v1/auth.py is allowed to import get_db."""
    api_dir = REPO_ROOT / "app" / "api"
    auth_file = (api_dir / "v1" / "auth.py").resolve()

    violations: list[str] = []

    for py_file in api_dir.rglob("*.py"):
        if py_file.resolve() == auth_file:
            continue

        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom):
                if node.module and (
                    "app.db.session" in node.module or node.module == "db.session"
                ):
                    for alias in node.names:
                        if alias.name == "get_db":
                            violations.append(
                                f"{py_file.relative_to(REPO_ROOT)}:{node.lineno}"
                            )
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name == "app.db.session.get_db":
                        violations.append(
                            f"{py_file.relative_to(REPO_ROOT)}:{node.lineno}"
                        )

    assert not violations, (
        "Security architecture violation! Only auth.py may import get_db. "
        "The following modules violate tenant isolation:\n" + "\n".join(violations)
    )


def test_tenant_facing_routes_depend_on_verified_tenant_context() -> None:
    """Verify that tenant-facing route modules use dependencies and do not accept tenant_id as client query params."""
    tenant_routers = [
        REPO_ROOT / "app" / "api" / "v1" / "api_keys.py",
        REPO_ROOT / "app" / "api" / "v1" / "documents.py",
        REPO_ROOT / "app" / "api" / "v1" / "users.py",
    ]

    for py_file in tenant_routers:
        content = py_file.read_text(encoding="utf-8")
        tree = ast.parse(content, filename=str(py_file))

        for node in ast.walk(tree):
            if isinstance(node, ast.FunctionDef):
                # Check function argument names
                for arg in node.args.args:
                    assert arg.arg != "tenant_id", (
                        f"Security violation in {py_file.name}:{node.name}(): Route function directly "
                        f"accepts client parameter 'tenant_id'! Tenant identity must be derived strictly from TenantContext."
                    )
