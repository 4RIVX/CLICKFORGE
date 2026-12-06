import pytest

from clickforge.analyzer import RepositoryReport
from clickforge.generator import GeminiClient, GeminiError, TaskGenerator
from clickforge.models import TaskProposal


class StubClient:
    def __init__(self, *responses):
        self.responses = list(responses)
        self.prompts = []

    def generate_json(self, prompt):
        self.prompts.append(prompt)
        return self.responses.pop(0)


def make_report() -> RepositoryReport:
    return RepositoryReport(
        repository=".",
        baseline_sha="b" * 40,
        python_files=1,
        test_files=1,
        test_functions=1,
        classes=[],
        functions=["src/click/core.py:Command"],
        imports=["click"],
        dependencies=[],
        source_files=["src/click/core.py"],
    )


def make_proposal(status="proposed") -> TaskProposal:
    return TaskProposal(
        slug="safe-feature",
        title="Safe feature",
        summary="Add a useful behavior.",
        difficulty="easy",
        requirements=["Implement the behavior"],
        acceptance_criteria=["The behavior works"],
        edge_cases=["Handle empty input"],
        source_files=["src/click/core.py"],
        baseline_sha="b" * 40,
        status=status,
    )


def test_proposals_are_grounded_deduplicated_and_reviewable() -> None:
    client = StubClient(
        {
            "proposals": [
                {
                    "title": "New feature",
                    "summary": "Add behavior.",
                    "difficulty": "easy",
                    "requirements": ["Implement"],
                    "acceptance_criteria": ["Works"],
                    "edge_cases": ["Empty"],
                    "source_files": ["src/click/core.py", "../../outside.py"],
                }
            ]
        }
    )
    proposals = TaskGenerator(client).propose(make_report(), 1, [])
    assert len(proposals) == 1
    assert proposals[0].slug == "new-feature"
    assert proposals[0].status == "proposed"
    assert proposals[0].source_files == ["src/click/core.py"]
    assert proposals[0].baseline_sha == "b" * 40


def test_implementation_generation_requires_approval_and_separates_test_prompt() -> None:
    unapproved_client = StubClient()
    with pytest.raises(ValueError, match="human-approved"):
        TaskGenerator(unapproved_client).generate_implementation(make_proposal(), make_report())
    assert unapproved_client.prompts == []

    client = StubClient(
        {"patch": "diff --git a/src/click/core.py b/src/click/core.py\n"},
        {"tests": "def test_feature():\n    assert True\n"},
    )
    patch, tests = TaskGenerator(client).generate_implementation(
        make_proposal(status="approved"), make_report()
    )
    assert patch.startswith("diff --git")
    assert "def test_feature" in tests
    assert "patch" not in client.prompts[1].lower()


def test_gemini_client_requires_key_without_network() -> None:
    with pytest.raises(GeminiError, match="GEMINI_API_KEY"):
        GeminiClient(api_key="").generate_json("unused")