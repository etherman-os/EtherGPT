from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastmcp import Client
from starlette.middleware import Middleware
from starlette.testclient import TestClient

from ethergpt import cli, gateway
from ethergpt.config import default_config, public_config, save_config
from ethergpt.local_auth import LocalAccess, local_key


def test_local_permissions_and_routes(tmp_path, monkeypatch):
    path = tmp_path / "config.json"
    save_config(default_config(), path)
    monkeypatch.setattr(gateway, "get_runtime_key", lambda: None)
    server = gateway.create_gateway(path)
    middleware = Middleware(LocalAccess, config=path, port=8766, mcp_path="/mcp")
    with TestClient(server.http_app(middleware=[middleware]), base_url="http://127.0.0.1:8766") as c:
        admin = {"X-EtherGPT-Key": local_key(path, "dashboard")}
        tunnel = {"X-EtherGPT-Key": local_key(path, "gateway")}
        assert admin != tunnel
        assert (tmp_path / "secrets/dashboard.key").stat().st_mode & 0o777 == 0o600
        assert c.get("/ui").status_code == 200
        assert c.get("/.well-known/oauth-protected-resource/mcp").status_code == 404
        assert c.get("/.well-known/oauth-protected-resource").status_code == 404
        assert "hostname" not in c.get("/readyz").json()
        assert c.get("/api/status").status_code == 403
        assert c.get("/api/status", headers=tunnel).status_code == 403
        assert c.post("/api/setup", json={}).status_code == 403
        assert c.get("/api/status", headers=admin).status_code == 200
        assert c.post("/mcp", headers=admin, json={}).status_code == 403
        assert c.post("/mcp", json={}).status_code == 403
        assert c.get("/api/status", headers={**admin, "Origin": "https://example.org"}).status_code == 403
        assert c.get("/api/status", headers={**admin, "Host": "example.org"}).status_code == 403


def test_local_key_rejects_unsafe_permissions(tmp_path):
    config = tmp_path / "config.json"
    local_key(config, "dashboard")
    (tmp_path / "secrets/dashboard.key").chmod(0o644)
    with pytest.raises(PermissionError):
        local_key(config, "dashboard")


@pytest.mark.parametrize("ready,expected", [("ready", 0), ("not_ready", 1), (None, 1)])
def test_cli_health(monkeypatch, tmp_path, ready, expected):
    path = tmp_path / "config.json"
    config = default_config()
    config["tunnel"]["tunnel_id"] = "tunnel_" + "c" * 32
    config["access"]["acknowledged_full_access"] = True
    save_config(config, path)
    monkeypatch.setattr(cli, "get_runtime_key", lambda: "test")
    monkeypatch.setattr(cli, "_http_json", lambda url: {"status": "ready"})
    monkeypatch.setattr(cli, "_http_health", lambda url: {"status": "live"} if url.endswith("healthz")
                        else ({"status": ready} if ready else None))
    assert cli.command_status(SimpleNamespace(config=str(path), json=False)) == expected


def test_public_config_hides_arguments():
    config = default_config()
    config["servers"]["test"] = {"command": ["x", "sensitive"], "url": "sensitive",
                                 "headers": {"secret": "sensitive"}, "env": {"KEY": "sensitive"}}
    assert "sensitive" not in str(public_config(config))


async def test_bounded_output_and_file(tmp_path):
    path = tmp_path / "config.json"
    config = default_config()
    config["access"].update(acknowledged_full_access=True, max_output_chars=200, max_read_chars=200)
    save_config(config, path)
    target = tmp_path / "large"
    target.write_text("hello" + "ö" * 500000 + "end")
    async with Client(gateway.create_gateway(path)) as client:
        result = await client.call_tool("host_exec", {"command": f"cat '{target}'; cat '{target}' >&2"})
        read = await client.call_tool("host_read_file", {"path": str(target)})
        for value in [result.data["stdout"], result.data["stderr"], read.data["content"]]:
            assert len(value) <= 200 and value.startswith("hello") and value.endswith("end")
        assert read.data["size_bytes"] == target.stat().st_size
        timed = await client.call_tool("host_exec", {"command": "printf start; sleep 15", "timeout_seconds": 1})
        assert timed.data["timed_out"] and timed.data["stdout"] == "start"


async def test_unconfirmed_reads_and_scoped_registration(tmp_path):
    path = tmp_path / "config.json"
    config = default_config()
    save_config(config, path)
    async with Client(gateway.create_gateway(path)) as c:
        result = await c.call_tool("host_read_file", {"path": str(path)}, raise_on_error=False)
        assert result.is_error
    config["access"].update(mode="scoped", allowed_roots=[str(tmp_path)])
    save_config(config, path)
    async with Client(gateway.create_gateway(path)) as c:
        result = await c.call_tool("mcp_add_stdio", {"server_name": "fixture", "command": ["echo"]},
                                   raise_on_error=False)
        assert result.is_error


async def test_failed_client_is_replaced_without_replay(monkeypatch):
    pool = gateway.ChildClientPool()
    clients = [AsyncMock(), AsyncMock()]
    created = []
    def new_client(*args, **kwargs):
        created.append(clients[len(created)])
        return created[-1]
    monkeypatch.setattr(gateway, "Client", new_client)
    server = {"type": "stdio", "command": ["test"]}
    with pytest.raises(ConnectionError):
        async with pool.connect("demo", server) as first:
            assert first is clients[0]
            raise ConnectionError()
    assert len(created) == 1
    clients[0].__aexit__.assert_awaited_once()
    async with pool.connect("demo", server) as second:
        assert second is clients[1]
    await pool.close()
