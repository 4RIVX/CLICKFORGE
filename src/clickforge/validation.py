from __future__ import annotations

import ast
import hashlib
import json
import os
import shutil
import subprocess
import tempfile
import uuid
from dataclasses import asdict, dataclass
from pathlib import Path

from clickforge.models import TaskProposal


@dataclass(slots=True)
class ValidationResult:
    baseline_sha: str
    baseline_feature_exit_code: int
    reference_feature_exit_code: int
    regression_exit_code: int
    baseline_output: str
    reference_output: str
    regression_output: str
    reference_patch_sha256: str = ""
    feature_tests_sha256: str = ""
    proposal_sha256: str = ""

    @property
    def passed(self) -> bool:
        return (
            self.baseline_feature_exit_code != 0
            and self.reference_feature_exit_code == 0
            and self.regression_exit_code == 0
        )

    def to_dict(self) -> dict[str, object]:
        result = asdict(self)
        result["passed"] = self.passed
        return result


def validate_patch_targets(patch: str) -> set[str]:
    if not patch.strip() or "GIT binary patch" in patch:
        raise ValueError("reference patch must be a non-empty text unified diff")
    targets: set[str] = set()
    for line in patch.splitlines():
        if not line.startswith(("+++ ", "--- ")):
            continue
        path = line[4:].split("\t", 1)[0]
        if path == "/dev/null":
            continue
        path = path.removeprefix("a/").removeprefix("b/").replace("\\", "/")
        parts = path.split("/")
        if (
            path.startswith("/")
            or ":" in parts[0]
            or ".." in parts
            or not path.startswith("src/click/")
        ):
            raise ValueError(f"patch target is outside src/click: {path}")
        targets.add(path)
    if not targets:
        raise ValueError("patch does not contain any src/click file changes")
    return targets


def validate_test_module(test_source: str) -> None:
    try:
        tree = ast.parse(test_source, filename="test_feature.py")
    except SyntaxError as error:
        raise ValueError(f"feature tests are not valid Python: {error}") from error
    test_names = [
        node.name
        for node in ast.walk(tree)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        and node.name.startswith("test_")
    ]
    if not test_names:
        raise ValueError("feature test module must define at least one test_ function")


def validate_reference(
    repository: Path,
    proposal: TaskProposal,
    patch: str,
    test_source: str,
) -> ValidationResult:
    repository = repository.resolve()
    if proposal.status != "approved":
        raise ValueError("only approved tasks can be validated")
    validate_patch_targets(patch)
    validate_test_module(test_source)

    actual_sha = _git(repository, "rev-parse", "HEAD")
    if actual_sha != proposal.baseline_sha:
        raise ValueError(
            f"baseline mismatch: proposal uses {proposal.baseline_sha}, repository is {actual_sha}"
        )
    if _git(repository, "status", "--porcelain"):
        raise ValueError("baseline repository has local changes; validation requires a clean checkout")

    with tempfile.TemporaryDirectory(prefix="clickforge-validation-") as temporary:
        root = Path(temporary)
        baseline = root / "baseline"
        candidate = root / "candidate"
        ignore = shutil.ignore_patterns(
            ".git", "__pycache__", ".pytest_cache", ".venv", "build", "dist", "*.pyc"
        )
        shutil.copytree(repository, baseline, ignore=ignore)
        shutil.copytree(repository, candidate, ignore=ignore)
        feature_test = "tests/test_clickforge_feature.py"
        for checkout in (baseline, candidate):
            (checkout / feature_test).write_text(test_source, encoding="utf-8")
        _apply_patch(candidate, patch)
        image = f"clickforge-validator-{uuid.uuid4().hex[:12]}"
        docker = find_docker_executable()
        dockerfile_dir = root / "image"
        dockerfile_dir.mkdir()
        (dockerfile_dir / "Dockerfile").write_text(
            "FROM python:3.12.13-slim\n"
            "RUN apt-get update && apt-get install -y --no-install-recommends less "
            "&& rm -rf /var/lib/apt/lists/*\n"
            "RUN python -m pip install --no-cache-dir pytest==9.2.0 click==8.5.1\n",
            encoding="utf-8",
        )
        docker_environment = _docker_environment(docker)
        try:
            _run_checked(
                [docker, "build", "--quiet", "--tag", image, str(dockerfile_dir)],
                environment=docker_environment,
            )
            baseline_result = _docker_pytest(
                docker, docker_environment, image, baseline, feature_test
            )
            feature_result = _docker_pytest(
                docker, docker_environment, image, candidate, feature_test
            )
            regression_result = _docker_pytest(
                docker, docker_environment, image, candidate, "tests"
            )
        finally:
            subprocess.run(
                [docker, "image", "rm", "--force", image],
                capture_output=True,
                text=True,
                timeout=60,
                check=False,
                env=docker_environment,
            )

    result = ValidationResult(
        baseline_sha=actual_sha,
        baseline_feature_exit_code=baseline_result.returncode,
        reference_feature_exit_code=feature_result.returncode,
        regression_exit_code=regression_result.returncode,
        baseline_output=_output(baseline_result),
        reference_output=_output(feature_result),
        regression_output=_output(regression_result),
        reference_patch_sha256=content_sha256(patch),
        feature_tests_sha256=content_sha256(test_source),
        proposal_sha256=proposal_sha256(proposal),
    )
    if not result.passed:
        raise ValueError(
            "reference validation failed: expected feature tests to fail on baseline, "
            "pass on reference, and all regression tests to pass. Exit codes: "
            f"baseline={result.baseline_feature_exit_code}, "
            f"reference={result.reference_feature_exit_code}, "
            f"regression={result.regression_exit_code}.\n"
            "Regression test output (last 12000 characters):\n"
            + result.regression_output[-12_000:]
        )
    return result


def _git(repository: Path, *arguments: str) -> str:
    result = _run_checked(["git", "-C", str(repository), *arguments])
    return result.stdout.strip()


def _apply_patch(repository: Path, patch: str) -> None:
    _run_checked(
        ["git", "-C", str(repository), "apply", "--check", "--whitespace=nowarn"],
        input_text=patch,
    )
    _run_checked(
        ["git", "-C", str(repository), "apply", "--whitespace=nowarn"],
        input_text=patch,
    )


def find_docker_executable() -> str:
    executable = shutil.which("docker")
    if executable:
        return executable
    if os.name == "nt":
        program_files = Path(os.environ.get("ProgramFiles", r"C:\Program Files"))
        candidate = program_files / "Docker" / "Docker" / "resources" / "bin" / "docker.exe"
        if candidate.is_file():
            return str(candidate)
    raise RuntimeError("Docker CLI was not found on PATH or in the standard Docker Desktop location")


def content_sha256(content: str) -> str:
    return hashlib.sha256(content.encode("utf-8")).hexdigest()


def proposal_sha256(proposal: TaskProposal) -> str:
    serialized = json.dumps(
        proposal.to_dict(), ensure_ascii=False, sort_keys=True, separators=(",", ":")
    )
    return content_sha256(serialized)


def _docker_environment(docker: str) -> dict[str, str]:
    environment = os.environ.copy()
    docker_directory = str(Path(docker).resolve().parent)
    environment["PATH"] = docker_directory + os.pathsep + environment.get("PATH", "")
    return environment


def _docker_pytest(
    docker: str,
    environment: dict[str, str],
    image: str,
    repository: Path,
    target: str,
) -> subprocess.CompletedProcess[str]:
    source = str(repository.resolve()).replace("\\", "/")
    mount = f"type=bind,source={source},target=/workspace,readonly"
    return _run_checked(
        [
            docker,
            "run",
            "--rm",
            "--network=none",
            "--read-only",
            "--memory=3g",
            "--cpus=2",
            "--tmpfs",
            "/tmp:rw,exec,nosuid,size=128m",
            "--mount",
            mount,
            "--workdir",
            "/workspace",
            "--env",
            "PYTHONPATH=/workspace/src",
            "--env",
            "PYTHONDONTWRITEBYTECODE=1",
            image,
            "python",
            "-m",
            "pytest",
            "-q",
            "--tb=short",
            "-p",
            "no:cacheprovider",
            target,
        ],
        check=False,
        environment=environment,
    )


def _run_checked(
    command: list[str],
    input_text: str | None = None,
    check: bool = True,
    environment: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    try:
        result = subprocess.run(
            command,
            input=input_text,
            check=False,
            capture_output=True,
            text=True,
            timeout=1800,
            env=environment,
        )
    except (OSError, subprocess.SubprocessError) as error:
        raise RuntimeError(f"command could not be run: {command[0]}: {error}") from error
    if check and result.returncode:
        raise RuntimeError(
            f"command failed ({result.returncode}): {' '.join(command)}\n"
            f"{_output(result)}"
        )
    return result


def _output(result: subprocess.CompletedProcess[str]) -> str:
    return (result.stdout + result.stderr).strip()