import os
import re
from dataclasses import replace
from hashlib import sha256

import httpx
import pytest

from mic2md import models
from mic2md.locks import file_lock


def test_default_models():
    en = models.get_spec("en")
    assert en.url.startswith("https://huggingface.co/ggerganov/whisper.cpp/resolve/")
    assert en.url.endswith("/ggml-large-v3-turbo-q5_0.bin")
    sv = models.get_spec("sv")
    assert "/KBLab/kb-whisper-large/resolve/" in sv.url
    assert sv.url.endswith("/ggml-model-q5_0.bin")
    assert sv.local_file == "ggml-kb-whisper-large-q5_0.bin"


def test_every_model_is_pinned():
    specs = [spec for sizes in models.REGISTRY.values() for spec in sizes.values()]
    assert all(re.fullmatch(r"[0-9a-f]{64}", spec.sha256) for spec in specs)
    assert all(re.fullmatch(r"[0-9a-f]{40}", spec.revision) for spec in specs)
    assert len({spec.sha256 for spec in specs}) == len(specs) == 7


def test_unknown_size_and_language():
    with pytest.raises(ValueError, match="Choose from"):
        models.get_spec("sv", "base.en")
    with pytest.raises(ValueError, match="Unsupported language"):
        models.get_spec("de")


def test_cached_model_is_not_downloaded(tmp_path, monkeypatch):
    monkeypatch.setenv("MIC2MD_CACHE_DIR", str(tmp_path))
    spec = replace(models.get_spec("en", "base.en"), sha256=sha256(b"x").hexdigest())
    file = tmp_path / spec.local_file
    file.write_bytes(b"x")
    monkeypatch.setattr(models, "download", lambda *a: pytest.fail("should not download"))
    assert not models.is_checked(spec)
    assert models.ensure_model(spec) == file
    assert models.is_checked(spec)
    monkeypatch.setattr(models, "_is_right", lambda *a: pytest.fail("reads it all again"))
    assert models.ensure_model(spec) == file


def test_a_wrong_model_is_never_used(tmp_path, monkeypatch):
    monkeypatch.setenv("MIC2MD_CACHE_DIR", str(tmp_path))
    spec = replace(models.get_spec("en", "base.en"), sha256=sha256(b"right").hexdigest())
    file, sent = tmp_path / spec.local_file, [b"wrong"]
    client = httpx.Client(
        transport=httpx.MockTransport(lambda _: httpx.Response(200, content=sent[0]))
    )
    monkeypatch.setattr(httpx, "stream", client.stream)
    with pytest.raises(models.ModelDamaged, match="checksum"):
        models.ensure_model(spec)
    assert not list(tmp_path.iterdir())
    file.write_bytes(b"old")  # one that was here before the checksums
    with pytest.raises(models.ModelDamaged):
        models.ensure_model(spec, on_progress=lambda *a: None)
    assert file.read_bytes() == b"old" and not models.is_checked(spec)
    sent[0] = b"right"
    models.ensure_model(spec)
    assert file.read_bytes() == b"right" and models.is_checked(spec)
    file.write_bytes(b"other")  # the mark is about another file
    assert not models.is_checked(spec)


def test_a_download_stops_at_once_and_leaves_nothing(tmp_path, monkeypatch):
    transport = httpx.MockTransport(lambda _: httpx.Response(200, content=iter([b"x"] * 1000)))
    client = httpx.Client(transport=transport)
    monkeypatch.setattr(httpx, "stream", client.stream)
    seen = []
    right = sha256(b"x" * 1000).hexdigest()
    with pytest.raises(models.DownloadCancelled):
        models.fetch(
            "http://x/", tmp_path / "m", right, lambda *p: seen.append(p), lambda: len(seen) > 3
        )
    assert len(seen) == 4 and not list(tmp_path.iterdir())
    models.fetch("http://x/", tmp_path / "m", right, lambda *p: None)
    assert (tmp_path / "m").stat().st_size == 1000


def test_what_a_killed_download_left_is_removed(monkeypatch):
    spec = models.get_spec("en")
    part = models._partial(models.local_path(spec))
    part.parent.mkdir(parents=True, exist_ok=True)
    part.write_bytes(b"x")
    models.remove_stale_parts()
    assert part.exists()  # written to just now
    os.utime(part, (1, 1))
    with file_lock(models.local_path(spec), "download"):
        models.remove_stale_parts()
        assert part.exists()  # someone is fetching it
    models.remove_stale_parts()
    assert not part.exists()


def test_a_wrong_model_offline_says_why(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("MIC2MD_CACHE_DIR", str(tmp_path))
    spec = replace(models.get_spec("en", "base.en"), sha256=sha256(b"right").hexdigest())
    file = tmp_path / spec.local_file
    file.write_bytes(b"old")

    def offline(*a, **k):
        raise httpx.ConnectError("no network")

    monkeypatch.setattr(httpx, "stream", offline)
    assert not models.is_wrong(spec)
    with pytest.raises(models.CachedModelWrong, match="checksum.*downloaded again.*--model-path"):
        models.ensure_model(spec)
    assert "Checking" in capsys.readouterr().err
    assert models.is_wrong(spec) and not models.is_checked(spec) and file.read_bytes() == b"old"
    # Known by now: not read again.
    monkeypatch.setattr(models, "_is_right", lambda *a: pytest.fail("reads it all again"))
    with pytest.raises(models.CachedModelWrong):
        models.ensure_model(spec, on_progress=lambda *a: None)
    assert not capsys.readouterr().err
    file.unlink()
    with pytest.raises(httpx.ConnectError):  # nothing here: only the network is to blame
        models.ensure_model(spec, on_progress=lambda *a: None)
    file.write_bytes(b"right")
    monkeypatch.undo()
    monkeypatch.setenv("MIC2MD_CACHE_DIR", str(tmp_path))
    assert not models.is_wrong(spec) and models.ensure_model(spec) == file


@pytest.mark.parametrize("here", [True, False])
def test_a_model_exchanged_during_the_check_is_checked_again(tmp_path, monkeypatch, here):
    monkeypatch.setenv("MIC2MD_CACHE_DIR", str(tmp_path))
    spec = replace(models.get_spec("en", "base.en"), sha256=sha256(b"right").hexdigest())
    file, other = tmp_path / spec.local_file, tmp_path / "other"
    client = httpx.Client(
        transport=httpx.MockTransport(lambda _: httpx.Response(200, content=b"right"))
    )
    monkeypatch.setattr(httpx, "stream", client.stream)
    if here:
        file.write_bytes(b"right")
    real = models._set_mark

    def exchanged(*args, **kwargs):
        other.write_bytes(b"other")
        other.replace(file)
        return real(*args, **kwargs)

    monkeypatch.setattr(models, "_set_mark", exchanged)
    models.ensure_model(spec, on_progress=lambda *a: None)
    assert not models.is_checked(spec)
    monkeypatch.setattr(models, "_set_mark", real)
    models.ensure_model(spec, on_progress=lambda *a: None)
    assert models.is_checked(spec) and file.read_bytes() == b"right"
