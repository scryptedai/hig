# Use cases

hig is for a long local command whose own output is a bad status API. Wrap it once. Anything that can open the socket can ask how it is going.

Progress is read cheapest first: JSON fields (`progress`, `done`/`total`), then lines like `40%`, `3/10`, and tqdm redraws, then a decision model if those go stale. The model sees the caller's hint, the output tail, and process signals (CPU, RSS, write rate, silence). It answers phase, a coarse progress level, whether the program is waiting for input, and whether it is failing.

## An agent starts a job and comes back only when it matters

A migration, image build, install, or test suite should not hold the conversation until it exits. Re-reading the log to decide whether to keep waiting spends the turn on polling.

```bash
hig run --hint "migrates ~1200 rows, usually a few minutes" --watch 30 -- ./migrate.sh
hig wait <job> --until attention
```

`wait` returns on exit, or earlier when the job is waiting for input, stalled, or failing. A clean finish fires `on_exit`. The same two steps are the MCP tools `run_process` and `wait_process` (stdio server: `hig-mcp`).

Use `--no-pty` when stdout is machine-readable and a terminal would rewrite it. Password prompts and other questions need the default PTY.

## A command stops to ask a question

`sudo`, `gh auth`, `apt`, and an unexpected confirmation look like a slow job until something reads the terminal. The PTY is the process's controlling terminal, so the prompt is real and an answer can be typed in.

```bash
hig run --watch 15 -- ./deploy.sh
hig wait <job> --until attention
hig input <job> "yes"
```

With a decider configured, attention is the model's "waiting for input" (or stalled / failing). With no model, it falls back to a long silence plus idle CPU (`stall_after` in the config, 120 seconds by default).

## Several jobs, one board

```bash
hig
hig <job>
hig tail <job> -f
```

The bare command lists every job this daemon is tracking, with a one-line summary. Per-job hooks override the defaults in `config.toml`:

```toml
[hooks.on_attention]
cmd = "notify-send hig \"$PW_JOB needs attention\""

[hooks.on_exit]
url = "http://127.0.0.1:9000/hig"
```

`PW_EVENT`, `PW_JOB`, and `PW_EXIT_CODE` are set for a shell hook. The JSON payload is on stdin. A URL receives the same payload as a POST.

## A job that outlives the conversation

The daemon starts on first use and stays up. Each job keeps `~/.hig/jobs/<id>.sock`, speaking newline-delimited JSON-RPC. A later turn, another agent, or any program on this machine can ask:

```bash
echo '{"id":1,"method":"status"}' | socat - UNIX-CONNECT:$HOME/.hig/jobs/<id>.sock
```

That fits a backfill or a watcher you started and walked away from. The socket is local to the machine running the command. Methods on that socket are the same as the control socket (`status`, `output`, `wait`, `input`, `signal`), with the job id implied. `run` stays on the control socket, `~/.hig/hig.sock`.

## When the model is worth calling

Pass `--hint` when the program will not print a counter. "Full test suite, usually ~8 min" or "migrates ~1200 rows" is what the model has besides the tail and the process stats.

Jobs that already print a fraction and exit, or that finish in a few seconds, never need the model. Calls are skipped while explicit or heuristic progress is fresh (`stale_after`), and rate-limited per job (`min_interval`).
