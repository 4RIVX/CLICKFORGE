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
            normalized = path.replace("\\", "/")
            if (
                normalized.startswith("/")
                or re.match(r"^[a-zA-Z]:", normalized)
                or ".." in PurePosixPath(normalized).parts
            ):
                raise ValueError(f"unsafe source file path: {path}")

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _string_list(value: Any) -> list[str]:
    if not isinstance(value, list):
        return []
    return [str(item).strip() for item in value if str(item).strip()]


def slugify(value: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-")
    return re.sub(r"-+", "-", slug)