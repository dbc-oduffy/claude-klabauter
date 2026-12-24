"""Names the engine resolves on a box survive the publish scrub.

The scrub rewrites the retrieval host's name wherever source text spells it whole, so an
import path, console script, tool name or plugin id spelled that way reaches the published
copy as a name no box resolves. Each one below is built at run time from the quoted slug
the scrub keeps; this fails when one of them carries the published placeholder again.
"""

from __future__ import annotations

import importlib
import importlib.util
from pathlib import Path

import pytest

_PLACEHOLDERS = ("example_retrieval_repo", "example-retrieval-repo")
_BIN = Path(__file__).resolve().parents[2] / "coordinator" / "bin"


def _tool(filename: str):
    spec = importlib.util.spec_from_file_location(filename.replace("-", "_").replace(".", "_"), _BIN / filename)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _module(dotted: str):
    return importlib.import_module(f"coordinator_core.{dotted}")


def _resolved_names() -> "list[tuple[str, object]]":
    return [
        ("backlog.rag_reads.READ_CONTRACT_MODULE", importlib.import_module("coordinator_core.backlog.rag_reads").READ_CONTRACT_MODULE),
        ("install.provisioned_interpreter._INSTALLER_REL", importlib.import_module("coordinator_core.install.provisioned_interpreter")._INSTALLER_REL.as_posix()),
        ("bash_guards._heavy_command_class._RAG_CLI_BASES", sorted(importlib.import_module("coordinator_core.bash_guards._heavy_command_class")._RAG_CLI_BASES)),
        ("host_hooks.ue_route.REQUIRED_TOOLS", sorted(importlib.import_module("coordinator_core.host_hooks.ue_route").REQUIRED_TOOLS)),
        ("host_hooks.ue_route._ADDON", importlib.import_module("coordinator_core.host_hooks.ue_route")._ADDON),
        ("ops.dispatch_emit.ue_engine_facts.CLAUSE", importlib.import_module("coordinator_core.ops.dispatch_emit.ue_engine_facts").CLAUSE),
        ("ops.dispatch_emit.ue_engine_facts._ADDON_MODULE", importlib.import_module("coordinator_core.ops.dispatch_emit.ue_engine_facts")._ADDON_MODULE),
        ("tenant_priority.SERVE_LINEAGE_MARKERS", list(importlib.import_module("coordinator_core.tenant_priority").SERVE_LINEAGE_MARKERS)),
        ("tenant_priority.PRIME_TENANT_KEY", _module("tenant_priority").PRIME_TENANT_KEY),
        ("ops.dispatch_emit.rag_use.GATED_ROLES_RELPATH", _module("ops.dispatch_emit.rag_use").GATED_ROLES_RELPATH),
        ("ops.dispatch_emit.run_rag_use_op._OUTAGE_RE", _module("ops.dispatch_emit.run_rag_use_op")._OUTAGE_RE.pattern),
        ("codex_runner.workflow._EXAMPLE_RETRIEVAL_REPO_ALLOW", _module("codex_runner.workflow")._EXAMPLE_RETRIEVAL_REPO_ALLOW),
        ("roadmap.prep_gate.FLEET_REPOS", _module("roadmap.prep_gate").FLEET_REPOS),
        ("ops.fleet.consumer_corpus_preflight.FLEET_REPO_KEYS", _module("ops.fleet.consumer_corpus_preflight").FLEET_REPO_KEYS),
        ("ops.probe_cwd_relevance._UE_ADDON", _module("ops.probe_cwd_example_retrieval_repo_relevance")._UE_ADDON),
        ("rulings.challenge._REPO_NAME_RE", _module("rulings.challenge")._REPO_NAME_RE.pattern),
        *((f"install.host_install_{host}._HTTP_ENV", _module(f"install.host_install_{host}")._HTTP_ENV.lower()) for host in ("agy", "codex", "mistral")),
        ("publish-repo-bundle-at-ceremony._CLI_NAME", _tool("publish-repo-bundle-at-ceremony.py")._CLI_NAME),
        ("scip-rebuild-at-ceremony._CLI_NAME", _tool("scip-rebuild-at-ceremony.py")._CLI_NAME),
    ]


@pytest.mark.parametrize("label, value", _resolved_names(), ids=[label for label, _ in _resolved_names()])
def test_a_resolved_name_never_carries_the_published_placeholder(label: str, value: object) -> None:
    text = str(value)
    assert not [placeholder for placeholder in _PLACEHOLDERS if placeholder in text], (
        f"{label} = {text!r} names the published placeholder; build it from the kept slug instead"
    )


def test_the_addon_opt_in_is_imported_by_its_kept_name() -> None:
    source = (Path(__file__).resolve().parents[1] / "ops" / "dispatch_emit" / "ue_engine_facts.py").read_text(encoding="utf-8")
    assert 'importlib.import_module(_ADDON_MODULE + ".tooling_opt_in")' in source
    assert "_ue_addon.tooling_opt_in import" not in source
