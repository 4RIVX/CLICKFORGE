import pytest

from clickforge.models import TaskProposal, slugify
from clickforge.pipeline import load_proposals, save_proposal, update_review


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
        baseline_sha="a" * 40,
    )


def test_proposal_persistence_requires_explicit_review(tmp_path) -> None:
    path = save_proposal(make_proposal(), tmp_path)
    loaded = load_proposals(tmp_path)
    assert path.name == "sample-feature.json"
    assert len(loaded) == 1
    assert loaded[0].status == "proposed"

    approved = update_review("sample-feature", tmp_path, approved=True, reason="Reviewed")
    assert approved.status == "approved"
    assert approved.review_reason == "Reviewed"
    assert load_proposals(tmp_path)[0].status == "approved"


def test_proposal_rejects_unsafe_paths_and_invalid_slugs() -> None:
    proposal = make_proposal()
    proposal.source_files = ["src/click/../../outside.py"]
    with pytest.raises(ValueError, match="unsafe source"):
        proposal.validate()

    proposal.source_files = ["src/click/core.py"]
    proposal.slug = "../outside"
    with pytest.raises(ValueError, match="slug"):
        proposal.validate()


def test_slugify_is_stable() -> None:
    assert slugify("  Shell Completion: Better UX! ") == "shell-completion-better-ux"