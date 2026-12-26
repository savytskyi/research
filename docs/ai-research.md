# AI Research

Ask questions about the data on your installation, in two ways:

- **AI Chat** in the dashboard, with your own API key or a model on your computer.
- **An MCP server** for other AI applications, such as Claude Code, Codex or Cursor. It needs no provider key.

Both use the same read-only tools ([`backend/research_ai/tools`](../backend/research_ai/tools)). The tools search the
dataset catalog, read stored data and calculate. A model never calculates seasonal averages, percentiles or
correlations itself. Nothing can place orders, change settings, run collectors or write data.

The rest of the application works the same when both are off or unconfigured. The AI process starts on first use and
exits after 15 idle minutes.

## Set up the chat

Settings need the [administrator password](disaster-recovery.md#administrator-password).

1. Open Administration → AI Research.
2. Enable a provider, save its API key and choose Test. The test sends one small request.
3. Open AI Research and ask a question.

| Provider | Setup |
| --- | --- |
| Anthropic, OpenAI, Google Gemini, OpenRouter | API key |
| Ollama | Install a model that supports tools. The default address is `http://127.0.0.1:11434/v1`. |
| OpenAI-compatible | Address of the endpoint (LM Studio, vLLM, llama.cpp and others), with a key if it needs one |

Keys are stored with the application's other encrypted settings, or read from `ANTHROPIC_API_KEY`, `OPENAI_API_KEY`,
`GEMINI_API_KEY`, `OPENROUTER_API_KEY` and `AI_COMPATIBLE_API_KEY`. A key is used only after you enable its provider.
The dashboard, logs, tools and MCP clients never
receive them. Your provider bills you for its use. The chat shows token counts, and an estimated cost where prices are
known.

A model must support tool calling to read data. Type any model ID that the list does not show.

Conversations are stored in `state/research_ai` and deleted after 180 days without use by default. Everyone who can
open the dashboard can read and use the chat, as with the rest of the dashboard.

## Connect an MCP client

Enable the MCP server under Administration → AI Research and create a token for each client. A token is shown once and
can be revoked or given an expiry date. Its access is one of:

| Access | Allows |
| --- | --- |
| Coverage and status only | Catalog, coverage, freshness and collector health |
| Data | The above and data values |
| Data and read-only SQL | The above and `execute_readonly_sql` |

The endpoint is `/mcp` on the dashboard's address, for example `http://127.0.0.1:5310/mcp`, or `/oil/mcp` when
`SR_WEB_BASE=/oil/`. It speaks Streamable HTTP and accepts connections from private addresses only.

**Claude Code**

```sh
claude mcp add --transport http savytskyi-research http://HOST:5310/mcp \
  --header "Authorization: Bearer YOUR_TOKEN"
```

**Codex**, in `~/.codex/config.toml`. Export the token in `SAVYTSKYI_MCP_TOKEN` before starting Codex.

```toml
[mcp_servers.savytskyi-research]
url = "http://HOST:5310/mcp"
bearer_token_env_var = "SAVYTSKYI_MCP_TOKEN"
```

**Cursor**, in `~/.cursor/mcp.json`:

```json
{
  "mcpServers": {
    "savytskyi-research": {
      "url": "http://HOST:5310/mcp",
      "headers": { "Authorization": "Bearer ${env:SAVYTSKYI_MCP_TOKEN}" }
    }
  }
}
```

**Claude Desktop** opens remote connectors from Anthropic's cloud, so it cannot reach a private address. Let it start
the server over standard input and output instead, in `claude_desktop_config.json`. Use `ssh` when the installation is
on another computer:

```json
{
  "mcpServers": {
    "savytskyi-research": {
      "command": "ssh",
      "args": ["HOST", "cd /path/to/savytskyi-research && .venv/bin/python -m backend.research_ai mcp"]
    }
  }
}
```

On the same computer, use `"command": "/bin/sh"` and `"args": ["-c", "cd /path/to/savytskyi-research && .venv/bin/python -m backend.research_ai mcp"]`.
Your account on that computer is the credential, so no token is needed. The web server must be running.
Clients may start `ssh` without your environment. If your key is only in the SSH agent, pass `SSH_AUTH_SOCK` in the
entry's `env`, or name the key with `-i`.

**ChatGPT** also connects from its own cloud and needs a public HTTPS address. A private installation cannot be used
with it. Publishing the endpoint needs a reverse proxy with its own sign-in and is not supported here.

**Other clients** that support Streamable HTTP with a custom header use the same address and token. Tokens can also be
managed with `python -m backend.research_ai token create|list|revoke`, and settings with
`python -m backend.research_ai set NAME VALUE`, for example `set mcp_enabled true`.

Tool calls of MCP clients are recorded with client, arguments, duration and withheld providers, and are listed in the
settings page. Each client can make 60 calls a minute by default. Plain HTTP does not encrypt the token: use it on a
trusted network, or through SSH or an HTTPS proxy.

## What leaves your installation

You are responsible for the terms of the data you collect. Some licenses do not allow sharing it with a third party,
which includes an AI provider.

| Use | Data that the model receives |
| --- | --- |
| Local model (Ollama or an endpoint you mark as local) | Everything the tools return. Nothing leaves your network. |
| External provider, or an MCP token for external AI | Values of providers whose terms were verified to permit it, plus those you allow |
| MCP token for a local model | Everything the tools return. Choose it only when the client's model runs on your network. |

The verified providers come from [`config/data_providers.json`](../config/data_providers.json). For all others the tools say which provider was
withheld. Names, coverage, dates and collector health stay available. In the chat, withheld results are still shown on
your screen. Allow a provider under Data disclosure only when your agreement with it permits this use.

Unmarked data from several providers counts as restricted. The distribution contains no market data.

## Tools

| Purpose | Tools |
| --- | --- |
| Discover | `search_datasets`, `describe_dataset`, `search_instruments` |
| Coverage and health | `get_data_coverage`, `get_data_freshness`, `get_collection_status`, `get_recent_gaps` |
| Order book archives | `get_orderbook_coverage`, `get_orderbook_statistics`, `get_depth_archive_coverage` |
| Time series | `query_timeseries`, `analyze_series`, `compare_series`, `create_chart` |
| Markets | `get_inventories`, `get_positioning`, `get_market_snapshot`, `get_volatility_ranking`, `get_options_chain`, `get_market_signals`, `get_economic_calendar` |
| Tables and views | `query_dataset`, `aggregate_data`, `execute_readonly_sql`, `get_research_view` |

Installed plugins add tools named `plugin_<plugin>_<tool>`. They appear when the plugin is enabled and disappear when
it is disabled or removed. See [Plugins](plugins.md#research-tools).

New tables of a managed database appear when a rule in
[`config/research_catalog.json`](../config/research_catalog.json) approves them. The first matching rule wins, and a
rule with no providers excludes the table. Published energy series, sources and collectors come from their existing
registries and need no entry.

### Coverage terms

- *Calendar span* is the time from the first to the last date. *Recorded dates* counts the dates with data.
- *Recorded hours* counts time with data and does not mean that the capture was continuous.
- *Exchange-days* add up the dates of each exchange. *Unique dates* counts each date once.
- *Levels per side* are observed in the archive. They can differ from the configured depth.

## Example questions

- How do the latest U.S. crude inventories compare with their five-year seasonal average?
- How extreme is speculative positioning in crude oil compared with its history?
- Which instruments have an implied volatility percentile above 80?
- What is the correlation between Bitcoin, gold and Nasdaq over the last 90 days?
- How many days of Bitcoin order book data do I have across exchanges, and how many levels per side?
- Which collectors are failing or stale?

## Security

- The AI process listens on a private socket. The web server forwards requests to it and applies the same network,
  host and cross-site checks as for the dashboard.
- Tools read databases through read-only snapshots, in a separate process without credentials in its environment. It is
  stopped at its time limit or when you stop the answer.
- SQL is limited to one `SELECT` over approved tables. The query is parsed and every table, function and statement type
  is checked. The engine also runs without file access, extensions and configuration changes, and with limits on
  memory, time, rows and bytes. Settings, portfolio, ingestion and other private tables are not available.
- There is no shell, code execution or file access.
- Titles, incident reports and other text from publishers can contain instructions meant for a model. The model is told
  to treat them as data. No tool can change anything or send data elsewhere, and the chat does not load images or run
  HTML from an answer.

## Limits

- An answer is limited to 20 tool calls, 14 model responses and 600,000 tokens by default. At most three answers run
  at a time.
- Models make mistakes. Open a tool step to check the values behind an answer.
- Order book liquidity is measured from the levels that were recorded. Where the book ends inside the requested range,
  the result is a lower bound and says so.
- Option chains are the latest stored snapshots. The tools never request data from a broker.
- The first order book coverage question reads the whole archive and can take over a minute. Completed days are then
  cached in `state/research_ai/book-coverage`.

## Troubleshooting

"AI Research could not start" means that the Python packages are missing. Update them as described in
[Installation](installation.md), then try again.
