"""Test support only. The application never imports this module."""
from __future__ import annotations


def allow_instructor() -> None:
    """Let a test drive the instructor-only scenario routes over HTTP.

    It replaces the shared instructor check with a fixed instructor. No user or session is
    written to any auth store. The repository's conftest.py applies it to every test that is
    not marked ``real_access``, and pairs it with ``restore_instructor``.
    """
    from app.auth import require_instructor, require_instructor_socket, require_signed_in
    from app.main import app

    staff = {"id": 0, "username": "test", "role": "instructor"}
    for dependency in (require_instructor, require_signed_in, require_instructor_socket):
        app.dependency_overrides[dependency] = lambda: staff


def restore_instructor() -> None:
    from app.auth import require_instructor, require_instructor_socket, require_signed_in
    from app.main import app

    for dependency in (require_instructor, require_signed_in, require_instructor_socket):
        app.dependency_overrides.pop(dependency, None)
