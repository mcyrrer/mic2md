import os

import httpx
import pytest

from mic2md import models
from mic2md.locks import file_lock


def test_default_models():
    en = models.get_spec("en")
    assert en.url.endswith("ggerganov/whisper.cpp/resolve/main/ggml-large-v3-turbo-q5_0.bin")
    sv = models.get_spec("sv")
    assert (
        sv.url == "https://huggingface.co/KBLab/kb-whisper-large/resolve/main/ggml-model-q5_0.bin"
    )
    assert sv.local_file == "ggml-kb-whisper-large-q5_0.bin"


def test_unknown_size_and_language():
    with pytest.raises(ValueError, match="Choose from"):
        models.get_spec("sv", "base.en")
    with pytest.raises(ValueError, match="Unsupported language"):
        models.get_spec("de")


def test_cached_model_is_not_downloaded(tmp_path, monkeypatch):
    monkeypatch.setenv("MIC2MD_CACHE_DIR", str(tmp_path))
    spec = models.get_spec("en", "base.en")
    (tmp_path / spec.local_file).write_bytes(b"x")
    monkeypatch.setattr(models, "download", lambda *a: pytest.fail("should not download"))
    assert models.ensure_model(spec) == tmp_path / spec.local_file


def test_a_download_stops_at_once_and_leaves_nothing(tmp_path, monkeypatch):
    transport = httpx.MockTransport(lambda _: httpx.Response(200, content=iter([b"x"] * 1000)))
    client = httpx.Client(transport=transport)
    monkeypatch.setattr(httpx, "stream", client.stream)
    seen = []
    with pytest.raises(models.DownloadCancelled):
        models.fetch("http://x/", tmp_path / "m", lambda *p: seen.append(p), lambda: len(seen) > 3)
    assert len(seen) == 4 and not list(tmp_path.iterdir())
    models.fetch("http://x/", tmp_path / "m", lambda *p: None)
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
