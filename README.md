# EtherGPT

Use ChatGPT to work on a Mac or Linux machine (including a VPS). Run terminal commands and manage files from ChatGPT, or connect existing MCP servers through a single [OpenAI Secure MCP Tunnel](https://github.com/openai/tunnel-client). It runs on your machine; no public port or reverse proxy is needed.

[Setup guide](docs/SETUP.md) · [Security](SECURITY.md) · [Releases](https://github.com/etherman-os/EtherGPT/releases)

![Tests](https://github.com/etherman-os/EtherGPT/actions/workflows/test.yml/badge.svg) [![MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

## Install

You'll need macOS 13+ or Linux, Python 3.11+, [uv](https://docs.astral.sh/uv/) and a ChatGPT account with custom MCP access. Create a tunnel in [OpenAI Platform](https://platform.openai.com/settings/organization/tunnels) first.

```sh
git clone https://github.com/etherman-os/EtherGPT.git
cd EtherGPT
./install.sh
ethergpt setup
ethergpt
```

The installer sets up the official tunnel client and, on macOS, a menu-bar app. Enter your tunnel ID and runtime key in the setup wizard. In ChatGPT, enable developer mode, create a custom plugin, choose **Tunnel** as the connection type and select your tunnel.

See the [setup guide](docs/SETUP.md) for platform-specific installation and troubleshooting.

## Add MCP servers

Register a local STDIO server or a remote Streamable HTTP endpoint:

```sh
ethergpt mcp add fetch -- uvx mcp-server-fetch
ethergpt mcp add-url context7 https://mcp.context7.com/mcp
ethergpt mcp list
```

ChatGPT can discover and call newly registered MCPs without refreshing the plugin. Direct tool exposure is also available, but requires a restart and action refresh. EtherGPT forwards native MCP content, including images and audio as well as resources.

For GitHub access on a dedicated VPS, see [GitHub MCP and private repositories](docs/GITHUB-MCP.md).

## Manage EtherGPT

```sh
ethergpt status
ethergpt doctor
ethergpt update
ethergpt off
ethergpt on
ethergpt ui
```

The dashboard runs at `http://127.0.0.1:8766/ui`. Unlock it with `~/.config/ethergpt/secrets/dashboard.key`. On a VPS, use SSH port forwarding to reach it.

## Access and security

Full mode gives ChatGPT the permissions of the EtherGPT service account, including arbitrary shell commands and file deletion. On a root VPS, that means root access. Scoped mode restricts host file access and disables arbitrary shell commands; it is not an OS sandbox for child MCPs.

Keep the gateway on loopback and protect the tunnel and dashboard keys. Only register MCP servers you trust. Read [SECURITY.md](SECURITY.md) before enabling full access.

## Development

```sh
uv sync --locked --extra dev
uv run --locked --extra dev pytest
```

MIT licensed. EtherGPT is an independent project, not affiliated with OpenAI.
