"""MCP tools for adding and listing tasks in the configured todo inbox.

The tools proxy the configured todo app's streamable-HTTP MCP server
(``TODO_MCP_URL``) and expose only a minimal surface: ``add_task`` takes
just ``title``, ``description``, and ``due_date``; the endpoint, API
token, and timezone come from configuration and are never agent
inputs. Tasks are created without a project, which lands them in the
todo app's inbox.
"""

import logging

from fastmcp import FastMCP

from koemichi.integrations.todo import JsonResponse, TodoClient
from koemichi.shared.settings import TIMEZONE, TODO_API_TOKEN, TODO_MCP_URL

logger = logging.getLogger(__name__)

mcp = FastMCP("Koemichi Todo")

_configured_client: TodoClient | None = None


def get_configured_client() -> TodoClient:
    """Build and cache a todo client from the configured inbox settings.

    Returns
    -------
    TodoClient
        Lazily created client bound to the configured endpoint.

    Raises
    ------
    RuntimeError
        If a required todo setting is missing.
    """
    global _configured_client
    if _configured_client is not None:
        return _configured_client
    if not TODO_MCP_URL or not TODO_API_TOKEN:
        raise RuntimeError("Todo configuration is incomplete")
    logger.info("Connecting to todo MCP endpoint %s", TODO_MCP_URL)
    _configured_client = TodoClient(
        TODO_MCP_URL,
        token=TODO_API_TOKEN,
        timezone_name=str(TIMEZONE),
    )
    return _configured_client


@mcp.tool
async def add_task(
    title: str,
    description: str | None = None,
    due_date: str | None = None,
) -> JsonResponse:
    """Add a task to the configured todo inbox.

    Provide a non-empty ``title``. Optionally provide a short
    ``description`` and a ``due_date`` as an ISO 8601 date (YYYY-MM-DD)
    or datetime. The MCP endpoint, API token, and timezone come from
    configuration and are not parameters. The task is created without
    a project, so it lands in the inbox.
    """
    return await get_configured_client().add_task(
        title, description=description, due_date=due_date
    )


@mcp.tool
async def list_tasks(
    cursor: str | None = None, limit: int | None = None
) -> JsonResponse:
    """List tasks in the configured todo inbox.

    Use this to check whether a task with the same title already exists
    before creating a new one. Results are paged with ``cursor`` (pass
    back the previous result's ``next_cursor``) and an optional
    ``limit``.
    """
    return await get_configured_client().list_tasks(cursor=cursor, limit=limit)


if __name__ == "__main__":
    mcp.run()
