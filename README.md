# hig - how's it going?

hig wraps a process and answers how it is going. Each job gets a Unix socket, a one-line status, and a hook when it exits or needs a person. A coding agent waits on that status instead of re-reading the log.

```bash
pip install '.[mcp]'          # add ,sage for Levanto Sage
hig setup
hig run --hint "migrates ~1200 rows, usually a few minutes" -- ./migrate.sh
hig wait <job> --until attention
```

The daemon starts on first use. `hig` with no arguments lists every job. `hig <job>` is that job's summary, and `-v` is the full JSON. `hig --help` and `hig help <command>` are the command reference. `man hig` is the manual, installed with the package.

## Setup

Install from this directory, or from a wheel. Python 3.11 or newer.

```bash
pip install .
pip install '.[mcp,sage]'     # MCP server, and the Levanto SDK
```

`hig setup` writes `~/.config/hig/config.toml`. In a terminal it asks which decision model to use. With no terminal and no flags it writes a config that uses no model: progress comes from the command's own output, and a long silence with idle CPU is attention.

```bash
hig setup
hig doctor
```

An agent passes flags and reads one JSON object. Nothing is prompted.

```bash
hig setup --backend none --json
hig setup --backend kev --json
hig setup --force --backend sage --api-key-env LEVANTO_API_KEY --json
hig setup --force --backend jev --base-url https://example.test --model jev-latest --json
hig doctor --json
```

The API key stays in the environment named in the file. `hig setup` will not put it in the config, and it will not replace an existing file unless `--force` is set. `HIG_CONFIG` chooses a different path. `HIG_SOCKET` overrides the socket for one command.

`hig doctor` reports the backend, whether the key is set, whether the `mcp` and `sage` extras are installed, and whether the daemon is already up. It does not start the daemon.

`config.example.toml` lists every backend: Kev, Strands Decider, Jev, any System One server (`POST /v1/systemone`), and Levanto Sage.

## Examples

Start a job and leave it. The id and the socket come back as JSON.

```bash
hig run --hint "full test suite, usually about 8 minutes" --watch 30 -- ./test.sh
```

Wait until it exits, or until it is stalled, failing, or waiting for input.

```bash
hig wait <job> --until attention
hig <job> -v
hig tail <job> -f
```

Answer a prompt. The process runs under a PTY, so the question is a real terminal prompt.

```bash
hig input <job> "yes"
```

Use `--no-pty` when stdout is machine-readable and a terminal would rewrite it. Password prompts need the default PTY.

Several jobs, one board:

```bash
hig
```

`hig history` is the last 20 finished jobs. `hig history <job>` is the last 40 lines from before it exited, and the entry ends with hig's report. If the process printed nothing, the entry is that report. When it is writing a log file, `hig` and `hig history` name the path. When the log is the process output, they say `log: this output`.

Any program on this machine can ask the job socket. `run` stays on the control socket, `~/.hig/hig.sock`.

```bash
echo '{"id":1,"method":"status"}' | socat - UNIX-CONNECT:$HOME/.hig/jobs/<id>.sock
```

A hook fires on exit and on attention. A URL is POSTed JSON. A command reads that JSON on stdin, with `PW_EVENT`, `PW_JOB`, and `PW_EXIT_CODE` set.

```toml
[hooks.on_attention]
cmd = "notify-send hig \"$PW_JOB needs attention\""
```

## Where the tokens go

A coding agent that backgrounds a build and then checks on it pays for the whole conversation again on every check. The log is the small part. The prefix is the bill.

hig is the wait in between. `wait_process` blocks inside the tool until the job exits or needs attention, and the tool result is one line: elapsed time, a fraction when one was found, the phase, and attention when that is set. The model does not run during the wait. The log stays out until the summary says the job failed or is asking a question. Then you read the tail once.

That is the case that matters:

- A migration, image build, install, or test suite the agent would otherwise peek at a few times.
- Several of those at once. One `hig` list, instead of opening a terminal file per job.
- A clean exit. The summary is the result. The success log never enters the conversation.
- A job that outlives the turn. The next turn asks the socket. It does not reconstruct state from a scrollback.

A command that already runs in the foreground and returns once was already a single tool result. hig still replaces a long success log with a line, and the tail is there when the exit code says to read it.

Sized against a heavy month of about 500 million coding-agent tokens, a handful of long commands and a few check-ins each is on the order of 30 million input tokens that stay out of the conversation. Each extra long command a day is about 4 million tokens a month. File reads, edits, and ordinary turns are untouched.

Register `hig-mcp` as a stdio server. The tools are `run_process`, `process_status`, `process_output`, `wait_process`, `send_input`, `stop_process`, `list_processes`, and `process_history`. `wait_process` is the one to call. `process_history` is the finished job, its last lines, and the log path. Polling `process_status` in a loop spends the tokens hig exists to save.

Agents load [.cursor/skills/hig/SKILL.md](.cursor/skills/hig/SKILL.md). It says to wait, and to read the log only when the job failed or is asking a question.

More of the operating pattern is in [USE_CASES.md](USE_CASES.md).

## Progress

The cheapest reading that is still fresh wins.

1. **Explicit.** JSON lines with `progress`, `percent`, or `done` / `total`.
2. **Heuristic.** Percentages, `x/y` counters, and tqdm bars, including `\r` redraws.
3. **Decision model.** Asked when the first two have gone stale. It sees the output tail, the caller's `--hint`, and process signals (CPU, RSS, write rate, silence). It answers four questions: phase, a five-level progress scale, waiting for input, and erroring. Calls are rate-limited per job (`stale_after`, `min_interval` in the config).

With a model configured, attention is waiting for input, stalled, or failing. With no model, attention is silence past `stall_after` together with idle CPU. Either way `on_attention` fires, and `hig wait <job> --until attention` returns.

Pass a hint when the program will not print a counter. `migrates ~1200 rows` or `full test suite, usually ~8 min` is what the model has besides the tail.

## Notes

- Signals go to the whole process group.
- If the daemon dies, jobs get SIGHUP when their PTY closes.
- The per-job socket speaks the same newline-delimited JSON-RPC as the control socket, with the job id implied.

## Tests

```bash
python -m unittest discover -s tests
```

## License

GNU General Public License v2. This repository is Scrypted’s GPLv2 Community Release of hig. See [LICENSE](LICENSE) and [NOTICE](NOTICE).

Copyright © 2026 Scrypted. Author: Tim Cotten (tcotten@scrypted.ai).
