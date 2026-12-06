import os
import shutil
import subprocess
import tomllib
from pathlib import Path

import pytest

from clickforge.analyzer import analyze_repository
from clickforge.harbor_tasks import build_harbor_task
from clickforge.models import TaskProposal
from clickforge.validation import (
    ValidationResult,
    content_sha256,
    find_docker_executable,
    proposal_sha256,
    validate_patch_targets,
    validate_reference,
    validate_test_module,
)


def make_proposal() -> TaskProposal:
    return TaskProposal(
        slug="sample-feature",
        title="Sample feature",
        summary="Implement a focused sample behavior.",
        difficulty="medium",
        requirements=["Add the behavior"],
        acceptance_criteria=["The behavior is observable"],
        edge_cases=["Handle empty values"],
        source_files=["src/click/core.py"],
        baseline_sha="c" * 40,
        status="approved",
    )


PATCH = (
    "diff --git a/src/click/core.py b/src/click/core.py\n"
    "--- a/src/click/core.py\n"
    "+++ b/src/click/core.py\n"
    "@@ -1 +1 @@\n"
    "-old\n"
    "+new\n"
)
TESTS = "def test_feature():\n    assert True\n"


def test_patch_and_test_module_guards() -> None:
    assert validate_patch_targets(PATCH) == {"src/click/core.py"}
    with pytest.raises(ValueError, match="outside src/click"):
        validate_patch_targets(
            "--- a/src/click/../../outside.py\n+++ b/src/click/../../outside.py\n"
        )
    with pytest.raises(ValueError, match="test_ function"):
        validate_test_module("def helper():\n    pass\n")
    with pytest.raises(ValueError, match="valid Python"):
        validate_test_module("def test_bad(:\n")


def test_validation_result_requires_red_green_and_regression_green() -> None:
    result = ValidationResult("c" * 40, 1, 0, 0, "red", "green", "green")
    assert result.passed
    assert result.to_dict()["passed"] is True
    assert not ValidationResult("c" * 40, 0, 0, 0, "", "", "").passed


def test_validation_fingerprints_bind_exact_proposal_and_artifacts() -> None:
    proposal = make_proposal()
    proposal_hash = proposal_sha256(proposal)
    patch_hash = content_sha256(PATCH)
    tests_hash = content_sha256(TESTS)

    proposal.requirements.append("An additional reviewed requirement")

    assert proposal_sha256(proposal) != proposal_hash
    assert content_sha256(PATCH + "\n") != patch_hash
    assert content_sha256(TESTS + "\n") != tests_hash


def test_harbor_package_has_hidden_separate_verifier_and_pinned_baseline(tmp_path) -> None:
    task = build_harbor_task(make_proposal(), PATCH, TESTS, "c" * 40, tmp_path / "task")
    config = tomllib.loads((task / "task.toml").read_text(encoding="utf-8"))

    assert config["schema_version"] == "1.4"
    assert config["task"]["name"] == "clickforge/sample-feature"
    assert config["verifier"]["environment_mode"] == "separate"
    assert config["artifacts"] == ["/workspace/src/click/"]
    assert "cf19179" not in (task / "environment" / "Dockerfile").read_text(encoding="utf-8")
    assert "c" * 40 in (task / "environment" / "Dockerfile").read_text(encoding="utf-8")
    assert "reward.txt" in (task / "tests" / "test.sh").read_text(encoding="utf-8")
    assert b"\r" not in (task / "tests" / "test.sh").read_bytes()
    assert b"\r" not in (task / "solution" / "solve.sh").read_bytes()
    verifier_dockerfile = (task / "tests" / "Dockerfile").read_text(encoding="utf-8")
    assert "COPY test.sh /tests/test.sh" in verifier_dockerfile
    assert "COPY test_feature.py /tests/test_feature.py" in verifier_dockerfile
    assert "git apply" in (task / "solution" / "solve.sh").read_text(encoding="utf-8")


@pytest.mark.skipif(shutil.which("harbor") is None, reason="Harbor CLI is not installed")
def test_generated_task_passes_installed_harbor_linter(tmp_path) -> None:
    task = build_harbor_task(make_proposal(), PATCH, TESTS, "c" * 40, tmp_path / "lint-task")
    result = subprocess.run(
        ["harbor", "lint", str(task)], capture_output=True, text=True, check=False
    )

    assert result.returncode == 0, result.stdout + result.stderr


def test_package_rejects_unreviewed_or_unvalidated_data(tmp_path) -> None:
    proposal = make_proposal()
    proposal.status = "proposed"
    with pytest.raises(ValueError, match="approved"):
        build_harbor_task(proposal, PATCH, TESTS, "c" * 40, tmp_path / "unapproved")

    with pytest.raises(ValueError, match="same pinned baseline"):
        build_harbor_task(make_proposal(), PATCH, TESTS, "d" * 40, tmp_path / "wrong-baseline")


def _docker_available() -> bool:
    try:
        find_docker_executable()
    except RuntimeError:
        return False
    return True


@pytest.mark.skipif(
    os.environ.get("CLICKFORGE_RUN_DOCKER_TESTS") != "1"
    or not _docker_available(),
    reason="set CLICKFORGE_RUN_DOCKER_TESTS=1 with Docker available to run the full isolated validation",
)
def test_reference_validation_runs_red_green_and_regression_in_docker() -> None:
    repository = Path(__file__).parents[1] / "vendor" / "click"
    report = analyze_repository(repository)
    proposal = make_proposal()
    proposal.baseline_sha = report.baseline_sha
    patch = (
        "diff --git a/src/click/_clickforge_validation_probe.py "
        "b/src/click/_clickforge_validation_probe.py\n"
        "new file mode 100644\n"
        "--- /dev/null\n"
        "+++ b/src/click/_clickforge_validation_probe.py\n"
        "@@ -0,0 +1,2 @@\n"
        "+def clickforge_validation_probe():\n"
        "+    return 'available'\n"
    )
    tests = (
        "import importlib.util\n\n"
        "def test_probe_feature():\n"
        "    assert importlib.util.find_spec('click._clickforge_validation_probe') is not None\n"
    )

    result = validate_reference(repository, proposal, patch, tests)

    assert result.passed


@pytest.mark.skipif(
    os.environ.get("CLICKFORGE_RUN_HARBOR_DOCKER_TESTS") != "1"
    or not _docker_available()
    or shutil.which("harbor") is None,
    reason="set CLICKFORGE_RUN_HARBOR_DOCKER_TESTS=1 with Harbor and Docker available",
)
def test_generated_harbor_environment_builds_pinned_click_checkout(tmp_path) -> None:
    repository = Path(__file__).parents[1] / "vendor" / "click"
    report = analyze_repository(repository)
    proposal = make_proposal()
    proposal.baseline_sha = report.baseline_sha
    task = build_harbor_task(
        proposal, PATCH, TESTS, report.baseline_sha, tmp_path / "environment-smoke"
    )
    docker = find_docker_executable()
    environment = os.environ.copy()
    docker_directory = str(Path(docker).resolve().parent)
    environment["PATH"] = docker_directory + os.pathsep + environment.get("PATH", "")
    result = subprocess.run(
        [
            "harbor",
            "task",
            "start-env",
            "--path",
            str(task),
            "--env",
            "docker",
            "--non-interactive",
        ],
        capture_output=True,
        text=True,
        timeout=1200,
        check=False,
        env=environment,
    )

    assert result.returncode == 0, result.stdout + result.stderr