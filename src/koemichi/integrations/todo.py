"""Generic MCP-based client for the configured todo app.

Connects to a todo app's streamable-HTTP MCP server using a Bearer API
token and exposes only the inbox task operations Koemichi needs:
creating a task and listing the inbox. Nothing in this module is tied
to a particular todo app: the endpoint, token, and due-date timezone
come from configuration, tasks are created without a project (which is
what "inbox" means in OpenTodo — no project and no schedule), and the
tool names (``create_tasks``, ``list_tasks``) are the only
app-specific surface. The inbox view and cursor pagination are the
same shape the app itself exposes over MCP.
"""

import json
import logging
import re
from datetime import date, datetime
from typing import Any
from urllib.parse import urlsplit

from pydantic_ai.mcp import FastMCPClient, MCPToolset

JsonResponse = dict[str, Any] | list[Any]

logger = logging.getLogger(__name__)

_DATE_ONLY = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_DATETIME = re.compile(
    r"^\d{4}-\d{2}-\d{2}[Tt]\d{2}:\d{2}(?::\d{2})?(?:\.\d+)?(?:[Zz]|[+-]\d{2}:?\d{2})?$"
)


class TodoClient:
    """Call a todo app's MCP ``create_tasks`` and page its inbox ``list_tasks``.

    Parameters
    ----------
    mcp_url : str
        Absolute URL of the todo app's streamable-HTTP MCP endpoint, for
        example ``http://host.docker.internal:9018/mcp``.
    token : str
        Bearer API token (``ot_`` prefix in OpenTodo) with permission to
        create and list tasks.
    timezone_name : str, optional
        IANA time zone used to interpret wall-clock times in due dates
        and to scope inbox listings. Defaults to ``"UTC"``.
    transport : object or None, optional
        Internal override with the same interface as ``FastMCPClient``
        (for example an in-process FastMCP server) used by tests.
    timeout : float, optional
        Per-request timeout in seconds.

    Raises
    ------
    ValueError
        If the MCP URL or token is invalid.
    """

    def __init__(
        self,
        mcp_url: str,
        *,
        token: str,
        timezone_name: str = "UTC",
        transport: Any | None = None,
        timeout: float = 30.0,
    ) -> None:
        parsed = urlsplit(mcp_url)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            raise ValueError("Todo MCP URL must be an absolute HTTP(S) URL")
        if parsed.query or parsed.fragment:
            raise ValueError("Todo MCP URL must not include a query or fragment")
        if not token:
            raise ValueError("Todo API token must not be empty")

        self._timezone_name = timezone_name
        if transport is None:
            self._client = FastMCPClient(str(mcp_url), auth=token, timeout=timeout)
        else:
            self._client = FastMCPClient(transport, timeout=timeout)
        self._toolset = MCPToolset(self._client, tool_error_behavior="error")

    async def add_task(
        self,
        title: str,
        *,
        description: str | None = None,
        due_date: str | None = None,
    ) -> JsonResponse:
        """Create a task in the inbox (no project, unscheduled unless due).

        Parameters
        ----------
        title : str
            Task title. Must be non-empty after stripping whitespace.
        description : str or None, optional
            Optional task description (Markdown).
        due_date : str or None, optional
            Optional due date as an ISO 8601 date (``YYYY-MM-DD``) or
            datetime. Date-only values stay date-only; datetimes keep
            their wall-clock time and are pinned to the configured
            timezone.

        Returns
        -------
        JsonResponse
            The todo app's creation result (created task ids).
        """
        title = (title or "").strip()
        if not title:
            raise ValueError("Task title must not be empty")
        item: dict[str, Any] = {"title": title}
        if description is not None:
            item["description"] = description
        if due_date is not None:
            item["due"] = parse_due_date(due_date, self._timezone_name)
        result = await self._toolset.direct_call_tool("create_tasks", {"items": [item]})
        return _mcp_json(result)

    async def list_tasks(
        self,
        *,
        cursor: str | None = None,
        limit: int | None = None,
        timezone: str | None = None,
    ) -> JsonResponse:
        """List the inbox tasks, following the app's cursor pagination.

        Parameters
        ----------
        cursor : str or None, optional
            ``next_cursor`` from a previous result; omit for the first page.
        limit : int or None, optional
            Maximum number of tasks to return; must be positive when
            provided.
        timezone : str or None, optional
            IANA time zone; defaults to the client's configured timezone.

        Returns
        -------
        JsonResponse
            The todo app's paginated inbox listing, including a
            ``next_cursor`` (or ``None``) for the following page.
        """
        if limit is not None and limit < 1:
            raise ValueError("Task list limit must be positive")
        args: dict[str, Any] = {
            "view": "inbox",
            "timezone": timezone or self._timezone_name,
        }
        if cursor is not None:
            args["cursor"] = cursor
        if limit is not None:
            args["limit"] = limit
        result = await self._toolset.direct_call_tool("list_tasks", args)
        return _mcp_json(result)


def parse_due_date(value: str, timezone_name: str) -> dict[str, Any]:
    """Validate and normalize an ISO 8601 due date to a floating due payload.

    Date-only values become ``{"date": ...}``. Datetimes become
    ``{"date": ..., "time": "HH:MM", "tz": timezone_name}``: the
    wall-clock time is preserved and pinned to the configured IANA
    zone, so any numeric offset in the input is superseded by it.

    Raises
    ------
    ValueError
        If ``value`` is not a supported ISO 8601 date or datetime.
    """
    candidate = value.strip()
    if _DATE_ONLY.fullmatch(candidate):
        date.fromisoformat(candidate)
        return {"date": candidate}
    if _DATETIME.fullmatch(candidate):
        parsed = datetime.fromisoformat(
            candidate.replace("Z", "+00:00").replace("z", "+00:00")
        )
        return {
            "date": parsed.date().isoformat(),
            "time": parsed.strftime("%H:%M"),
            "tz": timezone_name,
        }
    raise ValueError("due_date must be an ISO 8601 date (YYYY-MM-DD) or datetime")


def _mcp_json(result: Any) -> JsonResponse:
    """Coerce an MCP tool result into a JSON response object.

    FastMCP's MCP client returns typed results as a dict and catalog-style
    results as a JSON string; older client versions may expose the same data
    on ``CallToolResult`` attributes.
    """
    if isinstance(result, (dict, list)):
        return result
    if isinstance(result, str):
        payload = json.loads(result)
        if not isinstance(payload, (dict, list)):
            raise TypeError("Todo MCP tool returned a non-JSON value")
        return payload
    for attribute in ("data", "structured_content"):
        value = getattr(result, attribute, None)
        if isinstance(value, (dict, list)):
            return value
    text = getattr(result, "text", None)
    if isinstance(text, str):
        return _mcp_json(text)
    raise TypeError("Todo MCP tool returned an unexpected result shape")
