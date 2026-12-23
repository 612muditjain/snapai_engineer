# SnapAPI CLI (Reverse API Engineer Engine)

> **Turn websites into APIs.** Browse (or let an agent browse), and get a clean, typed client for the endpoints the site actually uses.

---

## How it works

1. You give it a website and a goal (`"fetch all Apple jobs"`).
2. A browser visits the site, either driven by you or by an AI agent.
3. Network traffic is captured to a HAR file.
4. Your configured model reads the traffic and writes a working API client in Python, JavaScript, TypeScript, Go, Java, C#, PHP, Ruby, C, or PowerShell.

---

## Install

```bash
uv tool install reverse-api-engineer   # or: pip install reverse-api-engineer
```

Requires Python 3.11+ on 64-bit Windows, Linux, or Apple Silicon macOS.

Agent mode (the default) captures through Node.js browser tooling (Playwright or Chrome DevTools MCP, or the `agent-browser` CLI). **Manual mode** drives a local Playwright browser via the `[manual]` extra:

```bash
uv tool install "reverse-api-engineer[manual]"   # or: pip install "reverse-api-engineer[manual]"
playwright install chromium
```

---

## Quick start

```bash
reverse-api-engineer
> fetch all apple jobs from their careers page

# Browser opens. Navigate, interact, close when done.
# -> ./scripts/apple_jobs_api/  (api_client.py, README.md, example_usage.py)
```

Cycle modes with **Shift+Tab**:

| Mode | What it does |
| --- | --- |
| `manual` | You drive the browser; AI generates the client from captured traffic. |
| `agent` | An AI agent drives capture autonomously (Playwright or Chrome MCP, or `agent-browser` CLI). |
| `engineer` | Re-run generation on a previous capture (`engineer <run_id>`). |

---

## Configuration

Settings live in `~/.reverse-api/config.json` and can be edited via `/settings` in the CLI:

```json
{
  "agent_provider": "chrome-mcp",
  "output_language": "python",
  "real_time_sync": true,
  "generate_cli": false,
  "generate_mcp": false,
  "sdk": "claude"
}
```

- **Supported SDKs:** `claude`, `opencode`, `codex`, `cursor`, `copilot`, `hermes`, `agy`, `antigravity`.
- **Supported Output Languages:** `python`, `javascript`, `typescript`, `go`, `java`, `csharp`, `php`, `ruby`, `c`, `powershell`.
- **Isolated Runs:** Enable `"isolated": true` (or `--isolated`) to strip credentials/tokens and run locally via Ollama (`isolated_model` + `allowed_origins`).

---

## CLI Commands

- `/model`, `/effort`, `/mode` — switch model, reasoning effort, and mode (`Shift+Tab`, `ctrl+e`).
- `/engineer [run_id]` — engineer a client from a previous HAR capture.
- `/settings` — edit SDK, agent provider, models, output language, and sync.
- `/history` & `/resume [run_id]` — inspect or resume past runs.
- `/output` (`ctrl+o`), `/open`, `/help`, `/new`, `/clear`, `/exit`.

Scriptable usage:

```bash
reverse-api-engineer agent --prompt "capture the public jobs api" --url https://example.com/jobs --json
reverse-api-engineer list --json
reverse-api-engineer show <run_id> --json
reverse-api-engineer run <run_id> --file api_client.py --no-interactive
```

---

## SnapAPI Web Server & Browser Extension

For the **SnapAPI** local REST API server (`/v1/{site_id}`), 7-day Admin Dashboard (`/admin`), cross-browser extension (`rae-extension/`), and standalone Windows executable (`SnapAPI.exe`), see the root [README.md](../README.md).

---

## License

MIT. See [LICENSE](LICENSE).
