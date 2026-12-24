import urllib.error

import pytest


@pytest.fixture(autouse=True)
def _no_pypi(monkeypatch):
    """Tests never touch the network: PyPI is unreachable unless a test says otherwise."""
    def offline(name):
        raise urllib.error.URLError("offline in tests")

    monkeypatch.setattr(
        "shellock_core.modules.python.packages.fetch_pypi", offline, raising=False
    )
