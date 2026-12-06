from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from pathlib import PurePosixPath
from typing import Any

_SLUG_PATTERN = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")


@dataclass(slots=True)
class TaskProposal:
    slug: str
    title: str
    summary: str
    difficulty: str
    requirements: list[str]
    acceptance_criteria: list[str]
    edge_cases: list[str]
    source_files: list[str]
    baseline_sha: str
    status: str = "proposed"
    review_reason: str = ""
    metadata: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> TaskProposal:
        proposal = cls(
            slug=str(data.get("slug", "")).strip(),
            title=str(data.get("title", "")).strip(),
            summary=str(data.get("summary", "")).strip(),
            difficulty=str(data.get("difficulty", "")).strip().lower(),
            requirements=_string_list(data.get("requirements")),
            acceptance_criteria=_string_list(data.get("acceptance_criteria")),
            edge_cases=_string_list(data.get("edge_cases")),
            source_files=_string_list(data.get("source_files")),
            baseline_sha=str(data.get("baseline_sha", "")).strip(),
            status=str(data.get("status", "proposed")).strip().lower(),
            review_reason=str(data.get("review_reason", "")).strip(),
            metadata=data.get("metadata", {})
            if isinstance(data.get("metadata", {}), dict)
            else {},
        )
        proposal.validate()
        return proposal

    def validate(self) -> None:
        if not _SLUG_PATTERN.fullmatch(self.slug):
            raise ValueError("slug must contain lowercase letters, digits, and hyphens")
        if not self.title or not self.summary:
            raise ValueError("title and summary are required")
        if self.difficulty not in {"easy", "medium", "hard"}:
            raise ValueError("difficulty must be easy, medium, or hard")
        if self.status not in {"proposed", "approved", "rejected"}:
            raise ValueError("status must be proposed, approved, or rejected")
        for field_name in ("requirements", "acceptance_criteria", "edge_cases"):
            if not getattr(self, field_name):
                raise ValueError(f"{field_name} must contain at least one item")
        for path in self.source_files:
            if not _is_safe_repository_path(path):
                raise ValueError(f"unsafe source file path: {path}")

        evidence = self.metadata.get("baseline_evidence")
        if evidence is not None:
            if not isinstance(evidence, dict):
                raise ValueError("baseline_evidence must be an object")
            required_text = (
                "source_file",
                "relevant_symbol",
                "existing_behaviour",
                "proposed_improvement",
                "existing_test_coverage",
                "identified_gap",
            )
            for name in required_text:
                if not isinstance(evidence.get(name), str) or not evidence[name].strip():
                    raise ValueError(f"baseline_evidence.{name} is required")
            source_file = evidence["source_file"]
            if not _is_safe_repository_path(source_file):
                raise ValueError(f"unsafe evidence source file: {source_file}")
            if source_file not in self.source_files:
                raise ValueError("baseline evidence source file must be listed in source_files")
            test_files = evidence.get("test_files_examined")
            if not isinstance(test_files, list) or not test_files:
                raise ValueError("baseline_evidence.test_files_examined must be a non-empty list")
            for path in test_files:
                if not isinstance(path, str) or not _is_safe_repository_path(path):
                    raise ValueError(f"unsafe evidence test file: {path}")

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _string_list(value: Any) -> list[str]:
    if not isinstance(value, list):
        return []
    return [str(item).strip() for item in value if str(item).strip()]


def _is_safe_repository_path(path: str) -> bool:
    normalized = path.replace("\\", "/")
    return not (
        normalized.startswith("/")
        or re.match(r"^[a-zA-Z]:", normalized)
        or ".." in PurePosixPath(normalized).parts
    ) and normalized.endswith(".py")


def slugify(value: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-")
    return re.sub(r"-+", "-", slug)