"""Tests for the generic MCP-based todo client used by the todo workflow."""

import pytest
from fastmcp import FastMCP

from koemichi.integrations.todo import TodoClient, parse_due_date


def _fake_todo_mcp() -> tuple[FastMCP, list[list[dict[str, object]]]]:
    """Build an in-process stand-in for a todo app's MCP tools.

    The fake mimics the OpenTodo surface koemichi binds to: batch
    ``create_tasks`` taking an ``items`` array, and ``list_tasks`` with
    cursor pagination returning ``tasks`` whose titles live in
    ``untrusted_text``. Returns the server and the recorded
    ``create_tasks`` argument lists.
    """
    fake = FastMCP("Fake Todo MCP")
    create_calls: list[list[dict[str, object]]] = []

    @fake.tool
    async def create_tasks(
        items: list[dict[str, object]],
        client_request_id: str | None = None,
    ) -> dict[str, object]:
        create_calls.append(items)
        return {
            "results": [
                {"id": f"id-{index}", "status": "created"}
                for index in range(len(items))
            ]
        }

    @fake.tool
    async def list_tasks(
        view: str = "all",
        cursor: str | None = None,
        limit: int | None = None,
        timezone: str | None = None,
    ) -> dict[str, object]:
        if cursor is None:
            tasks: list[dict[str, object]] = []
            next_cursor: str | None = "cursor-2"
        else:
            tasks = [{"id": "7", "untrusted_text": {"title": "Pay rent"}}]
            next_cursor = None
        return {
            "tasks": tasks,
            "view": view,
            "cursor": cursor,
            "limit": limit,
            "timezone": timezone,
            "next_cursor": next_cursor,
        }

    return fake, create_calls


def _client(transport: object | None = None) -> TodoClient:
    """Build a client bound to the in-process fake MCP server."""
    if transport is None:
        transport, _ = _fake_todo_mcp()
    return TodoClient(
        "https://todo.test/mcp",
        token="ot_secret",
        transport=transport,
        timezone_name="Europe/Berlin",
    )


@pytest.mark.asyncio
async def test_add_task_creates_inbox_task_without_project() -> None:
    """Create a task with no project_id so it lands in the inbox."""
    fake, create_calls = _fake_todo_mcp()
    client = _client(fake)

    created = await client.add_task(
        "Buy milk", description="At the corner shop", due_date="2026-03-14"
    )

    assert created == {"results": [{"id": "id-0", "status": "created"}]}
    assert create_calls == [
        [
            {
                "title": "Buy milk",
                "description": "At the corner shop",
                "due": {"date": "2026-03-14"},
            }
        ]
    ]


@pytest.mark.asyncio
async def test_add_task_omits_unset_optional_fields() -> None:
    """Send only the title when no description or due date is given."""
    fake, create_calls = _fake_todo_mcp()
    client = _client(fake)

    await client.add_task("Buy milk")

    assert create_calls == [[{"title": "Buy milk"}]]


@pytest.mark.asyncio
async def test_add_task_requires_nonempty_title() -> None:
    """Reject a blank title before invoking the todo MCP server."""
    client = _client()

    with pytest.raises(ValueError, match="title"):
        await client.add_task("   ")


@pytest.mark.asyncio
async def test_list_tasks_scopes_to_inbox_and_passes_cursor() -> None:
    """List the inbox view and forward cursor/limit/timezone pagination."""
    client = _client()

    first = await client.list_tasks(limit=50)
    second = await client.list_tasks(cursor="cursor-2")
    assert isinstance(first, dict) and isinstance(second, dict)

    assert first["view"] == "inbox"
    assert first["limit"] == 50
    assert first["timezone"] == "Europe/Berlin"
    assert first["next_cursor"] == "cursor-2"
    assert second["tasks"] == [{"id": "7", "untrusted_text": {"title": "Pay rent"}}]
    assert second["next_cursor"] is None


@pytest.mark.asyncio
async def test_tool_failures_propagate() -> None:
    """Preserve todo MCP tool errors for worker retries."""
    fake = FastMCP("Fake Todo MCP")

    @fake.tool
    async def create_tasks(items: list[dict[str, object]]) -> dict[str, object]:
        raise RuntimeError("todo exploded")

    client = _client(fake)

    with pytest.raises(Exception, match="todo exploded"):
        await client.add_task("Buy milk")


def test_parse_due_date_accepts_dates_and_datetimes() -> None:
    """Normalize ISO dates to floating due payloads in the configured zone."""
    assert parse_due_date("2026-03-14", "Europe/Berlin") == {"date": "2026-03-14"}
    assert parse_due_date(" 2026-03-14 ", "Europe/Berlin") == {"date": "2026-03-14"}
    assert parse_due_date("2026-03-14T23:30:00Z", "Europe/Berlin") == {
        "date": "2026-03-14",
        "time": "23:30",
        "tz": "Europe/Berlin",
    }
    assert parse_due_date("2026-03-14T23:30:00+02:00", "Europe/Berlin") == {
        "date": "2026-03-14",
        "time": "23:30",
        "tz": "Europe/Berlin",
    }


def test_parse_due_date_rejects_invalid_or_vague_values() -> None:
    """Refuse non-ISO due dates such as relative deadlines."""
    for value in ("tomorrow", "next week", "2026-13-45", "March 14th", ""):
        with pytest.raises(ValueError):
            parse_due_date(value, "Europe/Berlin")


def test_constructor_requires_absolute_url_and_token() -> None:
    """Reject invalid MCP URLs and empty tokens."""
    with pytest.raises(ValueError, match="absolute HTTP"):
        TodoClient("not-a-url", token="ot")
    with pytest.raises(ValueError, match="query or fragment"):
        TodoClient("https://todo.test/mcp?x=1", token="ot")
    with pytest.raises(ValueError, match="token"):
        TodoClient("https://todo.test/mcp", token="")
