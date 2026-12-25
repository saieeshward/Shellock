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


@pytest.fixture(autouse=True)
def _search_upwards_ends_at_tmp_path(monkeypatch, tmp_path):
    """npm's search upwards stops at tmp_path: what is above is the test machine's."""
    monkeypatch.setattr("shellock_core.core.programs.TOP", str(tmp_path))
