import os
import stat
import threading

import pytest

from mic2md import settings


@pytest.fixture(autouse=True)
def config(tmp_path, monkeypatch):
    monkeypatch.setenv("MIC2MD_CONFIG_DIR", str(tmp_path / "config"))
    return tmp_path / "config"


def _mode(path):
    return stat.S_IMODE(path.stat().st_mode)


def test_config_dir_order(tmp_path, monkeypatch):
    assert settings.config_dir() == tmp_path / "config"
    monkeypatch.delenv("MIC2MD_CONFIG_DIR")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    assert settings.config_dir() == tmp_path / "xdg" / "mic2md"
    monkeypatch.delenv("XDG_CONFIG_HOME")
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    assert settings.config_dir() == tmp_path / "home" / ".config" / "mic2md"
    assert _mode(settings.config_dir()) == 0o700


def test_key_is_private_and_stays_the_same(config):
    old = os.umask(0)
    try:
        key = settings.api_key()
    finally:
        os.umask(old)
    assert len(bytes.fromhex(key)) == 32
    assert _mode(config) == 0o700 and _mode(config / "api-key") == 0o600
    assert settings.api_key() == key
    assert [p.name for p in config.iterdir()] == ["api-key"]  # no temp file left


def test_key_name_never_exists_before_it_is_complete_and_private(config, monkeypatch):
    link, seen = os.link, []

    def spy(src, dst):
        assert not os.path.lexists(dst)
        seen.append((stat.S_IMODE(os.stat(src).st_mode), os.stat(src).st_size))
        link(src, dst)

    monkeypatch.setattr(settings.os, "link", spy)
    settings.api_key()
    assert seen == [(0o600, 65)]


def test_two_processes_starting_at_once_get_the_same_key():
    keys, start = [], threading.Barrier(8)

    def run():
        start.wait()
        keys.append(settings.api_key())

    threads = [threading.Thread(target=run) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(keys) == 8 and len(set(keys)) == 1


def test_wide_permissions_are_fixed_with_a_warning(config):
    key = settings.api_key()
    (config / "api-key").chmod(0o644)
    warnings = []
    assert settings.api_key(warnings.append) == key
    assert _mode(config / "api-key") == 0o600
    assert len(warnings) == 1 and key not in warnings[0]


@pytest.mark.parametrize("content", ["", "\n", "short", "x" * 64, "a" * 63, "å" * 32])
def test_unusable_key_is_refused(config, content):
    settings.config_dir()
    (config / "api-key").write_text(content)
    (config / "api-key").chmod(0o600)
    with pytest.raises(settings.KeyFileError, match="Delete it"):
        settings.api_key()


def test_key_that_is_not_a_plain_file_is_refused(config, tmp_path):
    settings.config_dir()
    (tmp_path / "other").write_text("a" * 64)
    (config / "api-key").symlink_to(tmp_path / "other")
    with pytest.raises(settings.KeyFileError):
        settings.api_key()
    (config / "api-key").unlink()
    os.mkfifo(config / "api-key", 0o600)
    with pytest.raises(settings.KeyFileError):
        settings.api_key()


def test_key_of_another_user_is_refused(monkeypatch):
    settings.api_key()
    monkeypatch.setattr(settings.os, "geteuid", lambda: os.getuid() + 1)
    with pytest.raises(settings.KeyFileError, match="that you own"):
        settings.api_key()


def test_folder_as_key_gives_the_helpful_message(config):
    (settings.config_dir() / "api-key").mkdir()
    with pytest.raises(settings.KeyFileError, match="Delete it"):
        settings.api_key()
