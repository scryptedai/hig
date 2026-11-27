# hig — how's it going?

Wrap any process. Get a Unix socket you can interrogate for status and output, a local
webhook (or shell hook) on completion, and progress estimates even when the tool never
reports any.

```
pip install -e '.[mcp]'            # add ,sage for Levanto Sage
hig run --hint "migrates ~1200 rows" -- ./migrate.sh
hig                                # how's everything going?
hig <job>                          # how's that one going? (-v for full JSON)
hig wait <job> --until attention
hig tail <job> -f
```

The daemon starts on first use. Every job gets its own socket (`~/.hig/jobs/<id>.sock`)
that speaks newline-delimited JSON-RPC, so anything can talk to it:

```
echo '{"id":1,"method":"status"}' | socat - UNIX-CONNECT:$HOME/.hig/jobs/<id>.sock
```

## How progress is found (cheapest first)

1. **Explicit**: JSON lines with `progress`, `percent`, or `done`/`total`-style fields.
2. **Heuristic**: percentages, `x/y` counters, tqdm bars (including `\r` redraws).
3. **Decision model**: only when 1 and 2 have nothing fresh. It gets the output tail, the
   caller's hint, and process signals (CPU, RSS, write rate, silence) and answers four typed
   questions: phase (choice), progress (5-level scale), waiting for input (yes/no), erroring
   (yes/no). Calls are rate-limited and cached per job.

Backends: Kev, Strands Decider, Jev, or any System One server (`/v1/systemone`), or
Levanto Sage through its SDK. See `config.example.toml`.

## Attention

With `watch` set (the MCP tool defaults to 30 s), the daemon checks each job for
"waiting for input", "stalled" and "failing", sets the attention state, and fires
`on_attention`. With no model configured it falls back to silence plus idle CPU.

## Agents

Register `hig-mcp` (stdio). Tools: `run_process`, `process_status`, `process_output`,
`wait_process`, `send_input`, `stop_process`, `list_processes`. `wait_process` blocks up to
the timeout, so agents don't need to poll.

## Notes

- Commands run under a PTY by default (the PTY is their controlling terminal, so password
  prompts work with `send_input`). Use `--no-pty` / `use_pty=False` for tools whose stdout
  is machine-readable; stderr is merged into the same stream.
- Signals go to the whole process group.
- If the daemon dies, jobs get SIGHUP when their PTY closes.

## Use cases

See [USE_CASES.md](USE_CASES.md) for the jobs this is meant to wrap: a long command an agent should not poll, a prompt that needs an answer, several jobs at once, and a job that outlives the conversation.

## Tests

```
python -m unittest discover -s tests
```
