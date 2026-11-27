---
name: hig
description: >-
  Run long commands through hig and wait until they exit or need attention,
  instead of polling logs. Use when starting or checking a build, install,
  test suite, migration, deploy, download, training run, or any process that
  may take more than a few seconds; when an agent would otherwise sleep, tail,
  or re-read terminal output; or when the user mentions hig, how's it going,
  process status, or the token cost of checking a job.
---

# hig - how's it going?

A long command is one `hig` job. Wait on it. Read the log only when the summary says it failed or is asking a question.

Checking a running job by reading its output resends the whole conversation. `hig wait` blocks inside the tool and returns one line.

## Run

```bash
hig doctor --json
hig run --hint "what it should accomplish, and about how long" --watch 30 -- <command>
hig wait <job> --until attention
```

`--until attention` returns on exit, on a prompt, on a stall, or on failure. The summary is the result. `--hint` is required when the command will not print a counter.

Then:

- Exit 0: done. Do not read the log.
- Attention or a non-zero exit: `hig tail <job>` once, or `hig <job> -v`. If it is waiting for input, `hig input <job> "the answer"`.
- Several jobs: `hig` with no arguments. Do not open a terminal file per job.

Use `--no-pty` when stdout must stay machine-readable. Leave the PTY on for password prompts and other questions.

## Do not

- Poll `hig status`, `process_status`, or a terminal file on a timer.
- Pipe the command through `tail` to see if it is still moving.
- Paste a successful build log into the conversation.

`wait_process` is the same wait over MCP (`hig-mcp`). The other tools are `run_process`, `process_status`, `process_output`, `send_input`, `stop_process`, and `list_processes`.

## Setup

`hig doctor --json` is the check. `ok: true` means run.

No config yet:

```bash
hig setup --backend none --json
```

`LEVANTO_API_KEY` is set and Sage should judge quiet jobs:

```bash
hig setup --force --backend systemone \
  --base-url https://api.levanto.ai \
  --model sage-latest \
  --api-key-env LEVANTO_API_KEY \
  --json
```

The key stays in the environment. `pip install 'hig[sage]'` is not the setup: the `levanto` package is not how this API is called. System One at `https://api.levanto.ai` is.

A daemon started without `LEVANTO_API_KEY` keeps that environment until it exits. Restart it from a shell where the variable is set.
