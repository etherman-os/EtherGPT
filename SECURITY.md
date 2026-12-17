# Security

## Trust boundary

EtherGPT is intentionally capable of giving ChatGPT the permissions of the local EtherGPT process. In full mode this includes arbitrary shell execution and whole-host file access. That behavior is the product's explicit purpose, not a sandbox escape.

Treat all of these as trusted computing base:

- the ChatGPT account and workspace allowed to select the plugin;
- the OpenAI tunnel and its runtime credential;
- this EtherGPT installation;
- every registered child MCP package and remote MCP endpoint;
- the operating-system account running EtherGPT.

Do not run full mode on a shared machine or expose the loopback gateway through an additional public reverse proxy.

## Safer deployment options

- Use `--scoped-root` instead of full mode when whole-host access is unnecessary.
- Run the Linux service as an unprivileged dedicated user.
- Keep the gateway on `127.0.0.1` and use the outbound OpenAI Secure MCP Tunnel.
- Pin npm, Python, container, and binary versions for child MCPs.
- Store secrets through `env:VARIABLE` or `file:/path` references instead of literal registry values.
- Stop or disable EtherGPT when remote access is not wanted.

## Credentials

The OpenAI tunnel runtime key is stored in macOS Keychain or a mode-`0600` Linux file. Dashboard output redacts tunnel IDs, child environment variables, and HTTP headers. Support logs and terminal output may still contain secrets produced by commands or child MCPs; review them before sharing.

## Reporting a vulnerability

Open a private GitHub security advisory in the repository. Do not include active API keys, tunnel IDs, authentication headers, or private command output in a public issue.

## Local access in 0.2.0

Bind the gateway and tunnel health listener to 127.0.0.1. The managed tunnel
adds a private gateway header. Dashboard APIs use a separate key. Both keys
are randomly generated in the configuration directory under `secrets/` (0700)
as owner-only files (0600). The unlock page and minimal health probes remain
available without a key. Existing scripts calling /api/status require the
dashboard key in X-EtherGPT-Key. Use /readyz for basic monitoring.

For rotation, stop the service, move the affected .key file to protected
storage and start the service again. Full access still allows the operating
system account and its tools to read these files. Scoped mode disallows
registry changes over MCP. Existing child tools retain their own permissions.
