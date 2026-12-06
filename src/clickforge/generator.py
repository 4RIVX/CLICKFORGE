from __future__ import annotations

import json
import os
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

from clickforge.analyzer import RepositoryReport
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

    def propose(
        self, report: RepositoryReport, count: int, existing: list[TaskProposal]
    ) -> list[TaskProposal]:
        if count < 1 or count > 20:
            raise ValueError("proposal count must be between 1 and 20")
        existing_titles = [item.title for item in existing]
        response = self.client.generate_json(
            """You are proposing realistic, verifiable feature-development tasks for an
open-source Python project. Use only repository evidence below. Do not claim a
feature is missing unless the evidence proves it; describe each idea as a
candidate for human review. Avoid duplicates. Return JSON exactly as
{\"proposals\":[{\"title\":str,\"summary\":str,\"difficulty\":\"easy|medium|hard\",
\"requirements\":[str],\"acceptance_criteria\":[str],\"edge_cases\":[str],
\"source_files\":[str]}]}. Acceptance criteria must be observable and testable.
Only cite paths present in source_files. Do not generate code.

Requested count: """
            + str(count)
            + "\nExisting proposal titles: "
            + json.dumps(existing_titles)
            + "\nRepository report: "
            + json.dumps(report.to_dict(), ensure_ascii=False)
        )
        raw_proposals = response.get("proposals")
        if not isinstance(raw_proposals, list):
            raise GeminiError("Gemini response is missing a proposals list")
        known_paths = set(report.source_files)
        results: list[TaskProposal] = []
        existing_slugs = {item.slug for item in existing}
        for raw in raw_proposals:
            if not isinstance(raw, dict):
                continue
            data = dict(raw)
            data["slug"] = slugify(str(data.get("title", "")))
            data["baseline_sha"] = report.baseline_sha
            requested_paths = data.get("source_files", [])
            data["source_files"] = (
                [path for path in requested_paths if path in known_paths]
                if isinstance(requested_paths, list)
                else []
            )
            try:
                proposal = TaskProposal.from_dict(data)
            except ValueError:
                continue
            if proposal.slug in existing_slugs:
                continue
            results.append(proposal)
            existing_slugs.add(proposal.slug)
            if len(results) >= count:
                break
        return results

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