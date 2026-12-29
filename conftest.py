"""Shared test setup for the whole repository."""
import pytest


def pytest_configure(config):
    config.addinivalue_line(
        "markers", "real_access: run with the real role checks (tests about who may call a route)")


@pytest.fixture(autouse=True)
def _instructor_for_scenario_routes(request):
    """Scenario work routes are instructor only. Tests about what those routes DO call them as an
    instructor; tests about WHO may call them are marked ``real_access`` and get the real checks.

    Only the shared instructor dependency is replaced. No user or session is written anywhere.
    """
    if request.node.get_closest_marker("real_access"):
        yield
        return
    from app.testing import allow_instructor, restore_instructor

    allow_instructor()
    try:
        yield
    finally:
        restore_instructor()
