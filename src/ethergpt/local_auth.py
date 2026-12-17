"""Separate the local dashboard from the authenticated tunnel transport."""
from __future__ import annotations

import hmac
import os
import secrets
import stat
from pathlib import Path

from starlette.datastructures import Headers
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send


def local_key(config: Path, purpose: str) -> str:
    directory = config.parent / "secrets"
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = directory.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
        raise PermissionError(f"Expected a private secrets directory (0700): {directory}")
    path = directory / f"{purpose}.key"
    try:
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError:
        pass
    else:
        with os.fdopen(fd, "w") as handle:
            handle.write(secrets.token_hex(32) + "\n")
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)) as handle:
        info = os.fstat(handle.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
            raise PermissionError(f"Expected an owner-only key (0600): {path}")
        key = handle.read(128).strip()
    if len(key) != 64 or not all(c in "0123456789abcdef" for c in key):
        raise ValueError(f"Invalid local key: {path}")
    return key


class LocalAccess:
    """Only minimal health probes and the locked UI are public on loopback."""

    def __init__(self, app: ASGIApp, *, config: Path, port: int, mcp_path: str):
        self.app = app
        self.hosts = {f"{h}:{port}" for h in ("localhost", "127.0.0.1")}
        self.mcp_path = mcp_path.rstrip("/")
        self.dashboard = local_key(config, "dashboard")
        self.tunnel = local_key(config, "gateway")

    async def __call__(self, scope: Scope, receive: Receive, send: Send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        headers = Headers(scope=scope)
        host = headers.get("host", "").lower()
        origin = headers.getlist("origin")
        path = scope["path"]
        public = scope["method"] == "GET" and path in {"/healthz", "/readyz", "/ui"}
        tunnel = path.rstrip("/") == self.mcp_path
        supplied = headers.getlist("x-ethergpt-key")
        expected = self.tunnel if tunnel else self.dashboard
        if (host not in self.hosts or len(headers.getlist("host")) != 1
                or (origin and origin != [f"http://{host}"])):
            response = JSONResponse({"error": "Invalid host or origin"}, status_code=403)
        elif scope["method"] == "GET" and path.startswith("/.well-known/"):
            # No OAuth metadata is published. A 403 here aborts tunnel startup.
            response = JSONResponse({"error": "Not found"}, status_code=404)
        elif not public and (
            len(supplied) != 1 or not hmac.compare_digest(supplied[0].encode(), expected.encode())
        ):
            response = JSONResponse({"error": "Local authentication required"}, status_code=403)
        elif not public and not tunnel and not path.startswith("/api/"):
            response = JSONResponse({"error": "Not found"}, status_code=404)
        else:
            # Keep local credentials out of tool contexts and forwarded requests.
            clean = [(k, v) for k, v in scope["headers"] if k.lower() != b"x-ethergpt-key"]
            return await self.app(dict(scope, headers=clean), receive, send)
        await response(scope, receive, send)
