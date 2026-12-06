from pathlib import Path

import pytest

from clickforge.analyzer import RepositoryReport, analyze_repository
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


def make_repository(root: Path) -> RepositoryReport:
    source = root / "src" / "click" / "core.py"
    tests = root / "tests" / "test_core.py"
    source.parent.mkdir(parents=True)
    tests.parent.mkdir(parents=True)
    source.write_text(
        'class Command:\n'
        '    """Represent a command."""\n'
        '\n'
        '    def invoke(self, value: str) -> str:\n'
        '        """Return the normalized value."""\n'
        '        return value.strip()\n',
        encoding="utf-8",
    )
    tests.write_text(
        "from click.core import Command\n\n"
        "def test_command_invoke_strips_value():\n"
        "    assert Command().invoke(' value ') == 'value'\n",
        encoding="utf-8",
    )
    return analyze_repository(root)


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


def make_candidate(title="Whitespace preservation mode"):
    return {
        "title": title,
        "summary": "Add a selectable mode that preserves user input when invoking commands.",
        "difficulty": "medium",
        "requirements": ["Allow callers to select an input-preservation mode."],
        "acceptance_criteria": [
            "Invoking the command in preservation mode returns the supplied value unchanged."
        ],
        "edge_cases": ["An empty input remains empty in preservation mode."],
        "source_files": ["src/click/core.py"],
        "baseline_evidence": {
            "source_file": "src/click/core.py",
            "relevant_symbol": "Command.invoke",
            "existing_behaviour": "Command.invoke currently strips leading and trailing whitespace.",
            "proposed_improvement": "Allow callers to select a mode that preserves whitespace.",
            "test_files_examined": ["tests/test_core.py"],
            "existing_test_coverage": (
                "test_command_invoke_strips_value asserts invocation strips surrounding whitespace."
            ),
            "identified_gap": "No current test defines or checks a preservation mode for input whitespace.",
        },
    }


def test_proposals_require_real_source_and_test_evidence(tmp_path: Path) -> None:
    report = make_repository(tmp_path)
    client = StubClient(
        {
            "proposals": [make_candidate()]
        }
    )
    generator = TaskGenerator(client)
    proposals = generator.propose(report, 1, [])
    assert len(proposals) == 1
    assert proposals[0].slug == "whitespace-preservation-mode"
    assert proposals[0].status == "proposed"
    assert proposals[0].metadata["baseline_evidence"]["source_file"] == "src/click/core.py"
    assert proposals[0].baseline_sha == report.baseline_sha
    assert "return value.strip()" in client.prompts[0]
    assert "test_command_invoke_strips_value" in client.prompts[0]
    assert not generator.rejections


def test_duplicate_and_invalid_evidence_proposals_are_rejected(tmp_path: Path) -> None:
    report = make_repository(tmp_path)
    invalid = make_candidate("Invalid evidence candidate")
    invalid["baseline_evidence"]["test_files_examined"] = ["tests/not_real.py"]
    duplicate = make_candidate("Whitespace preservation mode")
    client = StubClient({"proposals": [make_candidate(), duplicate, invalid]})
    generator = TaskGenerator(client)

    proposals = generator.propose(report, 3, [])

    assert len(proposals) == 1
    assert any("duplicates existing proposal whitespace-preservation-mode" in item for item in generator.rejections)
    assert any("absent from the pinned test suite" in item for item in generator.rejections)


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