# SWE-smith Evaluation Process Guide

This guide explains the complete code flow for evaluating model-generated patches in SWE-smith, including test script construction, execution, parsing, and validation.

---

## Table of Contents

1. [Overview](#overview)
2. [Entry Point: main()](#1-entry-point-main)
3. [Per-Instance Evaluation: run_evaluation()](#2-per-instance-evaluation-run_evaluation)
4. [Docker Container Setup: run_patch_in_container()](#3-docker-container-setup-run_patch_in_container)
5. [Test Command Construction: get_test_cmd()](#4-test-command-construction-get_test_cmd)
6. [Test Output Parsing & Validation](#5-test-output-parsing--validation)
7. [Final Report Generation](#6-final-report-generation)
8. [Architecture Diagram](#architecture-diagram)

---

## Overview

The evaluation process validates whether a model-generated patch correctly resolves a bug by:

1. **Setting up** a Docker environment for the repository
2. **Applying** the model's generated patch
3. **Running** the repository's test suite
4. **Parsing** test results
5. **Determining** if the patch successfully resolves the issue

**Key Files:**
- `swesmith/harness/eval.py` - Main evaluation orchestration
- `swesmith/harness/utils.py` - Docker container setup and test execution
- `swesmith/harness/grading.py` - Test result parsing and validation
- `swesmith/profiles/base.py` - Base repository profile
- `swesmith/profiles/*.py` - Language-specific implementations

---

## 1. Entry Point: main()

**File:** `swesmith/harness/eval.py:97-106`

```python
main(run_id, workers, predictions_path, dataset_path, f2p_only, instance_ids, report_only, redo_existing)
```

### Key Steps

1. **Load Dataset**
   ```python
   # From HuggingFace or local JSON/JSONL
   if dataset_name.startswith("princeton-nlp/") or dataset_name.startswith("SWE-bench/"):
       dataset = load_dataset(dataset_name, split=split)
   else:
       dataset = load_from_disk(dataset_path)
   ```

2. **Load Predictions**
   ```python
   predictions = get_predictions(predictions_path, dataset)
   # Format: {instance_id: {"instance_id": ..., "model_patch": "...", ...}}
   ```

3. **Filter Instances**
   ```python
   # Support wildcards: "repo__owner__abc12345.*" matches all instances
   filtered = {k: v for k, v in predictions.items()
               if matches_instance_filter(k, instance_ids)}
   ```

4. **Skip Completed Evaluations**
   ```python
   if not redo_existing:
       payloads = [p for p in payloads
                   if not (log_dir / run_id / instance_id / "report.json").exists()]
   ```

5. **Parallel Execution**
   ```python
   run_threadpool(run_evaluation, payloads, max_workers=workers)
   ```

---

## 2. Per-Instance Evaluation: run_evaluation()

**File:** `swesmith/harness/eval.py:37-94`

```python
run_evaluation(pred, instance, run_id, f2p_only, is_gold)
```

### Workflow

```python
def run_evaluation(pred, instance, run_id, f2p_only=False, is_gold=False):
    # 1. Get repository profile (language-specific)
    rp = registry.get_from_inst(instance)

    # 2. Run tests in Docker container
    logger, timed_out = run_patch_in_container(
        instance=instance,
        run_id=run_id,
        log_dir=RUN_EVALUATION_LOG_DIR,
        timeout=rp.timeout,  # Default: 90 seconds
        patch=pred[KEY_PREDICTION],
        commit=instance[KEY_INSTANCE_ID],
        f2p_only=f2p_only,
        is_gold=is_gold
    )

    # 3. Generate evaluation report
    report = get_eval_report(
        pred,
        instance,
        log_dir / run_id / instance_id / "test_output.txt",
        f2p_only
    )

    # 4. Save report
    json.dump(report, open(log_dir / run_id / instance_id / "report.json", "w"))

    return {"status": "completed", "resolved": report.get("resolved", False)}
```

---

## 3. Docker Container Setup: run_patch_in_container()

**File:** `swesmith/harness/utils.py:96-252`

This is the core function that constructs and executes the test script.

### 3.1 Container Initialization

**Lines: 119-148**

```python
# Get repository profile
rp = registry.get_from_inst(instance)

# Pull Docker image
rp.pull_image()  # e.g., "jyangballin/swesmith.x86_64.owner__repo.abc12345"

# Create container
container = client.containers.create(
    image=rp.image_name,
    name=f"swesmith.eval.{run_id}.{instance_id}",
    user=DOCKER_USER,
    detach=True,
    command="tail -f /dev/null",  # Keep container alive
    platform="linux/x86_64",
    mem_limit="10g"
)
container.start()
```

### 3.2 Git Checkout Strategy

**Lines: 150-173**

SWE-smith uses a clever two-commit branch structure:

- **HEAD~1**: Bug commit (with F2P test files)
- **HEAD**: Bug commit + removed F2P test files

```python
if commit is not None:
    # Checkout to the instance's branch
    container.exec_run(f"git checkout {commit}", workdir=DOCKER_WORKDIR)

    if is_eval:
        # CRITICAL: Revert one commit to bring F2P tests back
        # This prevents the model from seeing the test files during generation
        # but ensures they exist during evaluation
        container.exec_run("git checkout HEAD~1", workdir=DOCKER_WORKDIR)
```

**Why this matters:**
- F2P (Fail-to-Pass) tests are the tests that should pass after applying the fix
- They're removed in HEAD to prevent models from accessing them
- They're brought back for evaluation by checking out HEAD~1

### 3.3 Patch Application

**Lines: 175-206**

```python
if patch is not None and len(patch) >= 1:
    # 1. Reset files to clean state
    changed_files = " ".join([x.path for x in PatchSet(patch)])
    container.exec_run(f"git checkout -- {changed_files}", workdir=DOCKER_WORKDIR)

    # 2. Copy patch file into container
    patch_file = Path(log_dir / "patch.diff")
    patch_file.write_text(patch)
    copy_to_container(container, patch_file, Path(DOCKER_PATCH))

    # 3. Apply patch with fallback strategies
    _apply_patch(instance_id, container, logger, is_gold)

    # 4. Revert any changes to test files (prevent cheating)
    if is_eval:
        f2p_files, p2p_files = rp.get_test_files(instance)
        test_files = " ".join(f2p_files + p2p_files)
        if test_files:
            container.exec_run(f"git checkout -- {test_files}", workdir=DOCKER_WORKDIR)
```

**Patch Application Strategies** (`_apply_patch()` - Lines: 65-93):

```python
GIT_APPLY_CMDS = [
    "git apply --verbose",              # Try clean apply first
    "git apply --verbose --reject",     # Apply with .rej files for conflicts
    "patch --batch --fuzz=5 -p1 -i",   # Fuzzy matching as last resort
]

for git_apply_cmd in GIT_APPLY_CMDS:
    val = container.exec_run(f"{git_apply_cmd} {DOCKER_PATCH}", workdir=DOCKER_WORKDIR)
    if val.exit_code == 0:
        apply_succeeded = True
        break
```

### 3.4 Test Script Construction ⭐

**Lines: 208-224**

This is where the bash script (`.sh`) is generated:

```python
# Get test command from repository profile
test_command, _ = rp.get_test_cmd(instance, f2p_only=f2p_only)
# Example: "source /opt/miniconda3/bin/activate; conda activate testbed; pytest --disable-warnings --color=no --tb=no --verbose"

# Create eval.sh script
eval_file = Path(log_dir / "eval.sh")
eval_file.write_text(
    "\n".join([
        "#!/bin/bash",
        "set -uxo pipefail",              # -u: error on undefined vars
                                           # -x: print commands (for debugging)
                                           # -o pipefail: exit on pipe failure
        f"cd {DOCKER_WORKDIR}",           # cd /testbed
        f": '{TEST_OUTPUT_START}'",       # Marker: : '>>>>> Start Test Output'
        test_command,                      # Run tests (pytest/cargo test/go test/etc)
        f": '{TEST_OUTPUT_END}'",         # Marker: : '>>>>> End Test Output'
    ])
    + "\n"
)

# Copy script into container
copy_to_container(container, eval_file, Path("/eval.sh"))
```

**Example Generated Script:**

```bash
#!/bin/bash
set -uxo pipefail
cd /testbed
: '>>>>> Start Test Output'
source /opt/miniconda3/bin/activate; conda activate testbed; pytest --disable-warnings --color=no --tb=no --verbose tests/test_foo.py tests/test_bar.py
: '>>>>> End Test Output'
```

**Why use `: 'marker'`?**
- `:` is a bash no-op command (does nothing)
- With `set -x`, bash prints commands before executing: `+ : '>>>>> Start Test Output'`
- This creates reliable markers in the output for parsing

### 3.5 Test Execution

**Lines: 226-238**

```python
# Execute test script with timeout
test_output, timed_out, total_runtime = exec_run_with_timeout(
    container,
    "/bin/bash /eval.sh",
    timeout=timeout  # Default: 90 seconds per instance
)

# Write raw output to test_output.txt
test_output_path = log_dir / "test_output.txt"
logger.info(f"Test Runtime: {total_runtime:_.2f} seconds")

with open(test_output_path, "w") as f:
    f.write(test_output)
    if timed_out:
        timeout_error = f"{TESTS_TIMEOUT}: {timeout} seconds exceeded"
        f.write(f"\n\n{timeout_error}")

# Cleanup
cleanup_container(client, container, logger)
```

**Example test_output.txt:**

```
+ cd /testbed
+ : '>>>>> Start Test Output'
+ source /opt/miniconda3/bin/activate
+ conda activate testbed
+ pytest --disable-warnings --color=no --tb=no --verbose tests/test_foo.py
============================= test session starts ==============================
collected 3 items

tests/test_foo.py::test_bar PASSED
tests/test_foo.py::test_baz FAILED
tests/test_foo.py::test_qux PASSED

=========================== short test summary info ============================
FAILED tests/test_foo.py::test_baz - AssertionError: ...
========================= 1 failed, 2 passed in 0.42s ==========================
+ : '>>>>> End Test Output'
```

---

## 4. Test Command Construction: get_test_cmd()

**File:** `swesmith/profiles/base.py:396-485`

Repository profiles define how to construct test commands for each language.

### 4.1 Base Logic

```python
def get_test_cmd(self, instance: dict, f2p_only: bool = False) -> tuple[str, list[Path]]:
    test_command = self.test_cmd  # Base command from profile

    # MODE 1: Only run F2P test files
    if f2p_only:
        f2p_files, _ = self.get_test_files(instance)
        test_command += f" {' '.join(f2p_files)}"
        return test_command, f2p_files

    # MODE 2: Minimal testing (F2P + P2P files only)
    if self.min_testing and FAIL_TO_PASS in instance:
        f2p_files, p2p_files = self.get_test_files(instance)
        if len(f2p_files + p2p_files) > 0:
            test_command += f" {' '.join(f2p_files + p2p_files)}"
        return test_command, f2p_files + p2p_files

    # MODE 3: Full test suite (default)
    return test_command, []
```

### 4.2 Language-Specific Examples

#### Python (pytest)

**File:** `swesmith/profiles/python.py:33-45`

```python
class PythonProfile(RepoProfile):
    test_cmd: str = (
        "source /opt/miniconda3/bin/activate; "
        "conda activate testbed; "
        "pytest --disable-warnings --color=no --tb=no --verbose"
    )

    def get_test_files(self, instance: dict) -> tuple[list[str], list[str]]:
        # Extract file paths from test case names
        # "tests/test_foo.py::TestClass::test_method" → "tests/test_foo.py"
        _helper = lambda tests: sorted(list(set([x.split("::", 1)[0] for x in tests])))
        return _helper(instance[FAIL_TO_PASS]), _helper(instance[PASS_TO_PASS])
```

#### Go

**File:** `swesmith/profiles/golang.py`

```python
class GoProfile(RepoProfile):
    test_cmd: str = "go test -v ./..."

    def get_test_files(self, instance: dict) -> tuple[list[str], list[str]]:
        # Extract package paths from test names
        # "package/subpackage.TestFunc" → "./package/subpackage"
        _helper = lambda tests: sorted(list(set([
            f"./{x.rsplit('.', 1)[0]}" for x in tests
        ])))
        return _helper(instance[FAIL_TO_PASS]), _helper(instance[PASS_TO_PASS])
```

#### Rust

**File:** `swesmith/profiles/rust.py`

```python
class RustProfile(RepoProfile):
    test_cmd: str = "cargo test --color=never --verbose"

    def get_test_files(self, instance: dict) -> tuple[list[str], list[str]]:
        # Extract module paths from test names
        # "module::submodule::test_func" → "--test module"
        _helper = lambda tests: sorted(list(set([
            f"--test {x.split('::', 1)[0]}" for x in tests
        ])))
        return _helper(instance[FAIL_TO_PASS]), _helper(instance[PASS_TO_PASS])
```

---

## 5. Test Output Parsing & Validation

### 5.1 Extract Test Output: read_test_output()

**File:** `swesmith/harness/grading.py:21-37`

```python
def read_test_output(filename: str):
    content = Path(filename).read_text()

    # Check for failure conditions
    if APPLY_PATCH_FAIL in content:
        return None, False
    if TESTS_TIMEOUT in content:
        return None, False

    # Extract output between markers
    start_sep = f"+ : '{TEST_OUTPUT_START}'"  # From bash -x output
    end_sep = f"+ : '{TEST_OUTPUT_END}'"

    if start_sep not in content or end_sep not in content:
        return content, False

    start_idx = content.find(start_sep)
    end_idx = content.find(end_sep)

    if start_idx > end_idx:
        raise ValueError("Invalid test output - markers not in correct order")

    # Extract content between markers (excluding the start marker line)
    return content[start_idx:end_idx][len(start_sep):], True
```

### 5.2 Parse Test Results: log_parser()

Each language profile implements custom regex-based parsing.

#### Python (pytest) Parser

**File:** `swesmith/profiles/python.py:82-91`

```python
def log_parser(self, log: str) -> dict[str, str]:
    """Parser for test logs generated with PyTest framework"""
    test_status_map = {}
    for line in log.split("\n"):
        for status in TestStatus:  # PASSED, FAILED, SKIPPED, ERROR, XFAIL
            # Match: "tests/test_foo.py::test_bar PASSED"
            is_match = re.match(rf"^(\S+)(\s+){status.value}", line)
            if is_match:
                test_status_map[is_match.group(1)] = status.value
                continue
    return test_status_map
```

**Example Input:**
```
tests/test_foo.py::test_bar PASSED
tests/test_foo.py::test_baz FAILED
tests/test_foo.py::test_qux PASSED
```

**Example Output:**
```python
{
    "tests/test_foo.py::test_bar": "PASSED",
    "tests/test_foo.py::test_baz": "FAILED",
    "tests/test_foo.py::test_qux": "PASSED"
}
```

#### Go Parser

**File:** `swesmith/profiles/golang.py`

```python
def log_parser(self, log: str) -> dict[str, str]:
    """Parser for Go test output"""
    test_status_map = {}
    for line in log.split("\n"):
        # Match: "--- PASS: TestFunc (0.00s)"
        if line.startswith("--- PASS:"):
            test_name = line.split()[2]
            test_status_map[test_name] = "PASSED"
        elif line.startswith("--- FAIL:"):
            test_name = line.split()[2]
            test_status_map[test_name] = "FAILED"
    return test_status_map
```

#### Rust Parser

**File:** `swesmith/profiles/rust.py`

```python
def log_parser(self, log: str) -> dict[str, str]:
    """Parser for Cargo test output"""
    test_status_map = {}
    for line in log.split("\n"):
        # Match: "test module::test_func ... ok"
        if " ... ok" in line:
            test_name = line.split(" ... ")[0].replace("test ", "")
            test_status_map[test_name] = "PASSED"
        elif " ... FAILED" in line:
            test_name = line.split(" ... ")[0].replace("test ", "")
            test_status_map[test_name] = "FAILED"
    return test_status_map
```

### 5.3 Generate Evaluation Report: get_eval_report()

**File:** `swesmith/harness/grading.py:198-240`

```python
def get_eval_report(prediction: dict, inst: dict, test_log_path: str, f2p_only: bool = False):
    report_map = {
        "patch_exists": False,
        "resolved": False,
    }

    rp = registry.get_from_inst(inst)

    # Check if model patch exists
    if prediction[KEY_PREDICTION] is None:
        return report_map
    report_map["patch_exists"] = True

    # Get evaluation logs
    test_output, found = read_test_output(test_log_path)
    if not found:
        return report_map

    # Parse test results
    test_status_map = rp.log_parser(test_output)

    # Filter to F2P tests only if requested
    if f2p_only:
        f2p_files, _ = rp.get_test_files(inst)
        filter_irrelevant_tests = (
            lambda tests: [x for x in tests if any([x.startswith(y) for y in f2p_files])]
            if len(f2p_files) > 0
            else tests
        )
        inst[FAIL_TO_PASS] = filter_irrelevant_tests(inst[FAIL_TO_PASS])
        inst[PASS_TO_PASS] = filter_irrelevant_tests(inst[PASS_TO_PASS])

    # Get evaluation test report
    report = get_eval_tests_report(test_status_map, inst)

    # Determine if fully resolved
    if get_resolution_status(report) == ResolvedStatus.FULL.value:
        report_map["resolved"] = True

    report_map["tests_status"] = report
    return report_map
```

### 5.4 Calculate Metrics: get_eval_tests_report()

**File:** `swesmith/harness/grading.py:109-195`

```python
def get_eval_tests_report(
    eval_status_map: dict[str, str],
    gold_results: dict[str, str],
    calculate_to_fail: bool = False,
) -> dict[str, dict[str, list[str]]]:
    """
    Create a report based on failure/pass change from gold results to eval results.

    Metric Definitions (Gold Result Pair + Eval Result):
    - Fail-Pass (F2P) + P: Success (Resolution)
    - Pass-Pass (P2P) + P: Success (Maintenance)
    - Fail-Pass (F2P) + F: Failure
    - Pass-Pass (P2P) + F: Failure

    Miscellaneous Definitions:
    - Fail-Fail (F2F) + F: Failure Maintenance
    - Pass-Fail (P2F) + F: Not considered
    - Fail-Fail (F2F) + P: Success (Extra Credit)
    - Pass-Fail (P2F) + P: Not considered
    """

    # Calculate resolution metrics (F2P tests)
    f2p_success = []  # Were failing, now pass ✓
    f2p_failure = []  # Were failing, still fail ✗

    for test_case in gold_results[FAIL_TO_PASS]:
        if test_passed(test_case, eval_status_map):
            f2p_success.append(test_case)
        elif test_failed(test_case, eval_status_map):
            f2p_failure.append(test_case)

    # Calculate maintenance metrics (P2P tests)
    p2p_success = []  # Were passing, still pass ✓
    p2p_failure = []  # Were passing, now fail ✗ (regression)

    for test_case in gold_results[PASS_TO_PASS]:
        if test_passed(test_case, eval_status_map):
            p2p_success.append(test_case)
        elif test_failed(test_case, eval_status_map):
            p2p_failure.append(test_case)

    results = {
        FAIL_TO_PASS: {
            "success": f2p_success,
            "failure": f2p_failure,
        },
        PASS_TO_PASS: {
            "success": p2p_success,
            "failure": p2p_failure,
        },
    }

    # Optional: Calculate extra credit metrics
    if calculate_to_fail:
        f2f_success, f2f_failure = [], []
        for test_case in gold_results[FAIL_TO_FAIL]:
            if test_passed(test_case, eval_status_map):
                f2f_success.append(test_case)
            else:
                f2f_failure.append(test_case)

        results[FAIL_TO_FAIL] = {"success": f2f_success, "failure": f2f_failure}

    return results
```

**Helper Functions:**

```python
def test_passed(case: str, sm: dict[str, str]) -> bool:
    return case in sm and sm[case] in [
        TestStatus.PASSED.value,
        TestStatus.XFAIL.value,  # Expected failure = treated as pass
    ]

def test_failed(case: str, sm: dict[str, str]) -> bool:
    return case not in sm or sm[case] in [
        TestStatus.FAILED.value,
        TestStatus.ERROR.value,
    ]
```

**Resolution Logic** (from SWE-bench):

```python
# From swebench.harness.grading.get_resolution_status()
def get_resolution_status(report: dict) -> str:
    """
    Returns:
        "RESOLVED_FULL": All F2P tests pass AND all P2P tests pass
        "RESOLVED_PARTIAL": Some F2P tests pass
        "UNRESOLVED": No F2P tests pass
    """
    f2p_success = len(report[FAIL_TO_PASS]["success"])
    f2p_total = f2p_success + len(report[FAIL_TO_PASS]["failure"])
    p2p_failure = len(report[PASS_TO_PASS]["failure"])

    if f2p_success > 0 and f2p_success == f2p_total and p2p_failure == 0:
        return ResolvedStatus.FULL.value
    elif f2p_success > 0:
        return ResolvedStatus.PARTIAL.value
    else:
        return ResolvedStatus.NO.value
```

---

## 6. Final Report Generation

**File:** `swesmith/harness/eval.py:231-261`

```python
# Aggregate results across all instances
ids_resolved = []
ids_unresolved = []
ids_error = []
ids_timeout = []

for instance_id, prediction in predictions.items():
    report_path = log_dir / run_id / instance_id / "report.json"

    if not report_path.exists():
        ids_error.append(instance_id)
        continue

    report = json.load(open(report_path))

    if report.get("resolved", False):
        ids_resolved.append(instance_id)
    else:
        ids_unresolved.append(instance_id)

# Write summary report
summary = {
    "resolved": len(ids_resolved),
    "unresolved": len(ids_unresolved),
    "errors": len(ids_error),
    "total": len(predictions),
    "resolution_rate": len(ids_resolved) / len(predictions),
    "ids_resolved": ids_resolved,
    "ids_unresolved": ids_unresolved,
    "ids_error": ids_error,
}

json.dump(summary, open(log_dir / run_id / "report.json", "w"), indent=2)
```

**Example Report Structure:**

```
logs/run_evaluation/
└── 20250114_120000/
    ├── report.json                          # Summary report
    ├── owner__repo.abc12345.task001/
    │   ├── run_instance.log                 # Container logs
    │   ├── test_output.txt                  # Raw test output
    │   ├── patch.diff                       # Applied patch
    │   ├── eval.sh                          # Generated test script
    │   └── report.json                      # Instance-level report
    └── owner__repo.abc12345.task002/
        └── ...
```

**Instance-level report.json:**

```json
{
  "patch_exists": true,
  "resolved": true,
  "tests_status": {
    "FAIL_TO_PASS": {
      "success": ["tests/test_foo.py::test_bar", "tests/test_foo.py::test_baz"],
      "failure": []
    },
    "PASS_TO_PASS": {
      "success": ["tests/test_foo.py::test_qux", "tests/test_foo.py::test_quux"],
      "failure": []
    }
  }
}
```

**Summary report.json:**

```json
{
  "resolved": 42,
  "unresolved": 58,
  "errors": 0,
  "total": 100,
  "resolution_rate": 0.42,
  "ids_resolved": [
    "owner__repo.abc12345.task001",
    "owner__repo.abc12345.task042",
    ...
  ],
  "ids_unresolved": [...],
  "ids_error": []
}
```

---

## Architecture Diagram

```
┌─────────────────────────────────────────────────────────────────────────┐
│                            main() - eval.py                             │
│  ┌───────────────────────────────────────────────────────────────────┐  │
│  │ 1. Load dataset (HuggingFace/local)                               │  │
│  │ 2. Load predictions {instance_id: {"model_patch": "...", ...}}    │  │
│  │ 3. Filter instances (wildcards supported)                         │  │
│  │ 4. Skip completed evaluations (unless redo_existing)              │  │
│  └───────────────────────────────────────────────────────────────────┘  │
└────────────────────────────┬────────────────────────────────────────────┘
                             │
                             ▼
        ┌────────────────────────────────────────────┐
        │    Parallel Execution (ThreadPoolExecutor) │
        │    run_threadpool(run_evaluation, ...)     │
        └────────────┬───────────────────────────────┘
                     │
        ┌────────────┴────────────┐
        ▼                         ▼
┌───────────────────────┐  ┌───────────────────────┐
│ run_evaluation()      │  │ run_evaluation()      │ ... (workers)
│ instance #1           │  │ instance #2           │
└───────┬───────────────┘  └───────────────────────┘
        │
        ▼
┌─────────────────────────────────────────────────────────────────────────┐
│              run_patch_in_container() - utils.py                        │
│  ┌───────────────────────────────────────────────────────────────────┐  │
│  │ A. Container Setup                                                │  │
│  │    - Pull Docker image (repo-specific)                            │  │
│  │    - Create container (10GB memory limit)                         │  │
│  │    - Start container (tail -f /dev/null)                          │  │
│  ├───────────────────────────────────────────────────────────────────┤  │
│  │ B. Git Checkout                                                   │  │
│  │    - git checkout <instance_id>                                   │  │
│  │    - git checkout HEAD~1  (brings F2P tests back)                 │  │
│  ├───────────────────────────────────────────────────────────────────┤  │
│  │ C. Patch Application                                              │  │
│  │    - git checkout -- <changed_files>  (reset)                     │  │
│  │    - Copy patch.diff to container                                 │  │
│  │    - Apply patch (3 strategies: apply/apply --reject/patch)       │  │
│  │    - git checkout -- <test_files>  (prevent cheating)             │  │
│  ├───────────────────────────────────────────────────────────────────┤  │
│  │ D. Test Script Construction ⭐                                    │  │
│  │    test_command = rp.get_test_cmd(instance, f2p_only)             │  │
│  │    eval.sh:                                                        │  │
│  │      #!/bin/bash                                                   │  │
│  │      set -uxo pipefail                                             │  │
│  │      cd /testbed                                                   │  │
│  │      : '>>>>> Start Test Output'                                   │  │
│  │      <test_command>  # pytest/cargo/go/etc                         │  │
│  │      : '>>>>> End Test Output'                                     │  │
│  ├───────────────────────────────────────────────────────────────────┤  │
│  │ E. Test Execution                                                 │  │
│  │    - /bin/bash /eval.sh  (with timeout)                           │  │
│  │    - Write test_output.txt                                        │  │
│  │    - cleanup_container()                                          │  │
│  └───────────────────────────────────────────────────────────────────┘  │
└────────────────────────────┬────────────────────────────────────────────┘
                             │
                             ▼
┌─────────────────────────────────────────────────────────────────────────┐
│                  get_eval_report() - grading.py                         │
│  ┌───────────────────────────────────────────────────────────────────┐  │
│  │ 1. read_test_output()                                             │  │
│  │    - Extract content between markers                              │  │
│  │    - Handle APPLY_PATCH_FAIL / TESTS_TIMEOUT                      │  │
│  ├───────────────────────────────────────────────────────────────────┤  │
│  │ 2. log_parser()  [Language-specific regex]                        │  │
│  │    Python:  "test_foo.py::test_bar PASSED"                        │  │
│  │    Go:      "--- PASS: TestFunc (0.00s)"                          │  │
│  │    Rust:    "test module::test_func ... ok"                       │  │
│  │    → {"test_name": "PASSED"|"FAILED"|...}                         │  │
│  ├───────────────────────────────────────────────────────────────────┤  │
│  │ 3. get_eval_tests_report()                                        │  │
│  │    Compare eval results vs gold results:                          │  │
│  │    - F2P tests: failing → passing? ✓                              │  │
│  │    - P2P tests: passing → passing? ✓                              │  │
│  │    - Regressions: passing → failing? ✗                            │  │
│  ├───────────────────────────────────────────────────────────────────┤  │
│  │ 4. get_resolution_status()                                        │  │
│  │    - RESOLVED_FULL: All F2P pass + No P2P regressions             │  │
│  │    - RESOLVED_PARTIAL: Some F2P pass                              │  │
│  │    - UNRESOLVED: No F2P pass                                      │  │
│  └───────────────────────────────────────────────────────────────────┘  │
└────────────────────────────┬────────────────────────────────────────────┘
                             │
                             ▼
┌─────────────────────────────────────────────────────────────────────────┐
│                    Save Report - eval.py                                │
│  ┌───────────────────────────────────────────────────────────────────┐  │
│  │ Instance-level: logs/.../instance_id/report.json                  │  │
│  │   {                                                                │  │
│  │     "patch_exists": true,                                          │  │
│  │     "resolved": true,                                              │  │
│  │     "tests_status": {                                              │  │
│  │       "FAIL_TO_PASS": {"success": [...], "failure": []},           │  │
│  │       "PASS_TO_PASS": {"success": [...], "failure": []}            │  │
│  │     }                                                               │  │
│  │   }                                                                │  │
│  ├───────────────────────────────────────────────────────────────────┤  │
│  │ Summary-level: logs/.../run_id/report.json                        │  │
│  │   {                                                                │  │
│  │     "resolved": 42,                                                │  │
│  │     "unresolved": 58,                                              │  │
│  │     "resolution_rate": 0.42,                                       │  │
│  │     "ids_resolved": [...],                                         │  │
│  │     "ids_unresolved": [...]                                        │  │
│  │   }                                                                │  │
│  └───────────────────────────────────────────────────────────────────┘  │
└─────────────────────────────────────────────────────────────────────────┘
```

---

## Key Design Decisions

### 1. **Why use bash markers (`: 'marker'`)?**

**Problem:** Need to extract test output from verbose bash logs (`set -x`)

**Solution:** Use bash no-op command `:` with markers
- `set -x` prints: `+ : '>>>>> Start Test Output'`
- Creates reliable, language-agnostic markers
- Works even with complex multi-line commands

### 2. **Why the HEAD~1 checkout strategy?**

**Problem:** Need to hide F2P tests from models but run them during evaluation

**Solution:** Two-commit branch structure
- HEAD: Bug + removed F2P test files (for generation)
- HEAD~1: Bug + F2P test files (for evaluation)
- During eval, checkout HEAD~1 brings tests back

### 3. **Why three patch application strategies?**

**Problem:** Patches may not apply cleanly due to context differences

**Solution:** Fallback chain
1. `git apply --verbose` - Clean apply (strict)
2. `git apply --verbose --reject` - Partial apply with .rej files
3. `patch --batch --fuzz=5 -p1 -i` - Fuzzy matching (lenient)

### 4. **Why revert test file changes after patch?**

**Problem:** Prevent models from "cheating" by modifying tests

**Solution:** After applying patch, run:
```bash
git checkout -- <f2p_test_files> <p2p_test_files>
```
This ensures tests remain at their original state.

### 5. **Why language-specific profiles?**

**Problem:** Different languages have different test frameworks and output formats

**Solution:** Abstract `RepoProfile` base class with:
- `test_cmd`: How to run tests
- `log_parser()`: How to parse test output
- `get_test_files()`: How to extract test files from instance data

---

## Usage Examples

### Basic Evaluation

```bash
python -m swesmith.harness.eval \
  --predictions_path predictions.jsonl \
  --dataset_name SWE-bench/SWE-smith \
  --split test \
  --run_id my_run_001
```

### Evaluate Specific Instances

```bash
# Exact match
python -m swesmith.harness.eval \
  --instance_ids owner__repo.abc12345.task001

# Wildcard match (all tasks for a repo)
python -m swesmith.harness.eval \
  --instance_ids "owner__repo.abc12345.*"
```

### F2P-Only Evaluation

```bash
# Only run fail-to-pass tests (faster)
python -m swesmith.harness.eval \
  --predictions_path predictions.jsonl \
  --f2p_only
```

### Parallel Execution

```bash
# Use 8 workers
python -m swesmith.harness.eval \
  --predictions_path predictions.jsonl \
  --num_workers 8
```

### Evaluate Gold Patches

```bash
# Test the evaluation harness itself
python -m swesmith.harness.eval \
  --dataset_name SWE-bench/SWE-smith \
  --predictions_path gold
```

---

## Debugging Tips

### 1. Check Container Logs

```bash
# View detailed execution logs
cat logs/run_evaluation/<run_id>/<instance_id>/run_instance.log
```

### 2. Inspect Test Output

```bash
# View raw test output
cat logs/run_evaluation/<run_id>/<instance_id>/test_output.txt

# View generated test script
cat logs/run_evaluation/<run_id>/<instance_id>/eval.sh
```

### 3. Check Applied Patch

```bash
# View the patch that was applied
cat logs/run_evaluation/<run_id>/<instance_id>/patch.diff
```

### 4. Manual Container Testing

```bash
# Pull the image
docker pull jyangballin/swesmith.x86_64.owner__repo.abc12345

# Run container interactively
docker run -it --rm jyangballin/swesmith.x86_64.owner__repo.abc12345 /bin/bash

# Inside container: test manually
cd /testbed
git checkout <instance_id>
git checkout HEAD~1
# ... apply patch ...
pytest tests/test_foo.py
```

### 5. Test Log Parser

```python
from swesmith.profiles import registry

# Get profile for instance
rp = registry.get("owner__repo.abc12345")

# Test log parser
test_output = """
tests/test_foo.py::test_bar PASSED
tests/test_foo.py::test_baz FAILED
"""
result = rp.log_parser(test_output)
print(result)
# {'tests/test_foo.py::test_bar': 'PASSED', 'tests/test_foo.py::test_baz': 'FAILED'}
```

---

## Related Documentation

- **Bug Generation:** See `docs/bug_generation.md`
- **Dataset Format:** See `docs/dataset_format.md`
- **Docker Images:** See `docs/docker_images.md`
- **SWE-bench Harness:** https://github.com/princeton-nlp/SWE-bench

---

## Troubleshooting

### "Image not found" error

**Solution:** Build or pull the image first
```bash
python -m swesmith.harness.build_images --repo owner/repo --commit abc12345
# or
docker pull jyangballin/swesmith.x86_64.owner__repo.abc12345
```

### "APPLY_PATCH_FAIL" in logs

**Cause:** Patch doesn't apply cleanly

**Solutions:**
1. Check patch format (unified diff)
2. Verify file paths in patch match repository structure
3. Check if patch was generated for correct commit
4. Review patch application logs in `run_instance.log`

### "TESTS_TIMEOUT" in logs

**Cause:** Tests exceeded timeout (default: 90 seconds)

**Solutions:**
1. Increase timeout in repository profile: `timeout: int = 300`
2. Enable minimal testing: `min_testing: bool = True`
3. Check for infinite loops in patch

### Parsed test results are empty

**Cause:** Log parser regex doesn't match test output format

**Solutions:**
1. Check test output format in `test_output.txt`
2. Update `log_parser()` in repository profile
3. Verify test framework version matches expected format

---

*This guide documents the SWE-smith evaluation process as of 2025-11-14.*
