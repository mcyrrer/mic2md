import pytest


@pytest.fixture(autouse=True)
def _own_config_dir(tmp_path_factory, monkeypatch):
    """Locks and keys go to a folder of their own, never to the real ~/.config/mic2md."""
    monkeypatch.setenv("MIC2MD_CONFIG_DIR", str(tmp_path_factory.mktemp("config")))
