# Naive Vulnerability Discovery Harness

This harness gives GitHub Copilot CLI a source repository, an Azure resource inventory, or both, then asks it to find security vulnerabilities. The discovery prompt is intentionally naive and contains no vulnerability taxonomy, examples, checklists, or skills.

## Requirements

- Python 3.11 or newer
- GitHub Copilot CLI 1.0.103 or newer, authenticated with `copilot login`

The harness does not pin or disable updates for Copilot CLI. Each run records the CLI version that happened to be installed before and after discovery.

## Install

```bash
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -e .
```

## Run

```bash
naivediscoveryharness --code /path/to/repository --config /path/to/azure-inventory
```

Either input may be omitted, but at least one is required:

```bash
naivediscoveryharness --code /path/to/repository
naivediscoveryharness --config /path/to/azure-inventory
```

`--repository` is an alias for `--code`, and `--inventory` is an alias for `--config`. The inventory may be one file or a directory. A directory can contain ARM templates, Azure Resource Graph exports, role assignments, identity metadata, policy data, or any other material the model should inspect.

Copilot's current automatic model selection is used by default. A specific currently available model can be selected for a casual comparison:

```bash
naivediscoveryharness --code code/ --config inventory/ --model MODEL_NAME
```

For models that support them, select reasoning effort and the extended context tier:

```bash
naivediscoveryharness --code code/ --model MODEL_NAME --reasoning-effort high --context long_context
```

These options are passed directly to Copilot and recorded in `run.json`. When omitted,
Copilot's defaults are unchanged. The token capacity of `long_context` depends on the
selected model; it does not guarantee a one-million-token window. Unsupported model
settings are reported by Copilot rather than silently downgraded.

Use `--output-dir` to choose where run artifacts are stored and `--timeout` to change the default 30-minute limit.

## Behavior

For every run, the harness:

1. Copies the inputs into a temporary workspace without Git metadata or prior default run artifacts.
2. Uses a fresh temporary Copilot home so personal plugins and skills are absent.
3. Starts Copilot from the temporary workspace root rather than the copied repository, clears additional custom-instruction directories, and does not trust the workspace. Repository instruction files remain available for vulnerability inspection but are not loaded as workspace instructions.
4. Disables skill retrieval and built-in MCP servers. Experimental and remote behavior remain off because the harness does not opt into them.
5. Gives the agent only Copilot's `view`, `grep`, and `glob` tools.
6. Runs the minimal prompt through Copilot's non-interactive agent loop using its JSON event output.
7. Saves the final report, shared session, normalized usage data, logs, and run metadata.

Input symlinks that are absolute or escape their input directory are rejected. The temporary input copy is deleted after the run. Each run directory and its files use owner-only permissions because reports and transcripts may contain sensitive data.

Run artifacts are written under `.naivediscoveryharness-runs/` by default:

```text
<run-id>/
  run.json
  report.md
  session.md
  events.jsonl
  usage.json
  stderr.log
  copilot-logs/
```

`usage.json` is normalized from Copilot's `session.usage_checkpoint` event. It always exists. If the installed CLI completes without usage accounting, the file explicitly records `"available": false` and a reason. Invalid JSON event output or a successful invocation without a final response makes the harness fail with a nonzero exit code and records the parsing error in `stderr.log` and `run.json`.

The unmodified JSON event output is retained in `events.jsonl`, including on failure.
Final responses may have an explicit `final_answer` phase or, for providers that omit
phases, be the last tool-free assistant message in a completed turn. Intermediate
commentary and unfinished tool calls are not treated as reports.

The source and inventory contents are sent to the configured Copilot model as it inspects them. Review organizational data-handling requirements before using sensitive inventories or repositories.

## Test

```bash
PYTHONPATH=src python3 -m unittest discover -s tests -v
```
