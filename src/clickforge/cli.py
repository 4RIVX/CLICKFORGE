from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

from clickforge.analyzer import analyze_repository
from clickforge.evaluator import run_harbor_evaluation
from clickforge.generator import GeminiClient, TaskGenerator
from clickforge.harbor_tasks import build_harbor_task
from clickforge.models import TaskProposal
from clickforge.pipeline import load_proposals, save_proposal, update_review
from clickforge.validation import content_sha256, proposal_sha256, validate_reference


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="clickforge",
        description="Generate, validate, package, and evaluate Click coding tasks.",
    )
    commands = parser.add_subparsers(dest="command", required=True)

    analyze = commands.add_parser("analyze", help="analyze the pinned Click checkout")
    analyze.add_argument("repository", nargs="?", type=Path, default=Path("vendor/click"))
    analyze.add_argument("--output", type=Path, default=Path("evaluations/baseline-analysis.json"))
    analyze.set_defaults(handler=_analyze)

    propose = commands.add_parser("propose", help="ask Gemini for human-reviewable task ideas")
    propose.add_argument("repository", nargs="?", type=Path, default=Path("vendor/click"))
    propose.add_argument("--count", type=int, default=3)
    propose.add_argument("--proposals-dir", type=Path, default=Path("generated_tasks/proposals"))
    propose.add_argument("--model", default=None)
    propose.set_defaults(handler=_propose)

    review = commands.add_parser("review", help="approve or reject a proposal")
    review.add_argument("slug")
    decision = review.add_mutually_exclusive_group(required=True)
    decision.add_argument("--approve", action="store_true")
    decision.add_argument("--reject", action="store_true")
    review.add_argument("--reason", default="")
    review.add_argument("--proposals-dir", type=Path, default=Path("generated_tasks/proposals"))
    review.set_defaults(handler=_review)

    implement = commands.add_parser("implement", help="generate a reference patch and independent tests")
    implement.add_argument("slug")
    implement.add_argument("--repository", type=Path, default=Path("vendor/click"))
    implement.add_argument("--proposals-dir", type=Path, default=Path("generated_tasks/proposals"))
    implement.add_argument("--drafts-dir", type=Path, default=Path("generated_tasks/drafts"))
    implement.add_argument("--model", default=None)
    implement.set_defaults(handler=_implement)

    validate = commands.add_parser("validate", help="validate a candidate in isolated Docker runs")
    validate.add_argument("slug")
    validate.add_argument("--repository", type=Path, default=Path("vendor/click"))
    validate.add_argument("--proposals-dir", type=Path, default=Path("generated_tasks/proposals"))
    validate.add_argument("--drafts-dir", type=Path, default=Path("generated_tasks/drafts"))
    validate.add_argument("--reports-dir", type=Path, default=Path("evaluations"))
    validate.set_defaults(handler=_validate)

    package = commands.add_parser("package", help="create and Harbor-lint a task package")
    package.add_argument("slug")
    package.add_argument("--repository", type=Path, default=Path("vendor/click"))
    package.add_argument("--proposals-dir", type=Path, default=Path("generated_tasks/proposals"))
    package.add_argument("--drafts-dir", type=Path, default=Path("generated_tasks/drafts"))
    package.add_argument("--tasks-dir", type=Path, default=Path("generated_tasks"))
    package.add_argument("--reports-dir", type=Path, default=Path("evaluations"))
    package.set_defaults(handler=_package)

    evaluate = commands.add_parser("evaluate", help="run a Harbor agent evaluation")
    evaluate.add_argument("slug")
    evaluate.add_argument("--agent", required=True)
    evaluate.add_argument("--model", required=True)
    evaluate.add_argument("--tasks-dir", type=Path, default=Path("generated_tasks"))
    evaluate.add_argument("--jobs-dir", type=Path, default=Path("evaluations/harbor-jobs"))
    evaluate.add_argument("--reports-dir", type=Path, default=Path("evaluations"))
    evaluate.set_defaults(handler=_evaluate)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return args.handler(args)
    except (OSError, RuntimeError, ValueError, json.JSONDecodeError) as error:
        print(f"clickforge: error: {error}", file=sys.stderr)
        return 2


def _analyze(args: argparse.Namespace) -> int:
    report = analyze_repository(args.repository)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    report_data = report.to_dict()
    try:
        report_data["repository"] = Path(report.repository).relative_to(
            Path.cwd().resolve()
        ).as_posix()
    except ValueError:
        pass
    args.output.write_text(json.dumps(report_data, indent=2) + "\n", encoding="utf-8")
    print(
        f"Analyzed {report.repository}\n"
        f"Baseline: {report.baseline_sha}\n"
        f"Python files: {report.python_files}; tests: {report.test_files} files / "
        f"{report.test_functions} functions\n"
        f"Source report: {args.output}"
    )
    return 0


def _propose(args: argparse.Namespace) -> int:
    report = analyze_repository(args.repository)
    existing = load_proposals(args.proposals_dir)
    generator = TaskGenerator(GeminiClient(model=args.model))
    proposals = generator.propose(report, args.count, existing)
    for rejection in generator.rejections:
        print(f"Quality gate: {rejection}", file=sys.stderr)
    if not proposals:
        print("Gemini returned no new valid proposals; nothing saved.")
        return 0
    for proposal in proposals:
        path = save_proposal(proposal, args.proposals_dir)
        print(f"{proposal.slug}: {proposal.title} ({proposal.difficulty}) — {path}")
        print(f"Review with: clickforge review {proposal.slug} --approve")
    return 0


def _review(args: argparse.Namespace) -> int:
    proposal = update_review(args.slug, args.proposals_dir, args.approve, args.reason)
    print(f"{proposal.slug}: {proposal.status}")
    return 0


def _implement(args: argparse.Namespace) -> int:
    proposal = _load_proposal(args.slug, args.proposals_dir)
    report = analyze_repository(args.repository)
    if report.baseline_sha != proposal.baseline_sha:
        raise ValueError("proposal baseline does not match the repository checkout")
    patch, tests = TaskGenerator(GeminiClient(model=args.model)).generate_implementation(
        proposal, report
    )
    from clickforge.validation import validate_patch_targets, validate_test_module

    validate_patch_targets(patch)
    validate_test_module(tests)
    draft = args.drafts_dir / args.slug
    if draft.exists() and any(draft.iterdir()):
        raise FileExistsError(f"draft already exists: {draft}")
    draft.mkdir(parents=True, exist_ok=True)
    (draft / "reference.patch").write_text(patch, encoding="utf-8")
    (draft / "test_feature.py").write_text(tests, encoding="utf-8")
    print(f"Draft files saved to {draft}; run clickforge validate {args.slug} before packaging.")
    return 0


def _validate(args: argparse.Namespace) -> int:
    proposal = _load_proposal(args.slug, args.proposals_dir)
    draft = args.drafts_dir / args.slug
    result = validate_reference(
        args.repository,
        proposal,
        (draft / "reference.patch").read_text(encoding="utf-8"),
        (draft / "test_feature.py").read_text(encoding="utf-8"),
    )
    args.reports_dir.mkdir(parents=True, exist_ok=True)
    report_path = args.reports_dir / f"validation-{args.slug}.json"
    report_path.write_text(json.dumps(result.to_dict(), indent=2) + "\n", encoding="utf-8")
    print(f"Validated {args.slug}; baseline red, reference green, regressions green: {report_path}")
    return 0


def _package(args: argparse.Namespace) -> int:
    proposal = _load_proposal(args.slug, args.proposals_dir)
    validation_path = args.reports_dir / f"validation-{args.slug}.json"
    validation = json.loads(validation_path.read_text(encoding="utf-8"))
    if validation.get("passed") is not True or validation.get("baseline_sha") != proposal.baseline_sha:
        raise ValueError("a passing validation report for this exact baseline is required before packaging")
    baseline_sha = _git_revision(args.repository)
    draft = args.drafts_dir / args.slug
    patch = (draft / "reference.patch").read_text(encoding="utf-8")
    tests = (draft / "test_feature.py").read_text(encoding="utf-8")
    expected_hashes = {
        "reference_patch_sha256": content_sha256(patch),
        "feature_tests_sha256": content_sha256(tests),
        "proposal_sha256": proposal_sha256(proposal),
    }
    if any(validation.get(name) != digest for name, digest in expected_hashes.items()):
        raise ValueError("approved task or draft changed after validation; validate it again before packaging")
    task_path = build_harbor_task(
        proposal,
        patch,
        tests,
        baseline_sha,
        args.tasks_dir / args.slug,
    )
    lint = subprocess.run(["harbor", "lint", str(task_path)], check=False)
    if lint.returncode:
        raise RuntimeError(f"Harbor lint rejected the generated task: {task_path}")
    print(f"Harbor task created and linted: {task_path}")
    return 0


def _evaluate(args: argparse.Namespace) -> int:
    report_path = run_harbor_evaluation(
        args.tasks_dir / args.slug,
        args.agent,
        args.model,
        args.jobs_dir,
        args.reports_dir,
    )
    print(f"Harbor run completed; inspect its result files and report: {report_path}")
    return 0


def _load_proposal(slug: str, proposals_dir: Path) -> TaskProposal:
    proposal_path = proposals_dir / f"{slug}.json"
    data = json.loads(proposal_path.read_text(encoding="utf-8"))
    proposal = TaskProposal.from_dict(data)
    if proposal.slug != slug:
        raise ValueError("proposal filename and slug do not match")
    return proposal


def _git_revision(repository: Path) -> str:
    try:
        result = subprocess.run(
            ["git", "-C", str(repository.resolve()), "rev-parse", "HEAD"],
            check=True,
            capture_output=True,
            text=True,
        )
    except (OSError, subprocess.SubprocessError) as error:
        raise RuntimeError(f"cannot read baseline revision: {error}") from error
    return result.stdout.strip()