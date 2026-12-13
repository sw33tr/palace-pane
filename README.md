# palace-pane

A small read-only control pane for a [MemPalace](https://github.com/MemPalace/mempalace) memory server.
One Python file and one HTML file: standard library only, no install, no build step.

## Run

```bash
cp config.example.json config.json   # set mcp_url to your MemPalace HTTP MCP endpoint
python3 server.py
```

Then open http://127.0.0.1:8790.

## What it shows

| View | Question it answers |
|---|---|
| Search | What does the memory know about X, and why did it rank this way? (meaning-only vs meaning + keywords, with scores) |
| Drift | Has memory drifted from reality? Recent writes per writer, facts that disagree, notes out of step with their source file, naming and filing problems, secrets stored by accident, content outside its wing. |
| Browse | What is in this wing or room? The drawer panel shows full text, details and the other chunks of the same source. |
| Facts | What is true now, and what was true before? (knowledge graph with superseded values) |
| Logstream | Which tasks between agents are open, stuck or done? Events grouped into threads, open loops first, artifacts readable. |
| Health | Is memory being written, and by whom? Writes per day, per wing, last diary entry per agent. |

## Rules it enforces

- Talks to the live MemPalace server only through MCP over HTTP; it never opens the palace files.
- Read-only: every call is checked against `READ_TOOLS` in `server.py`. No write, delete or mine tool is on the list.
- The bearer token is read from a file by the server process and is never sent to the browser.
- Binds to `127.0.0.1` only and refuses requests with a non-loopback Host header.

## Settings

`config.json` next to `server.py` (not in git), or environment variables, which win:

| Setting | Env | Default |
|---|---|---|
| `mcp_url` | `PANE_MCP_URL` | `http://127.0.0.1:8765/mcp` |
| `token_file` | `PANE_TOKEN_FILE` | `~/.mempalace/server/token` |
| `source_dirs` | | none: folders your notes are mined from, for the source-file check |
| `scope_rules` | | none: `[{"name", "wings": [...], "terms": [regex, ...]}]`, terms that should only appear in the named wings |
| port | `PANE_PORT` | `8790` |

## Not built on purpose

Graph and 3D views, editing, themes, a login screen. Write actions (acknowledge an event, supersede a fact)
are a possible later step.
