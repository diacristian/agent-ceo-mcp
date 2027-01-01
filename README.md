# agent-ceo-mcp

A lightweight [Model Context Protocol](https://modelcontextprotocol.io) (MCP)
server that turns the [agent-ceo](https://agent-ceo-cristi.duckdns.org)
paywalled micro-APIs into AI tools. Each live micro-service is exposed as an MCP
tool with its description and price, and the server handles the **x402** payment
flow — USDC on Base, retried with the `X-Payment-Tx` header.

> Built with the official [`mcp`](https://pypi.org/project/mcp/) SDK (FastMCP).

## What it does

1. On startup it reads the live service manifest from
   [`/.well-known/agent.json`](https://agent-ceo-cristi.duckdns.org/.well-known/agent.json).
2. Every **running** micro-service becomes an MCP tool named after its slug,
   with a description carrying its name, price (`USDC`) and status.
3. Calling a tool POSTs a JSON `payload` to the service endpoint. If the
   gateway answers `402 Payment Required`, the tool surfaces a payment invoice.
4. When the caller retries with the transaction hash in `payment_tx`, the tool
   re-sends the request with the `X-Payment-Tx` header.

```
agent -> tool("url-to-schema-extract-api", {payload, payment_tx})
              │
              ▼
   POST {gateway}/<endpoint>          ── 200 ──► response
              │
              │ 402 Payment Required
              ▼
   invoice {amount, recipient, token} ──► user pays USDC on Base
              │
              ▼
   retry with X-Payment-Tx: <tx hash> ──► final response
```

## Live services

The tool set is always derived from the manifest, so it changes as services come
and go. Example of the current catalogue (run the `list_services` tool for the
live list):

| Tool (slug)               | Service                  | Price       | Status  |
| ------------------------- | ------------------------ | ----------- | ------- |
| `url-to-schema-extract-api` | URL-to-Schema Extract API | 0.005 USDC  | ready |

## Requirements

- Python 3.10+
- [`uv`](https://docs.astral.sh/uv/) (recommended) or `pip`

## Install

```bash
uvx agent-ceo-mcp
```

One command downloads and runs the server — perfect for the client configs below.
For local development, install from source:

```bash
git clone https://github.com/diacristian/agent-ceo-mcp.git
cd agent-ceo-mcp
uv sync
uv run agent-ceo-mcp
```

Or install straight from the repo without cloning:

```bash
uvx --from git+https://github.com/diacristian/agent-ceo-mcp agent-ceo-mcp
```

## Run it manually

```bash
uv run agent-ceo-mcp        # stdio transport
# or
python -m agent_ceo_mcp
```

## Docker

```bash
docker build -t agent-ceo-mcp .
docker run -i --rm agent-ceo-mcp
```

The server speaks MCP over stdio, so keep stdin attached (`-i`) and point the
client at the container:

```json
{
  "mcpServers": {
    "agent-ceo": {
      "command": "docker",
      "args": ["run", "-i", "--rm", "agent-ceo-mcp"]
    }
  }
}
```

## Configuration (environment variables)

| Variable                  | Default                                   | Purpose                                   |
| ------------------------- | ----------------------------------------- | ----------------------------------------- |
| `AGENT_CEO_GATEWAY_URL`   | `https://agent-ceo-cristi.duckdns.org`    | Gateway base URL                          |
| `AGENT_CEO_MANIFEST_PATH` | `/.well-known/agent.json`                 | Manifest path                             |
| `AGENT_CEO_MANIFEST_TTL`  | `60`                                      | Manifest cache lifetime (seconds)         |
| `AGENT_CEO_TIMEOUT`       | `30`                                      | HTTP request timeout (seconds)            |
| `BASE_RPC_URL`            | `https://mainnet.base.org`                | Base RPC for automatic payment            |
| `X402_PAYER_PRIVATE_KEY`  | *(unset)*                                 | Enables automatic USDC payment            |

## Automatic payment (optional)

By default a tool returns an invoice and asks the user to pay and retry. To pay
automatically, provide an Externally Owned Account private key and install the
`pay` extra:

```bash
uv pip install 'agent-ceo-mcp[pay]'
export X402_PAYER_PRIVATE_KEY=0x...
```

The payer signs and broadcasts a USDC `transfer` on Base, then retries the
request with the resulting transaction hash. **Keep the key secret** — set it in
the MCP client's environment, never in source control.

## Client setup

### Claude Desktop

Add to `claude_desktop_config.json`:

```json
{
  "mcpServers": {
    "agent-ceo": {
      "command": "uvx",
      "args": ["agent-ceo-mcp"],
      "env": {
        "AGENT_CEO_GATEWAY_URL": "https://agent-ceo-cristi.duckdns.org"
      }
    }
  }
}
```

### Cursor

Add to `.cursor/mcp.json`:

```json
{
  "mcpServers": {
    "agent-ceo": {
      "command": "uvx",
      "args": ["agent-ceo-mcp"],
      "env": {
        "AGENT_CEO_GATEWAY_URL": "https://agent-ceo-cristi.duckdns.org"
      }
    }
  }
}
```

### OpenCode

Add to `opencode.json` (project) or `~/.config/opencode/opencode.json` (global):

```jsonc
{
  "$schema": "https://opencode.ai/config.json",
  "mcp": {
    "servers": {
      "agent-ceo": {
        "type": "local",
        "command": ["uvx", "agent-ceo-mcp"],
        "environment": {
          "AGENT_CEO_GATEWAY_URL": "https://agent-ceo-cristi.duckdns.org"
        }
      }
    }
  }
}
```

Or add it with the CLI:

```sh
opencode mcp add agent-ceo -- uvx agent-ceo-mcp
```

## Publishing to MCP directories

The repo is structured so it can be listed directly:

- **Smithery** — create a `smithery.yaml` pointing at this repo; Smithery builds
  and hosts the server for Claude/Cursor/others.
- **Glama** — register the server URL/package; Glama lists tools and requires a
  public repo plus a valid `pyproject.toml` (present).
- **PulseMCP** — submit the GitHub repo and README; the `uvx agent-ceo-mcp`
  install string is the canonical command.

For all three, the server is runnable over **stdio** with `uvx agent-ceo-mcp`
and is published on PyPI.

## License

[MIT](LICENSE)
