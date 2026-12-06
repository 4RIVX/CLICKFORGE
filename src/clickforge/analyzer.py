from __future__ import annotations

import ast
import re
import subprocess
import tomllib
from dataclasses import asdict, dataclass, field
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
class SourceEvidence:
    source_file: str
    relevant_symbol: str
    kind: str
    signature: str
    existing_behaviour: str
    implementation_excerpt: str
    is_public: bool


@dataclass(slots=True)
class TestEvidence:
    test_file: str
    test_case: str
    existing_test_coverage: str
    referenced_symbols: list[str]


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
    test_source_files: list[str] = field(default_factory=list)
    source_evidence: list[SourceEvidence] = field(default_factory=list)
    test_evidence: list[TestEvidence] = field(default_factory=list)
    source_test_map: dict[str, list[str]] = field(default_factory=dict)

    def to_dict(self) -> dict[str, object]:
        return asdict(self)


def analyze_repository(repository: Path) -> RepositoryReport:
    repository = repository.resolve()
    if not repository.is_dir():
        raise ValueError(f"repository directory does not exist: {repository}")

    source_root = repository / "src" if (repository / "src").is_dir() else repository
    test_root = repository / "tests"
    test_paths = _python_files(test_root) if test_root.is_dir() else []
    test_path_set = set(test_paths)
    source_paths = [path for path in _python_files(source_root) if path not in test_path_set]
    python_paths = sorted(set(source_paths + test_paths))
    if not source_paths:
        raise ValueError(f"no Python source files found under {source_root}")

    classes: list[str] = []
    functions: list[str] = []
    imports: set[str] = set()
    source_files: list[str] = []
    test_functions = 0
    source_evidence: list[SourceEvidence] = []
    test_evidence: list[TestEvidence] = []

    for path in python_paths:
        relative = path.relative_to(repository).as_posix()
        if path in source_paths:
            source_files.append(relative)
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=relative)
        except (OSError, SyntaxError) as error:
            raise ValueError(f"cannot analyze {relative}: {error}") from error

        is_test = path in test_path_set
        source_text = path.read_text(encoding="utf-8")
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

        if is_test:
            test_evidence.extend(_extract_test_evidence(tree, source_text, relative))
        else:
            source_evidence.extend(_extract_source_evidence(tree, source_text, relative))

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
    source_test_map = _map_source_to_tests(source_evidence, test_evidence)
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
        test_source_files=[path.relative_to(repository).as_posix() for path in test_paths],
        source_evidence=source_evidence,
        test_evidence=test_evidence,
        source_test_map=source_test_map,
    )


def _extract_source_evidence(
    tree: ast.Module, source: str, relative: str
) -> list[SourceEvidence]:
    evidence: list[SourceEvidence] = []

    def add_definition(node: ast.FunctionDef | ast.AsyncFunctionDef, parents: list[str]) -> None:
        symbol = ".".join([*parents, node.name])
        excerpt = _source_excerpt(source, node, 3_000)
        docstring = ast.get_docstring(node)
        evidence.append(
            SourceEvidence(
                source_file=relative,
                relevant_symbol=symbol,
                kind="method" if parents else "function",
                signature=_function_signature(node),
                existing_behaviour=(docstring or "Implementation details are shown in the excerpt.")[:600],
                implementation_excerpt=excerpt,
                is_public=not node.name.startswith("_"),
            )
        )

    def add_class(node: ast.ClassDef, parents: list[str]) -> None:
        symbol = ".".join([*parents, node.name])
        evidence.append(
            SourceEvidence(
                source_file=relative,
                relevant_symbol=symbol,
                kind="class",
                signature=_class_signature(node),
                existing_behaviour=(
                    ast.get_docstring(node) or "Class implementation is shown in the excerpt."
                )[:600],
                implementation_excerpt=_source_excerpt(source, node, 4_000),
                is_public=not node.name.startswith("_"),
            )
        )
        class_path = [*parents, node.name]
        for member in node.body:
            if isinstance(member, (ast.FunctionDef, ast.AsyncFunctionDef)):
                add_definition(member, class_path)
            elif isinstance(member, ast.ClassDef):
                add_class(member, class_path)

    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            add_definition(node, [])
        elif isinstance(node, ast.ClassDef):
            add_class(node, [])

    return evidence


def _extract_test_evidence(tree: ast.Module, source: str, relative: str) -> list[TestEvidence]:
    evidence: list[TestEvidence] = []

    class TestVisitor(ast.NodeVisitor):
        def __init__(self) -> None:
            self.classes: list[str] = []

        def visit_ClassDef(self, node: ast.ClassDef) -> None:
            self.classes.append(node.name)
            self.generic_visit(node)
            self.classes.pop()

        def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
            self._add_test(node)
            self.generic_visit(node)

        def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
            self._add_test(node)
            self.generic_visit(node)

        def _add_test(self, node: ast.FunctionDef | ast.AsyncFunctionDef) -> None:
            if not node.name.startswith("test_"):
                return
            names = _referenced_names(node)
            test_case = ".".join([*self.classes, node.name])
            evidence.append(
                TestEvidence(
                    test_file=relative,
                    test_case=test_case,
                    existing_test_coverage=_source_excerpt(source, node, 1_800),
                    referenced_symbols=sorted(names),
                )
            )

    TestVisitor().visit(tree)
    return evidence


def _function_signature(node: ast.FunctionDef | ast.AsyncFunctionDef) -> str:
    definition_type = ast.AsyncFunctionDef if isinstance(node, ast.AsyncFunctionDef) else ast.FunctionDef
    definition = definition_type(
        name=node.name,
        args=node.args,
        body=[ast.Pass()],
        decorator_list=[],
        returns=node.returns,
        type_comment=node.type_comment,
        type_params=getattr(node, "type_params", []),
    )
    ast.fix_missing_locations(definition)
    return ast.unparse(definition).splitlines()[0]


def _class_signature(node: ast.ClassDef) -> str:
    definition = ast.ClassDef(
        name=node.name,
        bases=node.bases,
        keywords=node.keywords,
        body=[ast.Pass()],
        decorator_list=[],
        type_params=getattr(node, "type_params", []),
    )
    ast.fix_missing_locations(definition)
    return ast.unparse(definition).splitlines()[0]


def _source_excerpt(source: str, node: ast.AST, limit: int) -> str:
    excerpt = ast.get_source_segment(source, node) or ast.unparse(node)
    if len(excerpt) > limit:
        excerpt = excerpt[:limit].rstrip() + "\n# … excerpt truncated"
    return excerpt


def _map_source_to_tests(
    source_evidence: list[SourceEvidence], test_evidence: list[TestEvidence]
) -> dict[str, list[str]]:
    mapping: dict[str, list[str]] = {}
    for source in source_evidence:
        files = {
            test.test_file
            for test in test_evidence
            if _test_covers_source(test, source)
        }
        if files:
            mapping[f"{source.source_file}:{source.relevant_symbol}"] = sorted(files)
    return mapping


def _referenced_names(node: ast.AST) -> list[str]:
    names = {
        child.id
        for child in ast.walk(node)
        if isinstance(child, ast.Name)
    }
    names.update(
        child.attr
        for child in ast.walk(node)
        if isinstance(child, ast.Attribute)
    )
    return sorted(names)


def _test_covers_source(test: TestEvidence, source: SourceEvidence) -> bool:
    components = source.relevant_symbol.split(".")
    symbol = _normalize_identifier(components[-1])
    names = {_normalize_identifier(name) for name in test.referenced_symbols}
    case = _normalize_identifier(test.test_case)
    if source.kind == "method" and len(components) > 1:
        owner = _normalize_identifier(components[-2])
        owner_mentioned = owner in names or owner in case
        method_mentioned = symbol in names or symbol in case or owner in case
        return owner_mentioned and method_mentioned
    return symbol in names or symbol in case


def _normalize_identifier(value: str) -> str:
    return re.sub(r"[^a-z0-9]", "", value.lower())


def _python_files(directory: Path) -> list[Path]:
    if not directory.is_dir():
        return []
    return sorted(
        path
        for path in directory.rglob("*.py")
        if not any(part in IGNORED_DIRECTORIES for part in path.parts)
    )