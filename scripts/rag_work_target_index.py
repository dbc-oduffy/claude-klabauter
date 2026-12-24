#!/usr/bin/env python3
"""Make example-retrieval-repo ready for a cloud session's work-target repos, and say whether it is.

Usage:
    rag_work_target_index.py [KEYS] [--may-build KEYS]
                                      # pull; KEYS = "repos.a" or "repos.a,repos.b"
    rag_work_target_index.py --within SECONDS
                                      # before launch: one pull per unfinished repo, no build,
                                      # done by the deadline
    rag_work_target_index.py --status # print the readiness file; exit 0 only when ready

KEYS defaults to what `cloud_setup.py` could not finish (`unfinished_keys`), else to the
session focus variable (`cloud_setup.SESSION_FOCUS_ENV`), read here because a session runs
this with its own environment. Each key resolves to a
mounted checkout by the fleet `repos.<name>` convention.

Per target: pull the repo's published index and register the root, with the packages the read
profile already has. A failed pull is retried, then reported as failed; it is never answered
with a local build. Only a repo that publishes no index at all, and that `--may-build` names
(default: every key given, or the session focus when none is), gets the structural (Layer 1) pass, which first installs
example-retrieval-repo's `write` profile. That is bulk transfer: `cloud_setup.py` only ever
starts this script detached.

`--within` is the one command an environment's setup script runs under its
`with-network-secrets` prefix, where a saved GitHub key exists. Nothing it starts outlives it.

Cloud-only: refuses to run off a cloud host, so a local install is never touched.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import cloud_setup  # noqa: E402

STATUS_PATH = Path("/root/rag-work-target-readiness.json")
LOG_PATH = Path("/root/rag-work-target-index.log")
WRITE_PROFILE_MODULES = ("torch", "sentence_transformers", "transformers", "einops")
#: Structural producers that need no SCIP build and no embed model (cloud-fleet-index
#: skill, Step 3 "lite pass").
LITE_PRODUCERS = (
    "structural_index_lite_python,structural_index_treesitter,structural_index_typescript,"
    "doc_links_producer"
)


def parse_targets(raw: str | None) -> list[str]:
    """`repos.a` or `repos.a,repos.b` -> ordered, de-duplicated keys."""
    seen: list[str] = []
    for part in (raw or "").split(","):
        key = part.strip()
        if key and key not in seen:
            seen.append(key)
    return seen


def resolve_roots(keys: list[str], known: dict[str, str] | None = None) -> dict[str, str | None]:
    """Each key's checkout path, or None when nothing mounted answers to it."""
    mounted = {k: str(v) for k, v in cloud_setup.mounted_sibling_checkouts().items()}
    mounted.update(known or {})
    return {key: mounted.get(key) for key in keys}


def read_status(path: Path | None = None) -> dict | None:
    try:
        return json.loads((path or STATUS_PATH).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def unfinished_keys() -> list[str]:
    """Every repo the readiness file records as failed: boot's pulls run without GitHub credentials."""
    targets = (read_status() or {}).get("targets") or {}
    return [key for key, entry in targets.items() if entry.get("state") == "failed"]


def write_status(status: dict, path: Path | None = None) -> None:
    path = path or STATUS_PATH
    status["updated_at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    targets = status.get("targets") or {}
    states = {t.get("state") for t in targets.values()}
    if not targets:
        status["verdict"] = "no_targets"
    elif states <= {"ready", cloud_setup.INDEX_NOT_PUBLISHED}:
        status["verdict"] = "ready"
    elif states & {"queued", "indexing"} or status.get("phase") == "write_profile":
        status["verdict"] = "indexing"
    else:
        status["verdict"] = "not_ready"
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(status, indent=2), encoding="utf-8", newline="\n")
    tmp.replace(path)


def initial_status(roots: dict[str, str | None], rag_root: str) -> dict:
    return {
        "rag_root": rag_root,
        "log": str(LOG_PATH),
        "remedy": f"{sys.executable} {Path(__file__).resolve()}",
        "targets": {
            key: {"root": root, "state": "queued" if root else "unresolved"}
            for key, root in roots.items()
        },
    }


#: Ceiling for one logged step (bundle pull, pip install of the write profile); a hung egress
#: proxy otherwise leaves the worker status at "indexing" forever. Probes use PROBE_TIMEOUT_S.
RUN_TIMEOUT_S = 1800.0
PROBE_TIMEOUT_S = 30.0
_TIMEOUT_RC = 124


#: Set by `--within`: the `time.monotonic()` by which every step must have ended.
_deadline: float | None = None


def _time_left() -> float:
    return RUN_TIMEOUT_S if _deadline is None else max(0.0, min(RUN_TIMEOUT_S, _deadline - time.monotonic()))


def _run(argv: list[str], log) -> int:
    limit = _time_left()
    if not limit:
        log.write(b"not run: the pre-launch time limit was spent\n")
        log.flush()
        return _TIMEOUT_RC
    log.write(f"\n$ {' '.join(argv)}\n".encode())
    log.flush()
    try:
        return subprocess.run(argv, stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, timeout=limit).returncode  # popup-intentional-last-resort: cloud-only script
    except subprocess.TimeoutExpired:
        log.write(f"timed out after {limit:.0f}s\n".encode())
        log.flush()
        return _TIMEOUT_RC


def _run_captured(argv: list[str], log) -> tuple[int, str]:
    """`_run`, also returning what the command wrote to `log`."""
    log.flush()
    start = os.path.getsize(log.name)
    rc = _run(argv, log)
    with open(log.name, "rb") as written:
        written.seek(start)
        return rc, written.read().decode("utf-8", "replace")


#: Attempts at the pull, and the wait between them.
BUNDLE_PULL_ATTEMPTS = 3
BUNDLE_PULL_RETRY_S = 30.0


def pull_index(cli: str, root: str, log, *, replace: bool = False, sleep=time.sleep) -> dict:
    """Land `root`'s published index; the last attempt's `cloud_setup.pull_outcome`.

    `replace`: only for a root boot left without an index. A replacing pull swaps the store in
    and rebinds the running daemon, whose handles are otherwise on the empty one it booted with.
    """
    owner_repo = cloud_setup._github_owner_repo(Path(root))
    if not owner_repo:
        return {"state": cloud_setup.INDEX_NOT_PUBLISHED, "reason": "the checkout has no GitHub origin"}
    argv = cloud_setup.pull_index_argv(cli, root, owner_repo, replace=replace)
    outcome: dict = {}
    for attempt in range(BUNDLE_PULL_ATTEMPTS if _deadline is None else 1):
        if attempt:
            sleep(BUNDLE_PULL_RETRY_S)
        rc, output = _run_captured(argv, log)
        outcome = cloud_setup.pull_outcome(rc, output)
        if outcome["state"] != cloud_setup.INDEX_FAILED:
            break
    return outcome


def _write_profile_missing() -> bool:
    probe = "import importlib.util,sys;sys.exit(any(importlib.util.find_spec(m) is None for m in sys.argv[1:]))"
    try:
        return subprocess.run([sys.executable, "-c", probe, *WRITE_PROFILE_MODULES], timeout=PROBE_TIMEOUT_S).returncode != 0  # popup-intentional-last-resort: cloud-only script
    except subprocess.TimeoutExpired:
        return True


def _log_probe_failure(msg: str) -> None:
    try:
        with open(LOG_PATH, "ab") as log:
            log.write((msg + "\n").encode())
    except OSError:
        pass


def detect_kind(rag_root: str, root: str) -> str:
    """example-retrieval-repo's own kind detection for `root`; `index --non-interactive` refuses any other."""
    module = f"{cloud_setup.RETRIEVAL_MODULE_PREFIX}_core.project_type"
    probe = f"import sys;from pathlib import Path;from {module} import detect;print(detect(Path(sys.argv[1])))"
    try:
        out = subprocess.run([sys.executable, "-c", probe, root], cwd=rag_root, capture_output=True, text=True, timeout=PROBE_TIMEOUT_S)  # popup-intentional-last-resort: cloud-only script
    except subprocess.TimeoutExpired:
        _log_probe_failure(f"detect_kind timed out for {root}")
        return "generic"
    if out.returncode != 0:
        _log_probe_failure(f"detect_kind failed for {root}: {out.stderr.strip()[-500:]}")
        return "generic"
    return out.stdout.strip()


def write_profile_argv(rag_root: str) -> list[str]:
    # external-constraint: `--use-pep517`: an sdist without pyproject.toml otherwise builds through
    # `setup.py bdist_wheel` against the distro setuptools, which fails (`install_layout`).
    constraints = Path(rag_root) / f"{cloud_setup.RETRIEVAL_MODULE_PREFIX}_scripts" / "constraints.txt"
    return [sys.executable, "-m", "pip", "install", "-q", "--use-pep517", "-e", f"{rag_root}[write]",
            "-c", str(constraints), "--extra-index-url", "https://download.pytorch.org/whl/cpu"]


def _ensure_write_profile(rag_root: str, status: dict, log) -> bool:
    """Install the write profile once per run, if absent; whether a local build can go ahead."""
    if "write_profile" not in status:
        if not _write_profile_missing():
            return True
        status["phase"] = "write_profile"
        write_status(status)
        started = time.monotonic()
        rc = _run(write_profile_argv(rag_root), log)
        status["write_profile"] = {"rc": rc, "elapsed_s": round(time.monotonic() - started, 1)}
        status["phase"] = "index"
    return status["write_profile"]["rc"] == 0


def _build_locally(cli: str, rag_root: str, entry: dict, status: dict, log) -> None:
    if not _ensure_write_profile(rag_root, status, log):
        entry.update(state="failed", reason="no published index, and the write profile install failed; see log")
        return
    entry["kind"] = detect_kind(rag_root, entry["root"])
    rc = _run([sys.executable, cli, "index", "--project-root", entry["root"], "--kind", entry["kind"],
               "--require-uproject", "false", "--non-interactive", f"--producers={LITE_PRODUCERS}"], log)
    entry.update(state="ready" if rc == 0 else "failed", rc=rc, source="scratch")
    if rc != 0:
        entry["reason"] = f"no published index, and the local build exited {rc}; see log"


def run(keys: list[str], rag_root: str, known: dict[str, str] | None = None,
        may_build: list[str] | None = None) -> dict:
    """Finish `keys`, keeping what the readiness file already says about every other repo."""
    may_build = keys if may_build is None else may_build
    status = initial_status(resolve_roots(keys, known), rag_root)
    boot_failed = set(unfinished_keys())
    others = ((read_status() or {}).get("targets") or {}).items()
    status["targets"].update({key: entry for key, entry in others if key not in status["targets"]})
    status["pid"] = os.getpid()
    status["phase"] = "index"
    write_status(status)
    cli = str(Path(rag_root) / f"{cloud_setup.RETRIEVAL_MODULE_PREFIX}_cli.py")
    with open(LOG_PATH, "ab") as log:
        for key in keys:
            entry = status["targets"][key]
            if entry["state"] != "queued":
                continue
            entry["state"] = "indexing"
            write_status(status)
            started = time.monotonic()
            outcome = pull_index(cli, entry["root"], log, replace=key in boot_failed)
            if outcome["state"] == cloud_setup.INDEX_NOT_PUBLISHED and key in may_build:
                rc = _run(cloud_setup.register_index_argv(cli, entry["root"]), log)
                if rc == 0:
                    _build_locally(cli, rag_root, entry, status, log)
                else:
                    entry.update(state="failed", reason=f"registering the root exited {rc}; see log")
            else:
                entry.update(outcome)
                if outcome["state"] == cloud_setup.INDEX_READY:
                    entry["source"] = "bundle"
                    rc = _run(cloud_setup.register_index_argv(cli, entry["root"]), log)
                    if rc != 0:
                        entry.update(state="failed", reason=f"the index landed but registering the root exited {rc}; see log")
            entry["elapsed_s"] = round(time.monotonic() - started, 1)
            write_status(status)
        status["phase"] = "done"
        write_status(status)
    return status


def main(argv: list[str]) -> int:
    if argv[:1] == ["--status"]:
        status = read_status()
        print(json.dumps(status, indent=2) if status else f"no readiness file at {STATUS_PATH}")
        return 0 if status and status.get("verdict") == "ready" else 1
    ok, reason = cloud_setup.host_precondition_met()
    if not ok:
        print(f"[rag_work_target_index] refusing: {reason}")
        return 2
    global _deadline
    may_build = None
    if argv[:1] == ["--within"]:
        _deadline = time.monotonic() + float(argv[1])
        if not (keys := unfinished_keys()):
            print("[rag_work_target_index] nothing to do: setup left no index unlanded")
            return 0
        argv, may_build = [",".join(keys)], []
    if "--may-build" in argv:
        at = argv.index("--may-build")
        may_build = parse_targets(argv[at + 1] if at + 1 < len(argv) else "")
        argv = argv[:at] + argv[at + 2:]
    if argv:
        keys = parse_targets(argv[0])
    else:
        focus = parse_targets(os.environ.get(cloud_setup.SESSION_FOCUS_ENV))
        keys = unfinished_keys() or focus
        may_build = focus if may_build is None else may_build
    rag_root = cloud_setup.locate_existing_checkout(cloud_setup.RETRIEVAL_REPO_SLUG)
    if not keys or rag_root is None:
        print("[rag_work_target_index] nothing to do: no target keys, or no example-retrieval-repo checkout")
        return 2
    status = run(keys, str(rag_root), may_build=may_build)
    print(json.dumps(status, indent=2))
    return 0 if status["verdict"] == "ready" else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
