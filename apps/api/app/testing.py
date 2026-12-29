"""Test support only. The application never imports this module."""
from __future__ import annotations


def allow_instructor() -> None:
    """Let a test module drive the instructor-only scenario routes over HTTP.

    It replaces the role check with a fixed instructor for the module's tests. No user or
    session is written to any auth store. Pair it with ``restore_instructor`` in teardown.
    """
    from app.auth import require_instructor
    from app.main import app

    app.dependency_overrides[require_instructor] = lambda: {"id": 0, "username": "test", "role": "instructor"}


def restore_instructor() -> None:
    from app.auth import require_instructor
    from app.main import app

    app.dependency_overrides.pop(require_instructor, None)
