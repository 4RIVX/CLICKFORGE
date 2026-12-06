# CLICKFORGE

CLICKFORGE is an AI-assisted platform for proposing, implementing, validating, and evaluating coding tasks against the official Click repository using Harbor. The Click baseline is the `8.5.1` release at commit `cf19179e8e2fd54c601378cec9e0d21bb12b6fb1`; the project requires Python 3.12 or newer and targets Harbor `0.25.0`.

## Current capabilities

- AST-based inventory of Python modules, public and internal symbols, typed signatures, implementation excerpts, test cases, behavior coverage, and the checked-out Git revision.
- Source-to-test mapping that supplies Gemini with concrete baseline code and existing test excerpts before it proposes work.
- Evidence-backed proposals with validated source symbols, test citations, duplicate detection, specificity checks, and explicit rejection reasons.
- Gemini API integration for task proposals and reference patches, with a second, independent request for feature tests.
- A persistent human approval/rejection gate before implementation generation.
- Baseline/feature/regression validation in temporary Docker containers with networking disabled when tests execute.
- Harbor task packaging with a separate verifier, explicit Click source artifact transfer, pinned Python/pytest inputs, and a verifier reward file.
- Harbor-backed agent runs with saved run metadata. CLICKFORGE does not invent or estimate task scores.

The framework is implemented; actual generated task proposals, patches, task packages, and agent scores are produced only when the corresponding API credentials and runtime services are available. No Gemini output or Harbor agent result is checked in as if it had been run.

## Setup

From the repository root, install the project environment and development tools:

```powershell
uv sync
uv run clickforge --help
```

Install Harbor `0.25.0` separately if it is not already available, and start Docker Desktop before validation or evaluation. Gemini requests use a host environment variable; do not put keys in source files or task packages:

```powershell
$env:GEMINI_API_KEY = "your-key"
$env:CLICKFORGE_GEMINI_MODEL = "gemini-2.5-flash"
```

## Workflow

1. Analyze the pinned baseline and save a machine-readable inventory of source implementations, tests, and their symbol-level relationships:

   ```powershell
   uv run clickforge analyze
   ```

2. Ask Gemini for evidence-backed candidate tasks. Each saved proposal includes `metadata.baseline_evidence`; citations must resolve to the pinned source and its mapped tests, and the local quality gate rejects unsupported or duplicate candidates:

   ```powershell
   uv run clickforge propose --count 3
   ```

3. Inspect each proposal file under `generated_tasks/proposals/`, then explicitly approve or reject it:

   ```powershell
   uv run clickforge review <slug> --approve
   uv run clickforge review <another-slug> --reject --reason "Duplicate or not sufficiently testable"
   ```

4. Generate the reference diff and independent feature tests. This command refuses unapproved tasks and stores drafts under `generated_tasks/drafts/<slug>/`:

   ```powershell
   uv run clickforge implement <slug>
   ```

5. Validate the candidate. The feature tests must fail against the untouched baseline, pass against the reference patch, and leave the full Click regression suite green. The copied source is mounted read-only in isolated, network-disabled test containers:

   ```powershell
   uv run clickforge validate <slug>
   ```

6. Package and Harbor-lint the task. Packaging is blocked unless a passing report matches the exact approved proposal, patch, tests, and baseline that were validated:

   ```powershell
   uv run clickforge package <slug>
   ```

7. Run a real Harbor evaluation with an installed agent and its required credentials. Provide the agent and model explicitly; Harbor's output files are the source of truth for scores:

   ```powershell
   uv run clickforge evaluate <slug> --agent <harbor-agent> --model <provider/model>
   ```

Analysis and validation reports are written under `evaluations/`; Harbor job data defaults to `evaluations/harbor-jobs/`. Evaluation reports include the per-trial `result.json` and job-level `metrics.json` contents written by Harbor, alongside command output and status; CLICKFORGE does not infer a score when those artifacts are absent.

## Verification and release checklist

Run the CLICKFORGE unit suite with `uv run pytest`. Run `harbor lint generated_tasks/<slug>` on every packaged task; use Harbor's `task start-env` and evaluation commands to verify the Docker image and oracle before comparing agents. Do not publish agent scores without completed Harbor runs.

For a complete hackathon release, add reviewed generated tasks, their successful validation reports, real Harbor evaluation artifacts, and the final demonstration video/presentation. These external deliverables are intentionally not fabricated by the software scaffold.