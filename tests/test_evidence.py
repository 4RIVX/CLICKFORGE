from pathlib import Path

import pytest

from clickforge.analyzer import analyze_repository
from clickforge.models import TaskProposal


def make_repository(root: Path) -> Path:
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
        '        return value.strip()\n'
        '\n'
        'def normalize(value: str) -> str:\n'
        '    return value.strip().lower()\n',
        encoding="utf-8",
    )
    tests.write_text(
        "from click.core import Command, normalize\n"
        "\n"
        "def test_command_invoke_strips_value():\n"
        "    assert Command().invoke(' value ') == 'value'\n"
        "\n"
        "def test_normalize_lowercases_value():\n"
        "    assert normalize(' VALUE ') == 'value'\n",
        encoding="utf-8",
    )
    return root


def test_analyzer_extracts_source_signatures_bodies_tests_and_mapping(tmp_path: Path) -> None:
    report = analyze_repository(make_repository(tmp_path))

    source = next(
        item
        for item in report.source_evidence
        if item.relevant_symbol == "Command.invoke"
    )
    assert source.source_file == "src/click/core.py"
    assert "value: str" in source.signature
    assert "-> str" in source.signature
    assert "return value.strip()" in source.implementation_excerpt
    assert source.existing_behaviour == "Return the normalized value."

    test = next(
        item
        for item in report.test_evidence
        if item.test_case == "test_command_invoke_strips_value"
    )
    assert "assert Command().invoke" in test.existing_test_coverage
    assert "tests/test_core.py" in report.source_test_map[
        "src/click/core.py:Command.invoke"
    ]


def test_source_test_mapping_handles_class_names_in_test_cases(tmp_path: Path) -> None:
    source = tmp_path / "src" / "click" / "core.py"
    tests = tmp_path / "tests" / "test_core.py"
    source.parent.mkdir(parents=True)
    tests.parent.mkdir(parents=True)
    source.write_text(
        "class Command:\n"
        "    def invoke(self, value):\n"
        "        return value\n",
        encoding="utf-8",
    )
    tests.write_text(
        "def test_command_behavior():\n"
        "    assert True\n",
        encoding="utf-8",
    )

    report = analyze_repository(tmp_path)

    assert report.source_test_map["src/click/core.py:Command"] == ["tests/test_core.py"]
    assert report.source_test_map["src/click/core.py:Command.invoke"] == [
        "tests/test_core.py"
    ]


def test_pinned_click_symbols_map_to_their_actual_test_files() -> None:
    repository = Path(__file__).parents[1] / "vendor" / "click"
    if not repository.is_dir():
        pytest.skip("pinned Click submodule is not initialized")

    report = analyze_repository(repository)

    assert "tests/test_termui.py" in report.source_test_map[
        "src/click/_termui_impl.py:ProgressBar"
    ]
    assert "tests/test_info_dict.py" in report.source_test_map[
        "src/click/types.py:Choice.to_info_dict"
    ]


def test_proposal_evidence_metadata_requires_complete_safe_citations() -> None:
    proposal = TaskProposal(
        slug="sample-feature",
        title="Sample feature",
        summary="Implement a focused sample behavior.",
        difficulty="medium",
        requirements=["Add the behavior"],
        acceptance_criteria=["The behavior is observable"],
        edge_cases=["Handle empty values"],
        source_files=["src/click/core.py"],
        baseline_sha="a" * 40,
        metadata={
            "baseline_evidence": {
                "source_file": "src/click/core.py",
                "relevant_symbol": "Command.invoke",
                "existing_behaviour": "The command strips surrounding whitespace.",
                "proposed_improvement": "Preserve the user's selected normalization mode.",
                "test_files_examined": ["tests/test_core.py"],
                "existing_test_coverage": "Tests assert that whitespace is stripped.",
                "identified_gap": "No test covers configurable normalization behavior.",
            }
        },
    )
    proposal.validate()

    proposal.metadata["baseline_evidence"]["test_files_examined"] = [
        "../outside.py"
    ]
    with pytest.raises(ValueError, match="unsafe evidence test file"):
        proposal.validate()