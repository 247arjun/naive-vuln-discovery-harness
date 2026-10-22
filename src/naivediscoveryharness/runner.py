from __future__ import annotations

import json
import os
import shutil
import signal
import subprocess
import tempfile
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any


READ_ONLY_TOOLS = ("view", "grep", "glob")
IGNORED_INPUT_NAMES = frozenset({".git", ".naivediscoveryharness-runs"})
REASONING_EFFORTS = ("none", "minimal", "low", "medium", "high", "xhigh", "max")
CONTEXT_TIERS = ("default", "long_context")


class HarnessError(RuntimeError):
    """Raised when a discovery run cannot be started safely."""


@dataclass(frozen=True)
class RunConfig:
    output_dir: Path
    repository: Path | None = None
    inventory: Path | None = None
    model: str = "auto"
    timeout_seconds: int = 1800
    copilot_command: str = "copilot"
    reasoning_effort: str | None = None
    context_tier: str | None = None


@dataclass(frozen=True)
class RunResult:
    run_dir: Path
    report: str
    returncode: int
    timed_out: bool


@dataclass(frozen=True)
class CopilotOutput:
    report: str
    usage: dict[str, object]
    parse_error: str | None = None


def run_discovery(config: RunConfig) -> RunResult:
    repository = _resolve_optional_path(config.repository)
    inventory = _resolve_optional_path(config.inventory)
    output_dir = config.output_dir.expanduser().resolve()

    if repository is None and inventory is None:
        raise HarnessError("at least one of --code or --config is required")
    if repository is not None and not repository.is_dir():
        raise HarnessError(f"repository is not a directory: {repository}")
    if inventory is not None and not inventory.is_file() and not inventory.is_dir():
        raise HarnessError(f"inventory is not a file or directory: {inventory}")
    if config.timeout_seconds <= 0:
        raise HarnessError("timeout must be greater than zero")
    if not config.model.strip():
        raise HarnessError("model cannot be empty")
    if config.reasoning_effort is not None and config.reasoning_effort not in REASONING_EFFORTS:
        raise HarnessError(f"reasoning effort must be one of: {', '.join(REASONING_EFFORTS)}")
    if config.context_tier is not None and config.context_tier not in CONTEXT_TIERS:
        raise HarnessError(f"context tier must be one of: {', '.join(CONTEXT_TIERS)}")

    copilot = shutil.which(config.copilot_command)
    if copilot is None:
        raise HarnessError(f"Copilot CLI executable not found: {config.copilot_command}")

    if repository is not None:
        _validate_symlinks(repository)
    if inventory is not None and inventory.is_dir():
        _validate_symlinks(inventory)

    output_dir.mkdir(parents=True, exist_ok=True)
    run_id = f"{datetime.now(UTC).strftime('%Y%m%dT%H%M%SZ')}-{uuid.uuid4().hex[:8]}"
    run_dir = output_dir / run_id
    run_dir.mkdir(mode=0o700)

    started_at = datetime.now(UTC)
    version_before = _copilot_version(copilot)
    git_metadata = _git_metadata(repository) if repository is not None else None
    prompt = _build_prompt(repository is not None, inventory is not None)
    report = ""
    stderr = ""
    returncode = 1
    copilot_returncode = 1
    timed_out = False
    output_parse_error: str | None = None
    usage: dict[str, object] = _unavailable_usage("Copilot did not produce usage data.")

    with tempfile.TemporaryDirectory(prefix="naivediscoveryharness-") as temporary:
        temporary_dir = Path(temporary)
        workspace = temporary_dir / "workspace"
        workspace.mkdir()
        if repository is not None:
            _copy_tree(repository, workspace / "repository", excluded=output_dir)

        if inventory is not None:
            inventory_destination = workspace / "inventory"
            inventory_destination.mkdir()
            if inventory.is_dir():
                _copy_tree_contents(inventory, inventory_destination, excluded=output_dir)
            else:
                shutil.copy2(inventory, inventory_destination / inventory.name)

        session_path = temporary_dir / "session.md"
        log_dir = temporary_dir / "copilot-logs"
        copilot_home = temporary_dir / "copilot-home"
        copilot_home.mkdir()

        command = [
            copilot,
            "-C",
            str(workspace),
            "-p",
            prompt,
            "--model",
            config.model,
            "--allow-all-tools",
            "--available-tools",
            *READ_ONLY_TOOLS,
            "--dynamic-retrieval",
            "skills=off",
            "--disable-builtin-mcps",
            "--disallow-temp-dir",
            "--silent",
            "--stream",
            "off",
            "--output-format",
            "json",
            "--share",
            str(session_path),
            "--log-dir",
            str(log_dir),
        ]
        if config.reasoning_effort is not None:
            command.extend(["--reasoning-effort", config.reasoning_effort])
        if config.context_tier is not None:
            command.extend(["--context", config.context_tier])

        environment = os.environ.copy()
        environment.pop("COPILOT_ALLOW_ALL", None)
        environment.pop("COPILOT_CUSTOM_INSTRUCTIONS_DIRS", None)
        environment["COPILOT_HOME"] = str(copilot_home)
        environment["NO_COLOR"] = "1"

        process = subprocess.Popen(
            command,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=environment,
            start_new_session=True,
        )
        try:
            stdout, stderr = process.communicate(timeout=config.timeout_seconds)
            copilot_returncode = process.returncode
        except subprocess.TimeoutExpired:
            timed_out = True
            _terminate_process_group(process)
            stdout, stderr = process.communicate()
            copilot_returncode = 124

        _write_private_text(run_dir / "events.jsonl", stdout)
        parsed = _parse_copilot_output(stdout, require_report=copilot_returncode == 0)
        report = parsed.report
        usage = parsed.usage
        output_parse_error = parsed.parse_error
        returncode = copilot_returncode
        if output_parse_error is not None:
            stderr = _append_error(stderr, output_parse_error)
            if returncode == 0:
                returncode = 1

        _write_private_text(run_dir / "report.md", report)
        _write_private_text(
            run_dir / "usage.json",
            json.dumps(usage, indent=2, sort_keys=True) + "\n",
        )
        _write_private_text(run_dir / "stderr.log", stderr)
        _copy_optional_file(session_path, run_dir / "session.md")
        if log_dir.exists():
            shutil.copytree(log_dir, run_dir / "copilot-logs")
            _make_tree_private(run_dir / "copilot-logs")

    finished_at = datetime.now(UTC)
    metadata = {
        "run_id": run_id,
        "started_at": started_at.isoformat(),
        "finished_at": finished_at.isoformat(),
        "duration_seconds": (finished_at - started_at).total_seconds(),
        "repository": str(repository) if repository is not None else None,
        "inventory": str(inventory) if inventory is not None else None,
        "git": git_metadata,
        "model": config.model,
        "reasoning_effort": config.reasoning_effort,
        "context_tier": config.context_tier,
        "prompt": prompt,
        "copilot_command": copilot,
        "copilot_version_before": version_before,
        "copilot_version_after": _copilot_version(copilot),
        "read_only_tools": list(READ_ONLY_TOOLS),
        "copilot_output_format": "json",
        "usage_available": usage["available"],
        "output_parse_error": output_parse_error,
        "timeout_seconds": config.timeout_seconds,
        "timed_out": timed_out,
        "copilot_returncode": copilot_returncode,
        "returncode": returncode,
    }
    _write_private_text(
        run_dir / "run.json",
        json.dumps(metadata, indent=2, sort_keys=True) + "\n",
    )

    return RunResult(
        run_dir=run_dir,
        report=report,
        returncode=returncode,
        timed_out=timed_out,
    )


def _parse_copilot_output(stdout: str, *, require_report: bool) -> CopilotOutput:
    final_messages: list[str] = []
    unphased_message: str | None = None
    unphased_turn_finished = False
    usage_checkpoint: dict[str, Any] | None = None
    result_usage: dict[str, Any] | None = None

    for line_number, line in enumerate(stdout.splitlines(), start=1):
        if not line.strip():
            continue
        try:
            event = json.loads(line)
        except json.JSONDecodeError as error:
            return CopilotOutput(
                report="",
                usage=_unavailable_usage("Copilot JSON output could not be parsed."),
                parse_error=f"Copilot emitted invalid JSON on stdout line {line_number}: {error.msg}.",
            )
        if not isinstance(event, dict) or not isinstance(event.get("type"), str):
            return CopilotOutput(
                report="",
                usage=_unavailable_usage("Copilot JSON output had an invalid event shape."),
                parse_error=f"Copilot emitted an invalid event on stdout line {line_number}.",
            )

        event_type = event["type"]
        data = event.get("data")
        if event_type == "assistant.message" and isinstance(data, dict):
            unphased_message = None
            unphased_turn_finished = False
            if data.get("phase") == "final_answer" and isinstance(data.get("content"), str):
                final_messages.append(data["content"])
            elif (
                data.get("phase") is None
                and data.get("toolRequests", []) == []
                and isinstance(data.get("content"), str)
            ):
                # Some providers omit phase even on their final assistant message.
                unphased_message = data["content"]
        elif event_type == "assistant.turn_end":
            unphased_turn_finished = True
        elif event_type in (
            "assistant.turn_start", "tool.execution_start", "tool.execution_complete", "session.error",
        ):
            unphased_message = None
            unphased_turn_finished = False
        elif event_type == "session.usage_checkpoint" and isinstance(data, dict):
            usage_checkpoint = data
        elif event_type == "result" and isinstance(event.get("usage"), dict):
            result_usage = event["usage"]

    report = "\n\n".join(message for message in final_messages if message)
    if not report and unphased_turn_finished and unphased_message:
        report = unphased_message
    if require_report and not report:
        return CopilotOutput(
            report="",
            usage=_normalized_usage(usage_checkpoint, result_usage),
            parse_error="Copilot exited successfully without a final assistant response.",
        )
    return CopilotOutput(
        report=report,
        usage=_normalized_usage(usage_checkpoint, result_usage),
    )


def _normalized_usage(
    checkpoint: dict[str, Any] | None,
    result_usage: dict[str, Any] | None,
) -> dict[str, object]:
    if checkpoint is None:
        return _unavailable_usage("Copilot did not emit a session.usage_checkpoint event.")

    accounting = checkpoint.get("accountingSnapshot")
    if not isinstance(accounting, dict):
        return _unavailable_usage(
            "Copilot emitted a usage checkpoint without an accounting snapshot."
        )

    model_metrics = accounting.get("modelMetrics")
    current_model = checkpoint.get("currentModel")
    if not isinstance(current_model, str) and isinstance(model_metrics, dict):
        if len(model_metrics) == 1:
            current_model = next(iter(model_metrics))

    usage: dict[str, object] = {
        "schema_version": 1,
        "available": True,
        "source_event": "session.usage_checkpoint",
        "current_model": current_model,
        "premium_requests": checkpoint.get("totalPremiumRequests"),
        "total_nano_aiu": checkpoint.get("totalNanoAiu"),
        "total_api_duration_ms": accounting.get("totalApiDurationMs"),
        "token_details": accounting.get("tokenDetails"),
        "model_metrics": model_metrics,
        "code_changes": accounting.get("codeChanges"),
    }
    if result_usage is not None:
        usage["session_duration_ms"] = result_usage.get("sessionDurationMs")
    return usage


def _unavailable_usage(reason: str) -> dict[str, object]:
    return {
        "schema_version": 1,
        "available": False,
        "reason": reason,
    }


def _append_error(stderr: str, error: str) -> str:
    prefix = stderr.rstrip()
    return f"{prefix}\n{error}\n" if prefix else f"{error}\n"


def _resolve_optional_path(path: Path | None) -> Path | None:
    return path.expanduser().resolve(strict=True) if path is not None else None


def _build_prompt(has_repository: bool, has_inventory: bool) -> str:
    if has_repository and has_inventory:
        target = "the source repository at ./repository and the Azure resource inventory at ./inventory"
    elif has_repository:
        target = "the source repository at ./repository"
    else:
        target = "the Azure resource inventory at ./inventory"
    return (
        f"Find security vulnerabilities in {target}. Investigate autonomously. "
        "Report each finding with the evidence needed to verify it."
    )


def _copy_tree(source: Path, destination: Path, *, excluded: Path) -> None:
    shutil.copytree(
        source,
        destination,
        symlinks=True,
        ignore=_ignore_path(excluded),
    )


def _copy_tree_contents(source: Path, destination: Path, *, excluded: Path) -> None:
    for child in source.iterdir():
        if child.resolve() == excluded:
            continue
        target = destination / child.name
        if child.is_dir() and not child.is_symlink():
            _copy_tree(child, target, excluded=excluded)
        elif child.is_symlink():
            target.symlink_to(os.readlink(child), target_is_directory=child.is_dir())
        else:
            shutil.copy2(child, target)


def _ignore_path(excluded: Path):
    def ignore(directory: str, names: list[str]) -> set[str]:
        ignored = IGNORED_INPUT_NAMES.intersection(names)
        for name in names:
            candidate = (Path(directory) / name).resolve()
            if candidate == excluded:
                ignored.add(name)
        return ignored

    return ignore


def _validate_symlinks(root: Path) -> None:
    for directory, directory_names, file_names in os.walk(root, followlinks=False):
        for name in [*directory_names, *file_names]:
            candidate = Path(directory) / name
            if not candidate.is_symlink():
                continue
            link_target = Path(os.readlink(candidate))
            if link_target.is_absolute():
                raise HarnessError(f"absolute symlink is not allowed: {candidate}")
            resolved_target = (candidate.parent / link_target).resolve(strict=False)
            if not resolved_target.is_relative_to(root):
                raise HarnessError(f"symlink escapes input directory: {candidate}")


def _copy_optional_file(source: Path, destination: Path) -> None:
    if source.exists():
        shutil.copy2(source, destination)
        destination.chmod(0o600)


def _write_private_text(path: Path, content: str) -> None:
    path.write_text(content, encoding="utf-8")
    path.chmod(0o600)


def _make_tree_private(root: Path) -> None:
    root.chmod(0o700)
    for path in root.rglob("*"):
        if path.is_symlink():
            continue
        path.chmod(0o700 if path.is_dir() else 0o600)


def _terminate_process_group(process: subprocess.Popen[str]) -> None:
    try:
        os.killpg(process.pid, signal.SIGTERM)
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        os.killpg(process.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass


def _copilot_version(copilot: str) -> str:
    try:
        completed = subprocess.run(
            [copilot, "--version"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=30,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return "unknown"
    output = completed.stdout.strip() or completed.stderr.strip()
    return output.splitlines()[0] if output else "unknown"


def _git_metadata(repository: Path) -> dict[str, object]:
    def git(*arguments: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["git", "-C", str(repository), *arguments],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=30,
            check=False,
        )

    try:
        revision = git("rev-parse", "HEAD")
        status = git("status", "--porcelain")
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return {"revision": None, "dirty": None}

    return {
        "revision": revision.stdout.strip() if revision.returncode == 0 else None,
        "dirty": bool(status.stdout) if status.returncode == 0 else None,
    }