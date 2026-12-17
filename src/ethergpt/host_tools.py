from __future__ import annotations

import asyncio
import codecs
import os
import platform
import signal
import stat
import time
import uuid
from pathlib import Path
from typing import Any

from fastmcp import FastMCP
from mcp.types import ToolAnnotations

from .config import resolve_access_path


class _Preview:
    """Keep both ends of a UTF-8 stream while draining it to EOF."""

    def __init__(self, limit: int):
        self.limit = max(1, limit)
        self.head = self.tail = ""
        self.total = 0
        self.decoder = codecs.getincrementaldecoder("utf-8")("replace")

    def feed(self, chunk: bytes) -> None:
        text = self.decoder.decode(chunk, final=not chunk)
        self.total += len(text)
        count = max(0, self.limit - len(self.head))
        self.head += text[:count]
        if len(text) > count:
            self.tail = (self.tail + text[count:])[-self.limit:]

    def result(self) -> tuple[str, bool]:
        if self.total <= self.limit:
            return self.head, False
        marker = "\n... [TRUNCATED] ...\n"
        if self.limit <= len(marker) + 1:
            return self.head, True
        left = (self.limit - len(marker)) // 2
        right = self.limit - len(marker) - left
        return self.head[:left] + marker + (self.head + self.tail)[-right:], True


async def _capture(process: asyncio.subprocess.Process, limit: int, timeout: int):
    async def drain(stream: asyncio.StreamReader) -> tuple[str, bool]:
        preview = _Preview(limit)
        while chunk := await stream.read(65536):
            preview.feed(chunk)
        preview.feed(b"")
        return preview.result()

    assert process.stdout is not None and process.stderr is not None
    readers = asyncio.gather(drain(process.stdout), drain(process.stderr), process.wait())
    timed_out = False
    try:
        await asyncio.wait_for(asyncio.shield(readers), timeout)
    except (asyncio.TimeoutError, asyncio.CancelledError) as exc:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        try:
            await asyncio.wait_for(asyncio.shield(readers), 5)
        except asyncio.TimeoutError:
            readers.cancel()
            await asyncio.gather(readers, return_exceptions=True)
            raise TimeoutError("Process left output streams open") from exc
        if isinstance(exc, asyncio.CancelledError):
            raise
        timed_out = True
    stdout, stderr, _ = readers.result()
    return stdout, stderr, timed_out


def register_host_tools(mcp: FastMCP, config: dict[str, Any]) -> None:
    access = config["access"]
    max_output = int(access.get("max_output_chars", 120_000))
    max_read = int(access.get("max_read_chars", 250_000))
    max_timeout = int(access.get("max_timeout_seconds", 900))
    processes: dict[str, dict[str, Any]] = {}

    def require_full_access_acknowledgement() -> None:
        if access.get("mode") == "full" and not access.get(
            "acknowledged_full_access", False
        ):
            raise PermissionError(
                "Full host access has not been acknowledged. Run `ethergpt setup` "
                "or open the local EtherGPT dashboard."
            )

    def require_shell_access() -> None:
        require_full_access_acknowledgement()
        if access.get("mode") != "full":
            raise PermissionError(
                "Arbitrary shell commands are disabled in scoped mode. "
                "Use the path-scoped file tools or switch to acknowledged full access."
            )

    @mcp.tool(
        annotations=ToolAnnotations(
            title="Host information",
            readOnlyHint=True,
            destructiveHint=False,
            idempotentHint=True,
            openWorldHint=False,
        )
    )
    def host_info() -> dict[str, Any]:
        """Return operating-system, identity, working-directory and access-mode details."""
        return {
            "hostname": platform.node(),
            "platform": platform.platform(),
            "python": platform.python_version(),
            "uid": os.geteuid(),
            "gid": os.getegid(),
            "cwd": os.getcwd(),
            "access_mode": access.get("mode"),
            "allowed_roots": access.get("allowed_roots", []),
            "max_timeout_seconds": max_timeout,
        }

    @mcp.tool(
        annotations=ToolAnnotations(
            title="Execute shell command",
            readOnlyHint=False,
            destructiveHint=True,
            idempotentHint=False,
            openWorldHint=True,
        )
    )
    async def host_exec(
        command: str,
        cwd: str | None = None,
        timeout_seconds: int = 120,
    ) -> dict[str, Any]:
        """Execute an arbitrary Bash command with the gateway process privileges.

        This intentionally provides full development and administration capability.
        Commands may install packages, edit repositories, run tests, manage services,
        or delete data. Use cwd to select a working directory.
        """
        require_shell_access()
        timeout = max(1, min(int(timeout_seconds), max_timeout))
        resolved_cwd = str(resolve_access_path(config, cwd)) if cwd else None
        started = time.monotonic()
        try:
            process = await asyncio.create_subprocess_shell(
                command,
                cwd=resolved_cwd,
                executable="/bin/bash",
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                start_new_session=True,
            )
        except Exception as exc:
            return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
        (stdout, stdout_truncated), (stderr, stderr_truncated), timed_out = await _capture(
            process, max_output, timeout
        )
        return {
            "ok": process.returncode == 0 and not timed_out,
            "exit_code": process.returncode,
            "timed_out": timed_out,
            "duration_ms": round((time.monotonic() - started) * 1000),
            "cwd": resolved_cwd or os.getcwd(),
            "stdout": stdout,
            "stderr": stderr,
            "stdout_truncated": stdout_truncated,
            "stderr_truncated": stderr_truncated,
        }

    @mcp.tool(
        annotations=ToolAnnotations(
            title="Read text file",
            readOnlyHint=True,
            destructiveHint=False,
            idempotentHint=True,
            openWorldHint=False,
        )
    )
    def host_read_file(path: str, max_chars: int | None = None) -> dict[str, Any]:
        """Read a text or UTF-8-decodable file from the host."""
        require_full_access_acknowledgement()
        resolved = resolve_access_path(config, path)
        limit = min(max_read, max(1, int(max_chars or max_read)))
        preview = _Preview(limit)
        with resolved.open("rb") as handle:
            size = os.fstat(handle.fileno()).st_size
            if size > limit * 8:
                preview.feed(handle.read(limit * 4))
                handle.seek(-limit * 4, os.SEEK_END)
                preview.feed(handle.read(limit * 4))
            else:
                preview.feed(handle.read(limit * 8 + 1))
        preview.feed(b"")
        content, truncated = preview.result()
        return {
            "path": str(resolved),
            "size_bytes": size,
            "content": content,
            "truncated": truncated,
        }

    @mcp.tool(
        annotations=ToolAnnotations(
            title="Write text file",
            readOnlyHint=False,
            destructiveHint=True,
            idempotentHint=True,
            openWorldHint=False,
        )
    )
    def host_write_file(
        path: str, content: str, create_parents: bool = True
    ) -> dict[str, Any]:
        """Write UTF-8 text, replacing an existing file if present."""
        require_full_access_acknowledgement()
        resolved = resolve_access_path(config, path)
        if create_parents:
            resolved.parent.mkdir(parents=True, exist_ok=True)
        resolved.write_text(content, encoding="utf-8")
        return {
            "ok": True,
            "path": str(resolved),
            "bytes_written": len(content.encode("utf-8")),
        }

    @mcp.tool(
        annotations=ToolAnnotations(
            title="Replace text in file",
            readOnlyHint=False,
            destructiveHint=True,
            idempotentHint=False,
            openWorldHint=False,
        )
    )
    def host_replace_text(
        path: str,
        old_text: str,
        new_text: str,
        expected_replacements: int = 1,
    ) -> dict[str, Any]:
        """Replace an exact text block in a UTF-8 file and fail on an unexpected match count."""
        require_full_access_acknowledgement()
        resolved = resolve_access_path(config, path)
        content = resolved.read_text(encoding="utf-8")
        count = content.count(old_text)
        if count != expected_replacements:
            raise ValueError(
                f"Expected {expected_replacements} matches but found {count}; file was not changed"
            )
        updated = content.replace(old_text, new_text)
        resolved.write_text(updated, encoding="utf-8")
        return {
            "ok": True,
            "path": str(resolved),
            "replacements": count,
            "bytes_written": len(updated.encode("utf-8")),
        }

    @mcp.tool(
        annotations=ToolAnnotations(
            title="Start background process",
            readOnlyHint=False,
            destructiveHint=True,
            idempotentHint=False,
            openWorldHint=True,
        )
    )
    async def host_process_start(command: str, cwd: str | None = None) -> dict[str, Any]:
        """Start a long-running Bash command and return a process id for later reads or stop."""
        require_shell_access()
        resolved_cwd = str(resolve_access_path(config, cwd)) if cwd else None
        process = await asyncio.create_subprocess_shell(
            command,
            cwd=resolved_cwd,
            executable="/bin/bash",
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
            start_new_session=True,
        )
        process_id = uuid.uuid4().hex[:12]
        processes[process_id] = {
            "process": process,
            "command": command,
            "cwd": resolved_cwd or os.getcwd(),
            "started_at": int(time.time()),
            "output": bytearray(),
            "reader": None,
        }

        async def collect() -> None:
            assert process.stdout is not None
            while chunk := await process.stdout.read(8192):
                buffer = processes.get(process_id, {}).get("output")
                if isinstance(buffer, bytearray):
                    buffer.extend(chunk)
                    if len(buffer) > max_output * 4:
                        del buffer[: len(buffer) - max_output * 4]

            await process.wait()
            # Retain the newest 64 completed jobs without evicting live processes.
            finished = [key for key, entry in list(processes.items())
                        if entry.get("finished") is not None]
            processes[process_id]["finished"] = time.monotonic()
            for key in sorted(finished, key=lambda k: processes[k]["finished"])[:-63]:
                processes.pop(key, None)

        processes[process_id]["reader"] = asyncio.create_task(collect())
        return {
            "ok": True,
            "process_id": process_id,
            "pid": process.pid,
            "command": command,
            "cwd": processes[process_id]["cwd"],
        }

    @mcp.tool(
        annotations=ToolAnnotations(
            title="Read background process",
            readOnlyHint=True,
            destructiveHint=False,
            idempotentHint=True,
            openWorldHint=False,
        )
    )
    async def host_process_read(
        process_id: str, offset: int = 0, max_chars: int = 60_000
    ) -> dict[str, Any]:
        """Read accumulated output and current state for a background process."""
        entry = processes.get(process_id)
        if not entry:
            raise KeyError(f"Unknown process: {process_id}")
        process = entry["process"]
        data = bytes(entry["output"]).decode("utf-8", errors="replace")
        start = max(0, int(offset))
        limit = max(1, min(int(max_chars), max_output))
        output = data[start : start + limit]
        return {
            "process_id": process_id,
            "pid": process.pid,
            "running": process.returncode is None,
            "exit_code": process.returncode,
            "offset": start,
            "next_offset": start + len(output),
            "output": output,
            "truncated": start + len(output) < len(data),
        }

    @mcp.tool(
        annotations=ToolAnnotations(
            title="Stop background process",
            readOnlyHint=False,
            destructiveHint=True,
            idempotentHint=True,
            openWorldHint=False,
        )
    )
    async def host_process_stop(process_id: str) -> dict[str, Any]:
        """Terminate a background process group started by host_process_start."""
        require_full_access_acknowledgement()
        entry = processes.get(process_id)
        if not entry:
            raise KeyError(f"Unknown process: {process_id}")
        process = entry["process"]
        if process.returncode is None:
            try:
                os.killpg(process.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
            try:
                await asyncio.wait_for(process.wait(), timeout=5)
            except asyncio.TimeoutError:
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                await process.wait()
        return {"ok": True, "process_id": process_id, "exit_code": process.returncode}

    @mcp.tool(
        annotations=ToolAnnotations(
            title="List directory",
            readOnlyHint=True,
            destructiveHint=False,
            idempotentHint=True,
            openWorldHint=False,
        )
    )
    def host_list_files(path: str = ".", max_entries: int = 500) -> dict[str, Any]:
        """List direct children of a directory with type, size and mode metadata."""
        require_full_access_acknowledgement()
        resolved = resolve_access_path(config, path)
        limit = max(1, min(int(max_entries), 5_000))
        entries = []
        for child in sorted(resolved.iterdir(), key=lambda item: (not item.is_dir(), item.name.lower())):
            details = child.stat()
            entries.append(
                {
                    "name": child.name,
                    "path": str(child.resolve()),
                    "type": "dir" if child.is_dir() else "file",
                    "size_bytes": details.st_size,
                    "mode": stat.filemode(details.st_mode),
                }
            )
            if len(entries) >= limit:
                break
        return {"path": str(resolved), "entries": entries, "truncated": len(entries) >= limit}

    @mcp.tool(
        annotations=ToolAnnotations(
            title="Search files",
            readOnlyHint=True,
            destructiveHint=False,
            idempotentHint=True,
            openWorldHint=False,
        )
    )
    async def host_search(
        pattern: str, path: str = ".", glob: str | None = None, max_results: int = 500
    ) -> dict[str, Any]:
        """Search file contents with ripgrep and return matching lines."""
        require_full_access_acknowledgement()
        resolved = resolve_access_path(config, path)
        arguments = ["rg", "--line-number", "--color", "never", "--max-count", str(max_results)]
        if glob:
            arguments.extend(["--glob", glob])
        arguments.extend(["--", pattern, str(resolved)])
        try:
            process = await asyncio.create_subprocess_exec(
                *arguments,
                start_new_session=True,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
        except FileNotFoundError:
            return {"ok": False, "error": "ripgrep (rg) is not installed"}
        (output, truncated), (stderr, stderr_truncated), timed_out = await _capture(
            process, max_output, max_timeout
        )
        return {
            "ok": process.returncode in {0, 1},
            "exit_code": process.returncode,
            "matches": output,
            "truncated": truncated,
            "stderr": stderr,
            "stderr_truncated": stderr_truncated,
            "timed_out": timed_out,
        }
