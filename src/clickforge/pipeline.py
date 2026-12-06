from __future__ import annotations

import json
from pathlib import Path

from clickforge.models import TaskProposal


def load_proposals(proposals_dir: Path) -> list[TaskProposal]:
    if not proposals_dir.exists():
        return []
    proposals = []
    for path in sorted(proposals_dir.glob("*.json")):
        data = json.loads(path.read_text(encoding="utf-8"))
        proposal = TaskProposal.from_dict(data)
        if proposal.slug != path.stem:
            raise ValueError(f"proposal filename does not match slug: {path}")
        proposals.append(proposal)
    return proposals


def save_proposal(proposal: TaskProposal, proposals_dir: Path) -> Path:
    proposal.validate()
    proposals_dir.mkdir(parents=True, exist_ok=True)
    path = proposals_dir / f"{proposal.slug}.json"
    if path.exists():
        raise FileExistsError(f"proposal already exists: {path}")
    path.write_text(
        json.dumps(proposal.to_dict(), ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return path


def update_review(
    slug: str, proposals_dir: Path, approved: bool, reason: str = ""
) -> TaskProposal:
    path = proposals_dir / f"{slug}.json"
    if not path.is_file():
        raise FileNotFoundError(f"proposal not found: {path}")
    proposal = TaskProposal.from_dict(json.loads(path.read_text(encoding="utf-8")))
    proposal.status = "approved" if approved else "rejected"
    proposal.review_reason = reason.strip()
    path.write_text(
        json.dumps(proposal.to_dict(), ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return proposal