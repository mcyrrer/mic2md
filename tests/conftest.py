import pytest


@pytest.fixture(autouse=True)
def _own_config_dir(tmp_path_factory, monkeypatch):
    """Locks, keys and models go to a folder of their own, never to the real ones."""
    monkeypatch.setenv("MIC2MD_CONFIG_DIR", str(tmp_path_factory.mktemp("config")))
    monkeypatch.setenv("MIC2MD_CACHE_DIR", str(tmp_path_factory.mktemp("cache")))


def save_polished(writer, polished, model, ended, *, keep_original=True):
    """What the pipeline does with a finished recording, without a model."""
    from mic2md.writer import keep_raw, write_final

    writer.finalize(ended)
    if keep_original:
        keep_raw(writer.path, writer.raw_text)
    meta = {**writer.meta, "llm_model": model} if model else writer.meta
    write_final(writer.path, meta, writer.raw_text, polished, notes=writer.notes)
