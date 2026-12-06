from pathlib import Path

from clickforge.analyzer import analyze_repository


def test_analyzer_counts_source_and_tests_and_skips_caches(tmp_path: Path) -> None:
    (tmp_path / "src" / "sample").mkdir(parents=True)
    (tmp_path / "tests").mkdir()
    (tmp_path / "src" / "sample" / "module.py").write_text(
        "import json\n\nclass Thing:\n    pass\n\ndef build():\n    return json.dumps({})\n",
        encoding="utf-8",
    )
    (tmp_path / "tests" / "test_module.py").write_text(
        "def test_one():\n    assert True\n\nclass TestGroup:\n    def test_two(self):\n        assert True\n",
        encoding="utf-8",
    )
    (tmp_path / "src" / "sample" / "__pycache__").mkdir()
    (tmp_path / "src" / "sample" / "__pycache__" / "ignored.py").write_text(
        "syntax error !", encoding="utf-8"
    )
    (tmp_path / "pyproject.toml").write_text(
        '[project]\ndependencies = ["example>=1"]\n', encoding="utf-8"
    )

    report = analyze_repository(tmp_path)

    assert report.python_files == 2
    assert report.test_files == 1
    assert report.test_functions == 2
    assert report.classes == ["src/sample/module.py:Thing"]
    assert report.functions == ["src/sample/module.py:build"]
    assert report.imports == ["json"]
    assert report.dependencies == ["example>=1"]
    assert report.baseline_sha == "unknown"


def test_analyzer_rejects_invalid_python(tmp_path: Path) -> None:
    source = tmp_path / "bad.py"
    source.write_text("def broken(:\n", encoding="utf-8")

    try:
        analyze_repository(tmp_path)
    except ValueError as error:
        assert "cannot analyze" in str(error)
    else:
        raise AssertionError("invalid Python should fail analysis")