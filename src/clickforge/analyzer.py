from __future__ import annotations

import ast
import subprocess
import tomllib
from dataclasses import asdict, dataclass
from pathlib import Path

IGNORED_DIRECTORIES = {
    ".git",
    ".mypy_cache",
    ".pytest_cache",
    ".ruff_cache",
    ".venv",
    "__pycache__",
    "build",
    "dist",
    "node_modules",
}


@dataclass(slots=True)
class RepositoryReport:
    repository: str
    baseline_sha: str
    python_files: int
    test_files: int
    test_functions: int
    classes: list[str]
    functions: list[str]
    imports: list[str]
    dependencies: list[str]
    source_files: list[str]

    def to_dict(self) -> dict[str, object]:
        return asdict(self)


def analyze_repository(repository: Path) -> RepositoryReport:
    repository = repository.resolve()
    if not repository.is_dir():
        raise ValueError(f"repository directory does not exist: {repository}")

    source_root = repository / "src" if (repository / "src").is_dir() else repository
    source_paths = _python_files(source_root)
    test_root = repository / "tests"
    test_paths = _python_files(test_root) if test_root.is_dir() else []
    python_paths = sorted(set(source_paths + test_paths))
    if not source_paths:
        raise ValueError(f"no Python source files found under {source_root}")

    classes: list[str] = []
    functions: list[str] = []
    imports: set[str] = set()
    source_files: list[str] = []
    test_functions = 0

    for path in python_paths:
        relative = path.relative_to(repository).as_posix()
        if path in source_paths:
            source_files.append(relative)
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=relative)
        except (OSError, SyntaxError) as error:
            raise ValueError(f"cannot analyze {relative}: {error}") from error

        is_test = path.name.startswith("test_") or "tests" in path.relative_to(repository).parts
        for node in ast.walk(tree):
            if isinstance(node, ast.ClassDef):
                qualified_name = f"{relative}:{node.name}"
                if not is_test:
                    classes.append(qualified_name)
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                if node.name.startswith("test_"):
                    test_functions += 1
                elif not is_test:
                    functions.append(f"{relative}:{node.name}")
            elif isinstance(node, ast.Import):
                imports.update(alias.name.split(".", 1)[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                imports.add(node.module.split(".", 1)[0])

    manifest_path = repository / "pyproject.toml"
    if not manifest_path.is_file() and source_root != repository:
        manifest_path = source_root.parent / "pyproject.toml"
    dependencies: list[str] = []
    if manifest_path.is_file():
        try:
            manifest = tomllib.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, tomllib.TOMLDecodeError) as error:
            raise ValueError(f"cannot read {manifest_path}: {error}") from error
        raw_dependencies = manifest.get("project", {}).get("dependencies", [])
        if isinstance(raw_dependencies, list):
            dependencies = [str(item) for item in raw_dependencies]

    try:
        result = subprocess.run(
            ["git", "-C", str(repository), "rev-parse", "HEAD"],
            check=True,
            capture_output=True,
            text=True,
            timeout=10,
        )
        baseline_sha = result.stdout.strip()
    except (OSError, subprocess.SubprocessError):
        baseline_sha = "unknown"

    test_files = len(test_paths)
    return RepositoryReport(
        repository=str(repository),
        baseline_sha=baseline_sha,
        python_files=len(python_paths),
        test_files=test_files,
        test_functions=test_functions,
        classes=sorted(classes),
        functions=sorted(functions),
        imports=sorted(imports),
        dependencies=dependencies,
        source_files=source_files,
    )


def _python_files(directory: Path) -> list[Path]:
    if not directory.is_dir():
        return []
    return sorted(
        path
        for path in directory.rglob("*.py")
        if not any(part in IGNORED_DIRECTORIES for part in path.parts)
    )