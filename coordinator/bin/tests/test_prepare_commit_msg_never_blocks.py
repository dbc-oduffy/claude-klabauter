"""The prepare-commit-msg hook is advisory: a trailer computation that outlives
its budget, or a dispatch the warm engine already gave up on, leaves the
message file untouched and exits 0; the index git names reaches the staged-set
read as an argument; the mirrored tier 0 opens only the head of Markdown."""

from __future__ import annotations

import importlib.util
import threading
from pathlib import Path

import pytest

from coordinator_core import dispatch_abandon

_HOOK = Path(__file__).resolve().parents[1] / "coordinator-prepare-commit-msg.py"
SID = "12121212-1212-4121-8121-121212121212"


@pytest.fixture
def hook(monkeypatch: pytest.MonkeyPatch):
    spec = importlib.util.spec_from_file_location("prepare_commit_msg_hook_never_blocks", _HOOK)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.spawned = []
    monkeypatch.setattr(
        module.subprocess, "run", lambda argv, **_kw: module.spawned.append(list(argv))
    )
    monkeypatch.setattr(module, "_warn_hyphen_range_subject", lambda _path: None)
    return module


@pytest.fixture
def message(tmp_path: Path) -> Path:
    path = tmp_path / "COMMIT_EDITMSG"
    path.write_text("subject\n", encoding="utf-8")
    return path


def test_an_overrunning_computation_leaves_the_message_alone(
    hook, message: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    release = threading.Event()
    monkeypatch.setattr(
        hook,
        "_compute_trailer_args",
        lambda _msg: release.wait(30) and ["--trailer", f"Session-Id: {SID}"],
    )
    monkeypatch.setattr(hook, "_TRAILER_BUDGET_SECS", 0.05)
    try:
        assert hook.main([str(message)]) == 0
    finally:
        release.set()

    assert hook.spawned == []
    assert message.read_text(encoding="utf-8") == "subject\n"
    assert "proceeds without" in capsys.readouterr().err


def test_a_computation_in_budget_writes_its_trailers(hook, message: Path, monkeypatch) -> None:
    monkeypatch.setattr(
        hook, "_compute_trailer_args", lambda _msg: ["--trailer", f"Session-Id: {SID}"]
    )

    assert hook.main([str(message)]) == 0
    assert [argv[1] for argv in hook.spawned] == ["interpret-trailers"]


def test_a_failing_computation_exits_zero(hook, message: Path, monkeypatch) -> None:
    def _boom(_msg):
        raise RuntimeError("engine fell over")

    monkeypatch.setattr(hook, "_compute_trailer_args", _boom)

    assert hook.main([str(message)]) == 0
    assert hook.spawned == []


def test_an_abandoned_dispatch_never_writes_the_message(hook, message: Path, monkeypatch) -> None:
    monkeypatch.setattr(
        hook, "_compute_trailer_args", lambda _msg: ["--trailer", f"Session-Id: {SID}"]
    )
    abandoned = threading.Event()
    abandoned.set()
    token = dispatch_abandon.ACTIVE.set(abandoned)
    try:
        assert hook.main([str(message)]) == 0
    finally:
        dispatch_abandon.ACTIVE.reset(token)

    assert hook.spawned == []


def test_no_dispatch_budget_left_skips_the_computation(hook, message: Path, monkeypatch, capsys) -> None:
    import time

    calls = []
    monkeypatch.setattr(hook, "_compute_trailer_args", lambda _msg: calls.append(1) or [])
    token = dispatch_abandon.DEADLINE.set(time.monotonic() + dispatch_abandon.REPLY_MARGIN_SECS / 2)
    try:
        assert hook.main([str(message)]) == 0
    finally:
        dispatch_abandon.DEADLINE.reset(token)

    assert calls == []
    assert "proceeds without" in capsys.readouterr().err


def test_the_index_argument_reaches_the_staged_set_read(
    hook, message: Path, tmp_path: Path, monkeypatch
) -> None:
    from coordinator_core.hooks import commit_resolution

    seen = []

    def _names(git_dir, timeout=None, index_file=None):
        seen.append(index_file)
        return ["plan.md"]

    monkeypatch.delenv("GIT_INDEX_FILE", raising=False)
    monkeypatch.setattr(commit_resolution, "names", _names)
    monkeypatch.setattr(hook, "_resolve_git_dir", lambda: str(tmp_path / ".git"))
    monkeypatch.setattr(hook, "_compute_trailer_args", lambda _msg: hook._resolve_staged_paths() and [])
    index = str(tmp_path / ".git" / "next-index-1.lock")

    assert hook.main([str(message), "message", f"--git-index-file={index}"]) == 0
    assert seen == [index]


def test_the_index_argument_is_not_a_positional(hook, tmp_path: Path, monkeypatch) -> None:
    computed = []
    monkeypatch.setattr(hook, "_compute_trailer_args", lambda msg: computed.append(msg) or [])
    message = tmp_path / "MSG"
    message.write_text("subject\n", encoding="utf-8")

    assert hook.main([f"--git-index-file={tmp_path / 'idx'}", str(message)]) == 0
    assert computed == [str(message)]


def test_mirrored_tier0_reads_only_the_head_of_markdown(hook, tmp_path: Path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    (tmp_path / "plan.md").write_text(
        "---\ndeliverable_id: dlv-plan\n---\n" + "x" * (hook._FRONTMATTER_HEAD_BYTES * 2),
        encoding="utf-8",
    )
    (tmp_path / "module.py").write_text("---\ndeliverable_id: dlv-source\n---\n", encoding="utf-8")
    asked = []
    real_open = open

    def _open(path, *args, **kwargs):
        handle = real_open(path, *args, **kwargs)
        if str(path) in ("plan.md", "module.py"):
            real_read = handle.read
            handle = _Reader(handle, lambda size=-1: asked.append((str(path), size)) or real_read(size))
        return handle

    class _Reader:
        def __init__(self, inner, read):
            self._inner = inner
            self.read = read

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            self._inner.close()
            return False

    monkeypatch.setattr(hook, "open", _open, raising=False)

    assert hook._resolve_deliverable_id_from_paths(["module.py", "plan.md"]) == "dlv-plan"
    assert asked == [("plan.md", hook._FRONTMATTER_HEAD_BYTES)]
