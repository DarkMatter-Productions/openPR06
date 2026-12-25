#!/usr/bin/env python3
"""Check which CI runs the macOS runner retry reruns, and its workflow's limits."""

from __future__ import annotations

import contextlib
import io
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from unittest import mock


ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools" / "ci"))
sys.dont_write_bytecode = True

import retry_unacquired_macos as retry  # noqa: E402


NOW = datetime(2026, 12, 23, 18, 0, tzinfo=timezone.utc)


def expect(condition: bool, message: str) -> None:
    if not condition:
        raise AssertionError(message)


def run(**changes: Any) -> dict[str, Any]:
    value = {
        "id": 1, "run_number": 10, "run_attempt": 1, "status": "completed", "conclusion": "failure",
        "event": "push", "head_branch": "main", "head_sha": "a" * 40,
        "head_repository": {"full_name": "org/openPR06", "owner": {"login": "org"}},
        "created_at": "2026-12-23T16:19:39Z",
    }
    value.update(changes)
    return value


def job(**changes: Any) -> dict[str, Any]:
    value = {
        "name": "Unified GameLib (macOS ARM64 Metal)",
        "conclusion": "cancelled",
        "labels": ["macos-15"],
        "runner_name": "",
        "steps": [],
    }
    value.update(changes)
    return value


def validate_decisions() -> None:
    passed = job(
        name="Unified GameLib (Linux x64)",
        conclusion="success",
        labels=["ubuntu-24.04"],
        runner_name="r",
        steps=[{}],
    )
    intel = job(name="Unified GameLib (macOS Intel x64 OpenGL)", labels=["macos-15-intel"])
    expect(not retry.jobs_refusal([passed, job(), job(runner_name=None)]), "unacquired ARM64 macOS jobs must be retried")
    expect(not retry.jobs_refusal([passed, intel]), "an unacquired Intel macOS job alone must be retried")
    expect(
        not retry.jobs_refusal([passed, job(), job(runner_name=None), intel]),
        "unacquired ARM64 and Intel macOS jobs together must be retried",
    )
    for label, other in {
        "a real macOS failure": job(conclusion="failure", runner_name="r", steps=[{}]),
        "a macOS job cancelled while running": job(runner_name="r", steps=[{}]),
        "a Linux failure": job(
            name="Unified GameLib (Linux x64)",
            conclusion="failure",
            labels=["ubuntu-24.04"],
            runner_name="r",
        ),
        "an unacquired job on another image": job(labels=["windows-11-arm"]),
        "an unacquired job with extra labels": job(labels=["macos-15", "self-hosted"]),
        "a timed-out job": job(conclusion="timed_out", runner_name="r"),
    }.items():
        expect(bool(retry.jobs_refusal([passed, job(), other])), f"{label} must block the retry")
    expect(bool(retry.jobs_refusal([])), "a run that never started a job must not be retried")

    expect(not retry.run_refusal(run(), NOW), "a recent failed run must be eligible")
    expect(not retry.run_refusal(run(run_attempt=retry.MAX_ATTEMPTS - 1), NOW), "the last allowed attempt must run")
    for label, value in {
        "a run out of attempts": run(run_attempt=retry.MAX_ATTEMPTS),
        "a cancelled run": run(conclusion="cancelled"),
        "a run in progress": run(status="in_progress", conclusion=None),
        "an old run": run(created_at="2026-12-22T16:19:39Z"),
        "a run without a head branch": run(head_branch=None),
        "a run with an empty head branch": run(head_branch=""),
    }.items():
        expect(bool(retry.run_refusal(value, NOW)), f"{label} must not be retried")
    expect(
        retry.run_refusal(run(head_branch=None), NOW) == "it has no head branch",
        "a null head_branch must report a clear refusal reason",
    )

    fork = {"full_name": "someone/openPR06", "owner": {"login": "someone"}}
    expect(
        retry.source_branch(run(head_branch=None)) == ("org/openPR06", ""),
        "source_branch must handle head_branch=None without crashing",
    )
    expect(
        retry.source_branch({"head_repository": None, "head_branch": None}) == ("", ""),
        "source_branch must handle missing repository and branch without crashing",
    )
    expect(not retry.is_superseded(run(), [run(), run(run_number=9)]), "older runs must not block the retry")
    expect(
        not retry.is_superseded(run(), [run(run_number=11, head_branch=None)]),
        "a newer run with head_branch=None must not crash or supersede a named branch",
    )
    expect(retry.is_superseded(run(), [run(run_number=11, conclusion="success")]), "a newer run must block the retry")
    expect(
        not retry.is_superseded(run(), [run(run_number=11, head_repository=fork)]),
        "a fork's branch of the same name must not block the retry",
    )

    pull = run(event="pull_request")
    expect(not retry.pull_request_refusal(run(), []), "a push run needs no pull request")
    expect(not retry.pull_request_refusal(pull, [{"head": {"sha": "a" * 40}}]), "an open pull request must be retried")
    expect(bool(retry.pull_request_refusal(pull, [{"head": {"sha": "b" * 40}}])), "an outdated head must not be retried")
    expect(bool(retry.pull_request_refusal(pull, [])), "a closed pull request must not be retried")


def validate_workflow() -> None:
    workflows = ROOT / ".github" / "workflows"
    source = (workflows / "retry-macos-runners.yml").read_text(encoding="utf-8")
    permissions = source[source.index("\npermissions:\n") + 1 : source.index("\nconcurrency:")]
    expect(
        permissions.split() == ["permissions:", "contents:", "read", "actions:", "write", "pull-requests:", "read"],
        "the retry workflow must hold only the permissions it needs",
    )
    expect("ref: ${{ github.event.repository.default_branch }}" in source, "the retry must run default-branch code")
    expect("persist-credentials: false" in source, "the retry must not store its token in the checkout")
    for token in ("head_sha", "head_ref", "head_branch", "pull_request_target", "download-artifact"):
        expect(token not in source, f"the retry workflow must not use {token}: it has a write token")
    for block in re.findall(r"run: \|\n((?:          .*\n|\n)+)", source):
        expect("${{" not in block, "the retry workflow must pass values through env, not into the script")

    # workflow_run matches the display name, so a rename would silently stop the retry.
    for name in retry.WORKFLOWS:
        workflow = (workflows / name).read_text(encoding="utf-8")
        title = re.search(r"^name: (.+)$", workflow, re.MULTILINE)
        expect(title is not None and f"      - {title.group(1)}\n" in source, f"the retry must watch {name}")
        for runner_label in retry.RUNNER_LABELS:
            expect(
                re.search(rf"^\s*(?:runs-on|os): {re.escape(runner_label)}$", workflow, re.MULTILINE) is not None,
                f"{name} no longer uses {runner_label}",
            )
        expect("python tools/tests/macos_runner_retry.py" in workflow, f"{name} must run this check")


def validate_orchestration() -> None:
    workflow = retry.WORKFLOWS[0]

    def fail_if_called(path: str, method: str = "GET") -> Any:
        raise AssertionError(f"gh_api should not be called for null head_branch: {method} {path}")

    with mock.patch.object(retry, "gh_api", side_effect=fail_if_called):
        reason = retry.refusal("org/openPR06", workflow, run(head_branch=None), NOW)
    expect(reason == "it has no head branch", f"refusal() must skip null head_branch, got {reason!r}")

    recent = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    null_branch_run = run(id=101, head_branch=None, created_at=recent)
    retryable_run = run(id=102, head_branch="main", created_at=recent)
    passed = job(
        name="Unified GameLib (Linux x64)",
        conclusion="success",
        labels=["ubuntu-24.04"],
        runner_name="r",
        steps=[{}],
    )
    intel = job(name="Unified GameLib (macOS Intel x64 OpenGL)", labels=["macos-15-intel"])
    calls: list[tuple[str, str]] = []

    def fake_gh_api(path: str, method: str = "GET") -> Any:
        calls.append((method, path))
        if path == f"repos/org/openPR06/actions/workflows/{workflow}/runs?status=failure&per_page=20":
            return {"workflow_runs": [null_branch_run, retryable_run]}
        if path == f"repos/org/openPR06/actions/workflows/{workflow}/runs?branch=main&per_page=50":
            return {"workflow_runs": [retryable_run]}
        if path == "repos/org/openPR06/actions/runs/102/jobs?filter=latest&per_page=100":
            return {"total_count": 2, "jobs": [passed, intel]}
        if method == "POST" and path == "repos/org/openPR06/actions/runs/102/rerun-failed-jobs":
            return None
        raise AssertionError(f"unexpected gh_api call: {method} {path}")

    output = io.StringIO()
    with (
        mock.patch.object(retry, "gh_api", side_effect=fake_gh_api),
        mock.patch.object(sys, "argv", ["retry_unacquired_macos.py", "--repo", "org/openPR06"]),
        contextlib.redirect_stdout(output),
    ):
        exit_code = retry.main()

    stdout = output.getvalue()
    expect(exit_code == 0, f"main() must return 0 after skipping null head_branch, got {exit_code}")
    expect(
        f"skip {workflow} run 101 attempt 1 (None): it has no head branch" in stdout,
        f"expected skip message for null head_branch run, got:\n{stdout}",
    )
    expect(
        f"rerun {workflow} run 102 attempt 1 (main)" in stdout,
        f"main() must continue and rerun subsequent eligible runs, got:\n{stdout}",
    )
    expect(
        ("POST", "repos/org/openPR06/actions/runs/102/rerun-failed-jobs") in calls,
        f"expected rerun POST for run 102, got calls: {calls}",
    )


def main() -> None:
    validate_decisions()
    validate_orchestration()
    validate_workflow()
    print("macos_runner_retry: ok")


if __name__ == "__main__":
    main()
