from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any

from clickforge.analyzer import RepositoryReport, SourceEvidence, TestEvidence
from clickforge.models import TaskProposal, slugify


class GeminiError(RuntimeError):
    pass


class GeminiClient:
    def __init__(self, api_key: str | None = None, model: str | None = None) -> None:
        self.api_key = api_key or os.environ.get("GEMINI_API_KEY")
        self.model = model or os.environ.get("CLICKFORGE_GEMINI_MODEL", "gemini-2.5-flash")

    def generate_json(self, prompt: str) -> dict[str, Any]:
        if not self.api_key:
            raise GeminiError("GEMINI_API_KEY is required for AI generation")
        endpoint = (
            "https://generativelanguage.googleapis.com/v1beta/models/"
            f"{urllib.parse.quote(self.model, safe='')}:generateContent"
        )
        request = urllib.request.Request(
            endpoint,
            data=json.dumps(
                {
                    "contents": [{"parts": [{"text": prompt}]}],
                    "generationConfig": {"responseMimeType": "application/json"},
                }
            ).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "x-goog-api-key": self.api_key,
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=90) as response:
                payload = json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as error:
            raise GeminiError(f"Gemini request failed with HTTP {error.code}") from error
        except (OSError, TimeoutError, json.JSONDecodeError) as error:
            raise GeminiError(f"Gemini request failed: {error}") from error

        try:
            text = "".join(
                part["text"]
                for part in payload["candidates"][0]["content"]["parts"]
                if isinstance(part.get("text"), str)
            )
            result = json.loads(text)
        except (KeyError, IndexError, TypeError, json.JSONDecodeError) as error:
            raise GeminiError("Gemini returned no valid JSON object") from error
        if not isinstance(result, dict):
            raise GeminiError("Gemini response must be a JSON object")
        return result


class TaskGenerator:
    def __init__(self, client: GeminiClient) -> None:
        self.client = client
        self.rejections: list[str] = []

    def propose(
        self, report: RepositoryReport, count: int, existing: list[TaskProposal]
    ) -> list[TaskProposal]:
        if count < 1 or count > 20:
            raise ValueError("proposal count must be between 1 and 20")
        return _propose_with_evidence(self, report, count, existing)

    def generate_implementation(
        self, proposal: TaskProposal, report: RepositoryReport
    ) -> tuple[str, str]:
        if proposal.status != "approved":
            raise ValueError("only human-approved proposals may be implemented")
        files = _source_context(report, proposal.source_files)
        patch_response = self.client.generate_json(
            "Generate a minimal unified diff implementing the approved task. "
            "The patch must modify only existing paths under src/click/ and must "
            "apply to the exact baseline. Return JSON {\"patch\":\"...\"}. "
            "Do not include Markdown fences.\nApproved task: "
            + json.dumps(proposal.to_dict(), ensure_ascii=False)
            + "\nBaseline source files: "
            + json.dumps(files, ensure_ascii=False)
        )
        patch = patch_response.get("patch")
        if not isinstance(patch, str) or not patch.strip():
            raise GeminiError("Gemini did not return a reference patch")

        # Deliberately do not include the solution patch in this independent test prompt.
        test_response = self.client.generate_json(
            "Write independent pytest tests from the task contract, not from an "
            "implementation. Tests must fail against the unchanged baseline and "
            "pass for any correct implementation. Return JSON "
            "{\"tests\":\"complete Python test module\"}; no Markdown fences.\n"
            "Approved task: "
            + json.dumps(proposal.to_dict(), ensure_ascii=False)
            + "\nRelevant baseline source files: "
            + json.dumps(files, ensure_ascii=False)
        )
        tests = test_response.get("tests")
        if not isinstance(tests, str) or not tests.strip():
            raise GeminiError("Gemini did not return independent feature tests")
        return patch, tests


def _source_context(report: RepositoryReport, selected_paths: list[str]) -> dict[str, str]:
    root = Path(report.repository).resolve()
    result: dict[str, str] = {}
    for relative in selected_paths[:8]:
        path = (root / relative).resolve()
        if root not in path.parents or path.suffix != ".py" or not path.is_file():
            continue
        text = path.read_text(encoding="utf-8")
        result[relative] = text[:12_000]
    return result


def _propose_with_evidence(
    generator: TaskGenerator,
    report: RepositoryReport,
    count: int,
    existing: list[TaskProposal],
) -> list[TaskProposal]:
    context = _proposal_context(report)
    if not context["source_test_evidence"]:
        raise GeminiError("repository analysis found no source symbols with mapped test evidence")

    response = generator.client.generate_json(
        """Propose realistic, user-visible feature enhancements for the pinned Python
repository. Use only the source implementations and existing test cases in the
evidence below. Do not propose behavior already implemented or covered. Explain
the verified current behavior, a specific testable gap, and a measurable
improvement. Do not infer missing behavior from absent evidence; reject that
candidate instead. Avoid duplicate or vague ideas, documentation-only work,
unrelated infrastructure, and features that cannot be tested independently.
Prefer public APIs and achievable scope. Cite only the exact source symbols and
test files provided. Return JSON with this shape:
{"proposals":[{"title":str,"summary":str,"difficulty":"easy|medium|hard",
"requirements":[str],"acceptance_criteria":[str],"edge_cases":[str],
"source_files":[str],"baseline_evidence":{"source_file":str,
"relevant_symbol":str,"existing_behaviour":str,"proposed_improvement":str,
"test_files_examined":[str],"existing_test_coverage":str,
"identified_gap":str}}]}
Every proposal must cite evidence that is directly supported by the excerpts.
Acceptance criteria must describe observable outputs, errors, or state changes.
Return no more than the requested number of proposals; do not generate code.

Requested count: """
        + str(count)
        + "\nExisting proposal titles and gaps (avoid these): "
        + json.dumps(_existing_proposal_summaries(existing), ensure_ascii=False)
        + "\nRepository evidence: "
        + json.dumps(context, ensure_ascii=False)
    )
    raw_proposals = response.get("proposals")
    if not isinstance(raw_proposals, list):
        raise GeminiError("Gemini response is missing a proposals list")

    generator.rejections = []
    results: list[TaskProposal] = []
    for raw in raw_proposals:
        if not isinstance(raw, dict):
            generator.rejections.append("Rejected non-object proposal response.")
            continue
        data = dict(raw)
        title = str(data.get("title", "")).strip()
        slug = slugify(title)
        evidence = data.pop("baseline_evidence", None)
        metadata = data.get("metadata")
        if not isinstance(metadata, dict):
            metadata = {}
        if evidence is not None:
            metadata["baseline_evidence"] = evidence
        data["metadata"] = metadata
        data["slug"] = slug
        data["baseline_sha"] = report.baseline_sha

        requested_paths = data.get("source_files")
        if not isinstance(requested_paths, list) or not all(
            isinstance(path, str) for path in requested_paths
        ):
            generator.rejections.append(f"{slug or '<untitled>'}: source_files must be a list of repository paths")
            continue
        data["source_files"] = requested_paths
        try:
            proposal = TaskProposal.from_dict(data)
        except ValueError as error:
            generator.rejections.append(f"{slug or '<untitled>'}: {error}")
            continue

        errors = _proposal_quality_errors(proposal, report, [*existing, *results])
        if errors:
            generator.rejections.append(f"{proposal.slug}: " + "; ".join(errors))
            continue
        results.append(proposal)
        if len(results) >= count:
            break
    return results


def _proposal_context(report: RepositoryReport) -> dict[str, Any]:
    tests_by_file: dict[str, list[TestEvidence]] = {}
    for test in report.test_evidence:
        tests_by_file.setdefault(test.test_file, []).append(test)

    grouped_sources: dict[str, list[SourceEvidence]] = {}
    for source in report.source_evidence:
        key = f"{source.source_file}:{source.relevant_symbol}"
        if report.source_test_map.get(key):
            grouped_sources.setdefault(source.source_file, []).append(source)

    bundles: list[dict[str, Any]] = []
    for source_file, sources in sorted(grouped_sources.items()):
        ordered_sources = sorted(sources, key=lambda source: (not source.is_public, source.kind != "method", source.relevant_symbol))
        for source in ordered_sources:
            key = f"{source.source_file}:{source.relevant_symbol}"
            mapped_files = report.source_test_map.get(key, [])
            matching_tests = [
                test
                for test_file in mapped_files
                for test in tests_by_file.get(test_file, [])
                if _test_matches_source(test, source)
            ][:2]
            if not matching_tests:
                continue
            bundle = {
                "source_file": source.source_file,
                "relevant_symbol": source.relevant_symbol,
                "kind": source.kind,
                "public_api": source.is_public,
                "signature": source.signature,
                "documented_behavior": source.existing_behaviour,
                "implementation_excerpt": source.implementation_excerpt[:1_800],
                "tests_examined": [
                    {
                        "test_file": test.test_file,
                        "test_case": test.test_case,
                        "existing_test_coverage": test.existing_test_coverage[:900],
                    }
                    for test in matching_tests
                ],
            }
            candidate = {"baseline_sha": report.baseline_sha, "source_test_evidence": [*bundles, bundle]}
            if len(json.dumps(candidate, ensure_ascii=False)) > 48_000:
                return {"baseline_sha": report.baseline_sha, "source_test_evidence": bundles}
            bundles.append(bundle)
    return {"baseline_sha": report.baseline_sha, "source_test_evidence": bundles}


def _test_matches_source(test: TestEvidence, source: SourceEvidence) -> bool:
    components = source.relevant_symbol.split(".")
    symbols = {re.sub(r"[^a-z0-9]", "", name.lower()) for name in test.referenced_symbols}
    test_case = re.sub(r"[^a-z0-9]", "", test.test_case.lower())
    name = re.sub(r"[^a-z0-9]", "", components[-1].lower())
    if source.kind == "method" and len(components) > 1:
        owner = re.sub(r"[^a-z0-9]", "", components[-2].lower())
        return (owner in symbols or owner in test_case) and (
            name in symbols or name in test_case or owner in test_case
        )
    return name in symbols or name in test_case


def _proposal_quality_errors(
    proposal: TaskProposal,
    report: RepositoryReport,
    existing: list[TaskProposal],
) -> list[str]:
    errors: list[str] = []
    evidence = proposal.metadata.get("baseline_evidence")
    if not isinstance(evidence, dict):
        return ["missing baseline_evidence"]

    source_file = evidence.get("source_file")
    symbol = evidence.get("relevant_symbol")
    source_key = f"{source_file}:{symbol}"
    source_items = {
        f"{item.source_file}:{item.relevant_symbol}": item for item in report.source_evidence
    }
    if source_file not in report.source_files or source_key not in source_items:
        errors.append("source evidence does not identify a symbol in the pinned repository")
    elif not _repository_file_exists(report, source_file):
        errors.append("source evidence file does not exist in the pinned repository")
    if source_file not in proposal.source_files:
        errors.append("source_files must include the evidence source file")
    if any(path not in report.source_files for path in proposal.source_files):
        errors.append("source_files cites a file absent from the pinned source tree")

    test_files = evidence.get("test_files_examined")
    if not isinstance(test_files, list) or not test_files:
        errors.append("test_files_examined must cite at least one existing test file")
        test_files = []
    known_tests = set(report.test_source_files)
    if any(not isinstance(path, str) or path not in known_tests for path in test_files):
        errors.append("test evidence cites a file absent from the pinned test suite")
    elif any(not _repository_file_exists(report, path) for path in test_files):
        errors.append("test evidence file does not exist in the pinned repository")
    if source_key in report.source_test_map and not set(test_files).intersection(
        report.source_test_map[source_key]
    ):
        errors.append("test evidence is not mapped to the cited source symbol")
    elif source_key not in report.source_test_map:
        errors.append("cited source symbol has no mapped existing test coverage")
    if source_key in report.source_test_map:
        cited_cases = {
            test.test_case.rsplit(".", 1)[-1]
            for test in report.test_evidence
            if test.test_file in test_files
        }
        coverage_text = str(evidence.get("existing_test_coverage", "")).lower()
        if not any(case.lower() in coverage_text for case in cited_cases):
            errors.append("existing_test_coverage must identify a cited test case")

    for field in ("existing_behaviour", "proposed_improvement", "existing_test_coverage", "identified_gap"):
        value = evidence.get(field)
        if not isinstance(value, str) or len(value.strip()) < 24:
            errors.append(f"baseline_evidence.{field} is missing or too vague")

    if len(proposal.summary) < 30:
        errors.append("summary does not explain a concrete user-visible improvement")
    if any(len(item) < 12 for item in proposal.requirements):
        errors.append("requirements must be specific and actionable")
    if not proposal.acceptance_criteria or any(
        len(item) < 24 or _is_vague_criterion(item) for item in proposal.acceptance_criteria
    ):
        errors.append("acceptance criteria must be concrete and observable")
    if any(len(item) < 10 for item in proposal.edge_cases):
        errors.append("edge cases must describe meaningful boundary or error behavior")

    for previous in existing:
        if _is_duplicate(proposal, previous):
            errors.append(f"duplicates existing proposal {previous.slug}")
            break
    return errors


def _repository_file_exists(report: RepositoryReport, relative: str) -> bool:
    root = Path(report.repository).resolve()
    path = (root / relative).resolve()
    return root in path.parents and path.is_file()


def _is_vague_criterion(value: str) -> bool:
    normalized = re.sub(r"[^a-z0-9]+", " ", value.lower()).strip()
    observable = re.search(
        r"\b(return|raise|output|display|emit|preserve|produce|accept|reject|include|exclude|"
        r"format|exit|save|create|contain|match|equal|report|set|remain|appear)\w*\b",
        normalized,
    )
    return normalized in {
        "works",
        "works correctly",
        "works as expected",
        "the behavior is observable",
    } or observable is None


def _is_duplicate(candidate: TaskProposal, previous: TaskProposal) -> bool:
    if candidate.slug == previous.slug:
        return True
    if SequenceMatcher(None, _normalize(candidate.title), _normalize(previous.title)).ratio() >= 0.88:
        return True
    candidate_evidence = candidate.metadata.get("baseline_evidence", {})
    previous_evidence = previous.metadata.get("baseline_evidence", {})
    candidate_gap = candidate_evidence.get("identified_gap", "") if isinstance(candidate_evidence, dict) else ""
    previous_gap = previous_evidence.get("identified_gap", "") if isinstance(previous_evidence, dict) else ""
    return bool(
        candidate_gap
        and previous_gap
        and SequenceMatcher(None, _normalize(candidate_gap), _normalize(previous_gap)).ratio() >= 0.88
    )


def _normalize(value: str) -> str:
    return " ".join(re.findall(r"[a-z0-9]+", value.lower()))


def _existing_proposal_summaries(existing: list[TaskProposal]) -> list[dict[str, str]]:
    summaries = []
    for proposal in existing:
        evidence = proposal.metadata.get("baseline_evidence", {})
        gap = evidence.get("identified_gap", "") if isinstance(evidence, dict) else ""
        summaries.append({"title": proposal.title, "identified_gap": gap})
    return summaries