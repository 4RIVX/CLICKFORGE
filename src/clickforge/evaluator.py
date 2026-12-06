from __future__ import annotations

import json
import os
import re
import subprocess
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from clickforge.validation import find_docker_executable


def run_harbor_evaluation(
    task_directory: Path,
    agent: str,
    model: str,
    jobs_directory: Path,
    report_directory: Path,
) -> Path:
    task_directory = task_directory.resolve()
    if not (task_directory / "task.toml").is_file():
        raise FileNotFoundError(f"Harbor task.toml not found: {task_directory}")
    jobs_directory.mkdir(parents=True, exist_ok=True)
    report_directory.mkdir(parents=True, exist_ok=True)
    command = [
        "harbor",
        "run",
        "--path",
        str(task_directory),
        "--agent",
        agent,
        "--model",
        model,
        "--env",
        "docker",
        "--jobs-dir",
        str(jobs_directory.resolve()),
        "--quiet",
    ]
    started_at = datetime.now(UTC).isoformat()
    try:
        docker = find_docker_executable()
        environment = os.environ.copy()
        docker_directory = str(Path(docker).resolve().parent)
        environment["PATH"] = docker_directory + os.pathsep + environment.get("PATH", "")
        result = subprocess.run(
            command,
            capture_output=True,
            text=True,
            timeout=7200,
            check=False,
            env=environment,
        )
    except (OSError, subprocess.SubprocessError) as error:
        raise RuntimeError(f"Harbor evaluation could not be started: {error}") from error

    result_outputs = _collect_json_outputs(jobs_directory, "result.json")
    report: dict[str, Any] = {
        "task": str(task_directory),
        "agent": agent,
        "model": model,
        "command": command,
        "exit_code": result.returncode,
        "status": "failed" if result.returncode else "completed",
        "started_at": started_at,
        "stdout": result.stdout,
        "stderr": result.stderr,
        "trial_count": 0,
        "trial_results": [],
        "job_summaries": [],
        "aggregate_metrics": [],
        "note": "Scores must be read from Harbor's result files; no score is inferred here.",
    }
    report["trial_results"] = [
        output
        for output in result_outputs
        if isinstance(output.get("data"), dict) and "trial_name" in output["data"]
    ]
    report["job_summaries"] = [
        output
        for output in result_outputs
        if isinstance(output.get("data"), dict) and "n_total_trials" in output["data"]
    ]
    report["aggregate_metrics"] = _collect_json_outputs(jobs_directory, "metrics.json")
    report["trial_count"] = len(report["trial_results"])
    report["failed_trial_count"] = sum(
        isinstance(output.get("data"), dict)
        and output["data"].get("exception_info") is not None
        for output in report["trial_results"]
    )
    if result.returncode == 0 and not report["trial_results"]:
        report["status"] = "missing_trial_results"
    elif result.returncode == 0 and report["failed_trial_count"]:
        report["status"] = "trial_errors"
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
    safe_agent = re.sub(r"[^a-zA-Z0-9_-]+", "-", agent).strip("-") or "agent"
    report_path = report_directory / f"{task_directory.name}-{safe_agent}-{stamp}.json"
    report_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    if result.returncode:
        raise RuntimeError(
            f"Harbor evaluation failed (exit {result.returncode}); run report: {report_path}"
        )
    if not report["trial_results"]:
        raise RuntimeError(f"Harbor exited successfully but wrote no trial results: {report_path}")
    if report["failed_trial_count"]:
        raise RuntimeError(
            f"Harbor recorded {report['failed_trial_count']} errored trial(s); see {report_path}"
        )
    return report_path


def _collect_json_outputs(directory: Path, filename: str) -> list[dict[str, Any]]:
    outputs = []
    for path in sorted(directory.rglob(filename)):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as error:
            outputs.append(
                {"path": str(path.relative_to(directory)), "read_error": str(error)}
            )
            continue
        outputs.append({"path": str(path.relative_to(directory)), "data": data})
    return outputs