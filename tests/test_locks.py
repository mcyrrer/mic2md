import subprocess
import sys
import threading

import pytest

from mic2md import locks, settings
from mic2md.locks import file_lock

HOLD = """
import sys
from pathlib import Path
from mic2md.locks import file_lock
with file_lock(Path(sys.argv[1])):
    print("locked", flush=True)
    sys.stdin.read()
"""


def _hold_in_another_process(path):
    proc = subprocess.Popen(
        [sys.executable, "-c", HOLD, str(path)], stdin=subprocess.PIPE, stdout=subprocess.PIPE
    )
    assert proc.stdout.readline() == b"locked\n"
    return proc


@pytest.mark.parametrize("release", ["leaves", "is killed"])
def test_file_lock_between_processes(tmp_path, release):
    other = _hold_in_another_process(tmp_path / "a.md")
    with pytest.raises(TimeoutError, match=r"a\.md"), file_lock(tmp_path / "a.md", timeout=0):
        pass
    with file_lock(tmp_path / "b.md", timeout=0), file_lock(tmp_path / "a.md", "run", timeout=0):
        pass  # another file, and the other kind
    if release == "leaves":
        other.stdin.close()
    else:
        other.kill()
    other.wait()
    with file_lock(tmp_path / "a.md", timeout=0):
        pass


def test_file_lock_lets_one_thread_in_at_a_time_and_leaves_nothing(tmp_path):
    inside, most = 0, 0
    guard = threading.Lock()

    def work():
        nonlocal inside, most
        for _ in range(10):
            with file_lock(tmp_path / "a.md"):
                with guard:
                    inside += 1
                    most = max(most, inside)
                with guard:
                    inside -= 1

    threads = [threading.Thread(target=work) for _ in range(5)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert most == 1
    assert list((settings.config_dir() / "locks").iterdir()) == []
    assert list(tmp_path.iterdir()) == []


def test_waiting_for_a_lock_can_be_stopped(tmp_path):
    stop = threading.Event()
    with file_lock(tmp_path / "a.md"):
        threading.Timer(0.05, stop.set).start()
        with pytest.raises(TimeoutError), file_lock(tmp_path / "a.md", stopped=stop.is_set):
            pass


@pytest.mark.parametrize("why", ["no fcntl", "config folder can't be written"])
def test_without_lock_files_threads_still_exclude_each_other(tmp_path, monkeypatch, why):
    if why == "no fcntl":
        monkeypatch.setattr(locks, "fcntl", None)
    else:
        (tmp_path / "file").write_text("")
        monkeypatch.setenv("MIC2MD_CONFIG_DIR", str(tmp_path / "file" / "config"))
    with (
        file_lock(tmp_path / "a.md"),
        pytest.raises(TimeoutError),
        file_lock(tmp_path / "a.md", timeout=0),
    ):
        pass


def test_lock_file_deleted_between_opening_and_locking_it(tmp_path, monkeypatch):
    """Then someone else can lock a new file with the same name, so ours is worth nothing."""
    path, real, taken = tmp_path / "x", locks.try_flock, []

    def deleted_first(p):
        fd = real(p)
        taken.append(fd)
        if len(taken) == 1:
            p.unlink()
        return fd

    monkeypatch.setattr(locks, "try_flock", deleted_first)
    fd = locks._try_lock_file(path)
    assert len(taken) == 2 and path.exists()
    with pytest.raises(BlockingIOError):
        real(path)
    locks.release_flock(fd)
