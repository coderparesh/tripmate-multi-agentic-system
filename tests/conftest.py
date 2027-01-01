"""Keep the suite offline: a developer's .env must not enable LangSmith uploads."""

import os

# Set before backend.py calls load_dotenv(), which does not override existing values.
os.environ["LANGSMITH_TRACING"] = "false"
os.environ["LANGCHAIN_TRACING_V2"] = "false"

import pytest  # noqa: E402


@pytest.fixture(autouse=True)
def signed_in(request):
    """Tests of other features run as a signed-in user who owns every thread.

    ``tests/test_auth.py`` opts out with the ``real_auth`` marker.
    """
    if request.node.get_closest_marker("real_auth"):
        yield
        return
    import app
    from fake_store import OwnsEverything
    from services import auth

    user = auth.User(1, "tester@example.com", "test-csrf")
    app.app.dependency_overrides[auth.get_store] = OwnsEverything
    app.app.dependency_overrides[auth.require_user] = lambda: user
    yield
    app.app.dependency_overrides.clear()


def pytest_configure(config):
    config.addinivalue_line("markers", "real_auth: use the real sign-in checks")
