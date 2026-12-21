"""Tests for the generic todo MCP tools and their client wiring."""

import os

os.environ.setdefault("TODO_MCP_URL", "https://todo.test/mcp")
os.environ.setdefault("TODO_API_TOKEN", "ot_test")
os.environ.setdefault("NOTIFICATION_MODE", "off")

import pytest
from fastmcp import Client, FastMCP

from koemichi.integrations.todo import TodoClient
from koemichi.services.mcp import todo as todo_mcp_module
from koemichi.services.mcp.todo import mcp


def _fake_todo_mcp() -> FastMCP:
    """Build an in-process stand-in for a todo app's MCP tools."""
    fake = FastMCP("Fake Todo MCP")

    @fake.tool
    async def create_tasks(items: list[dict[str, object]]) -> dict[str, object]:
        return {
            "results": [
                {"id": f"id-{index}", "status": "created"}
                for index in range(len(items))
            ]
        }

    @fake.tool
    async def list_tasks(view: str = "all") -> dict[str, object]:
        return {"tasks": [], "view": view, "next_cursor": None}

    return fake


@pytest.mark.asyncio
async def test_mcp_server_registers_todo_tools() -> None:
    """Expose only the task creation and inbox listing operations over MCP."""
    async with Client(mcp) as client:
        tools = await client.list_tools()

    by_name = {tool.name: tool for tool in tools}
    assert set(by_name) == {"add_task", "list_tasks"}
    schema = by_name["add_task"].input_schema
    assert set(schema["properties"]) == {"title", "description", "due_date"}
    assert schema["required"] == ["title"]


@pytest.mark.asyncio
async def test_add_task_tool_creates_inbox_task(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Proxy the todo MCP server with no destination bound from config."""
    monkeypatch.setattr(
        todo_mcp_module,
        "get_configured_client",
        lambda: TodoClient(
            "https://todo.test/mcp",
            token="ot_test",
            transport=_fake_todo_mcp(),
            timezone_name="Europe/Berlin",
        ),
    )

    async with Client(mcp) as client:
        result = await client.call_tool(
            "add_task", {"title": "Buy milk", "due_date": "2026-03-14"}
        )

    assert result.data == {"results": [{"id": "id-0", "status": "created"}]}


@pytest.mark.asyncio
async def test_todo_tools_are_available_to_pydantic_ai_in_process() -> None:
    """Attach the importable FastMCP server to a pydantic-ai toolset directly."""
    from pydantic_ai.mcp import FastMCPClient, MCPToolset

    toolset = MCPToolset(FastMCPClient(mcp))
    async with toolset:
        names = [tool.name for tool in await toolset.list_tools()]

    assert names == ["add_task", "list_tasks"]


def test_configured_client_requires_full_configuration(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Fail fast when the todo integration is not configured."""
    monkeypatch.setattr(todo_mcp_module, "_configured_client", None)
    monkeypatch.setattr(todo_mcp_module, "TODO_MCP_URL", None)
    monkeypatch.setattr(todo_mcp_module, "TODO_API_TOKEN", "ot_test")

    with pytest.raises(RuntimeError, match="incomplete"):
        todo_mcp_module.get_configured_client()


def test_configured_client_uses_configured_mcp_url(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Build the client from TODO_MCP_URL verbatim, with no URL derivation."""
    built_urls: list[str] = []

    def fake_todo_client(url: str, **_: object) -> TodoClient:
        built_urls.append(url)
        # The cached placeholder is never invoked by this test.
        from typing import cast

        return cast(TodoClient, object())

    monkeypatch.setattr(todo_mcp_module, "_configured_client", None)
    monkeypatch.setattr(todo_mcp_module, "TODO_MCP_URL", "https://todo.test/mcp")
    monkeypatch.setattr(todo_mcp_module, "TODO_API_TOKEN", "ot_test")
    monkeypatch.setattr(todo_mcp_module, "TodoClient", fake_todo_client)

    todo_mcp_module.get_configured_client()

    assert built_urls == ["https://todo.test/mcp"]
