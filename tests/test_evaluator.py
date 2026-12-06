import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from clickforge import evaluator
from clickforge.analyzer import analyze_repository
from clickforge.harbor_tasks import build_harbor_task
from clickforge.models import TaskProposal


def test_harbor_evaluation_uses_local_task_path_and_records_actual_result(
    tmp_path, monkeypatch
) -> None:
    task = tmp_path / "sample-task"
    task.mkdir()
    (task / "task.toml").write_text('schema_version = "1.4"\n', encoding="utf-8")
    calls = []

    def fake_run(command, **kwargs):
        calls.append((command, kwargs))
        jobs = Path(command[command.index("--jobs-dir") + 1])
        trial = jobs / "job" / "trial" / "result.json"
        trial.parent.mkdir(parents=True)
        trial.write_text(
            json.dumps(
                {
                    "trial_name": "sample-task-run",
                    "verifier_result": {"reward": 1.0},
                }
            ),
            encoding="utf-8",
        )
        summary = jobs / "job" / "result.json"
        summary.write_text(json.dumps({"n_total_trials": 1}), encoding="utf-8")
        metrics = jobs / "job" / "metrics.json"
        metrics.write_text(json.dumps({"reward/mean": 1.0}), encoding="utf-8")
        return subprocess.CompletedProcess(command, 0, stdout="Harbor completed", stderr="")

    docker = tmp_path / "docker.exe"
    monkeypatch.setattr(evaluator, "find_docker_executable", lambda: str(docker))
    monkeypatch.setattr(evaluator.subprocess, "run", fake_run)

    report_path = evaluator.run_harbor_evaluation(
        task, "oracle", "oracle", tmp_path / "jobs", tmp_path / "reports"
    )

    command, kwargs = calls[0]
    assert command[command.index("--path") + 1] == str(task.resolve())
    assert "--dataset" not in command
    assert command[command.index("--agent") + 1] == "oracle"
    assert kwargs["env"]["PATH"].startswith(str(tmp_path.resolve()))
    report = json.loads(report_path.read_text(encoding="utf-8"))
    assert report["status"] == "completed"
    assert report["stdout"] == "Harbor completed"
    assert report["model"] == "oracle"
    assert report["trial_count"] == 1
    assert report["trial_results"][0]["data"]["verifier_result"]["reward"] == 1.0
    assert report["job_summaries"][0]["data"]["n_total_trials"] == 1
    assert report["aggregate_metrics"][0]["data"]["reward/mean"] == 1.0


def test_harbor_nonzero_trial_error_is_not_reported_as_completed(tmp_path, monkeypatch) -> None:
    task = tmp_path / "sample-task"
    task.mkdir()
    (task / "task.toml").write_text('schema_version = "1.4"\n', encoding="utf-8")

    def fake_run(command, **kwargs):
        jobs = Path(command[command.index("--jobs-dir") + 1])
        trial = jobs / "job" / "trial" / "result.json"
        trial.parent.mkdir(parents=True)
        trial.write_text(
            json.dumps(
                {
                    "trial_name": "sample-task-run",
                    "exception_info": {"exception_type": "RewardFileNotFoundError"},
                }
            ),
            encoding="utf-8",
        )
        return subprocess.CompletedProcess(command, 0, stdout="Finished", stderr="")

    monkeypatch.setattr(evaluator, "find_docker_executable", lambda: str(tmp_path / "docker.exe"))
    monkeypatch.setattr(evaluator.subprocess, "run", fake_run)

    with pytest.raises(RuntimeError, match="errored trial"):
        evaluator.run_harbor_evaluation(
            task, "oracle", "oracle", tmp_path / "jobs", tmp_path / "reports"
        )

    report_path = next((tmp_path / "reports").glob("*.json"))
    report = json.loads(report_path.read_text(encoding="utf-8"))
    assert report["status"] == "trial_errors"
    assert report["failed_trial_count"] == 1


@pytest.mark.skipif(
    os.environ.get("CLICKFORGE_RUN_HARBOR_EVALUATION") != "1"
    or shutil.which("harbor") is None,
    reason="set CLICKFORGE_RUN_HARBOR_EVALUATION=1 with Harbor and Docker available",
)
def test_harbor_oracle_smoke_run_writes_a_trial_result(tmp_path) -> None:
    repository = Path(__file__).parents[1] / "vendor" / "click"
    baseline_sha = analyze_repository(repository).baseline_sha
    proposal = TaskProposal(
        slug="temporary-oracle-smoke",
        title="Temporary Oracle smoke check",
        summary="Temporary integration check; not a generated task or benchmark score.",
        difficulty="easy",
        requirements=["The reference patch adds the temporary probe module"],
        acceptance_criteria=["The verifier can import the probe module"],
        edge_cases=["The baseline does not contain the new module"],
        source_files=["src/click/__init__.py"],
        baseline_sha=baseline_sha,
        status="approved",
    )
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
    task = build_harbor_task(proposal, patch, tests, baseline_sha, tmp_path / "smoke-task")

    report_path = evaluator.run_harbor_evaluation(
        task, "oracle", "oracle", tmp_path / "jobs", tmp_path / "reports"
    )

    report = json.loads(report_path.read_text(encoding="utf-8"))
    results = list((tmp_path / "jobs").rglob("result.json"))
    assert report["status"] == "completed"
    assert results, "Harbor did not write any per-trial result.json"
    assert report["trial_count"] == 1
    trial_result = report["trial_results"][0]["data"]
    assert trial_result["exception_info"] is None, trial_result
    verifier_result = trial_result["verifier_result"]
    reward = (
        verifier_result.get("rewards", verifier_result.get("reward"))
        if isinstance(verifier_result, dict)
        else None
    )
    if reward is None:
        reward = trial_result.get("reward")
    if isinstance(reward, dict):
        reward = reward.get("reward")
    assert reward == 1.0, trial_result