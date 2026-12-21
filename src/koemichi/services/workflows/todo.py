"""Deterministic todo workflow using the transcript as the task title."""

import logging
from typing import Any, Protocol, cast

from sqlalchemy import update
from sqlmodel import Session

from koemichi.integrations.todo import JsonResponse
from koemichi.services.mcp.todo import get_configured_client
from koemichi.shared.db import engine
from koemichi.shared.models.note import Note, NoteStatus
from koemichi.shared.notifications import enqueue_notification, todo_draft_notification
from koemichi.shared.settings import TODO_API_TOKEN, TODO_MCP_URL

logger = logging.getLogger(__name__)
columns = cast(Any, Note).__table__.c
MAX_TASK_LIST_PAGES = 100


class TaskLister(Protocol):
    """Minimal API used to list tasks in the configured todo inbox."""

    async def list_tasks(
        self, *, cursor: str | None = None, limit: int | None = None
    ) -> JsonResponse:
        """List the inbox tasks, page by page via ``next_cursor``."""
        ...


def validate_todo_config() -> None:
    """Validate the todo settings required by the todo workflow.

    Raises
    ------
    RuntimeError
        If a required todo setting is missing.
    """
    if not TODO_MCP_URL:
        raise RuntimeError("Todo workflow config missing: TODO_MCP_URL")
    if not TODO_API_TOKEN:
        raise RuntimeError("Todo workflow config missing: TODO_API_TOKEN")


def task_title_key(title: str) -> str:
    """Normalize task titles for deterministic duplicate comparison."""
    return " ".join(title.strip().lower().split())


def _task_items(
    payload: JsonResponse,
) -> tuple[list[dict[str, Any]], str | None]:
    """Split a todo inbox listing into tasks and the next page cursor."""
    if isinstance(payload, list):
        return [item for item in payload if isinstance(item, dict)], None
    if isinstance(payload, dict):
        items = payload.get("tasks")
        if not isinstance(items, list):
            raise TypeError("Todo task list returned no tasks array")
        next_cursor = payload.get("next_cursor")
        if next_cursor is not None and not isinstance(next_cursor, str):
            raise TypeError("Todo task list has an unexpected next_cursor shape")
        return [item for item in items if isinstance(item, dict)], next_cursor
    raise TypeError("Todo task list has an unexpected shape")


def _task_title(task: dict[str, Any]) -> str:
    """Extract a task's title from either the top level or ``untrusted_text``."""
    title = task.get("title")
    if isinstance(title, str):
        return title
    untrusted_text = task.get("untrusted_text")
    if isinstance(untrusted_text, dict):
        nested = untrusted_text.get("title")
        if isinstance(nested, str):
            return nested
    return ""


async def task_title_exists(client: TaskLister, title: str) -> bool:
    """Return whether a task with the same normalized title exists in the inbox.

    Pages through the project's task list, which is the deterministic duplicate
    check the application performs before creating a task.
    """
    key = task_title_key(title)
    cursor: str | None = None
    for _ in range(MAX_TASK_LIST_PAGES):
        payload = await client.list_tasks(cursor=cursor)
        items, cursor = _task_items(payload)
        if any(task_title_key(_task_title(item)) == key for item in items):
            return True
        if cursor is None:
            return False
    logger.warning("Task list pagination exceeded %s pages", MAX_TASK_LIST_PAGES)
    return False


def persist_todo_draft(note: Note, title: str) -> None:
    """Persist the transcript title only while the worker still owns the lease."""
    with Session(engine) as session:
        result = session.exec(
            update(Note)
            .where(
                columns.id == note.id,
                columns.status == NoteStatus.ROUTED,
                columns.lease_expires_at == note.lease_expires_at,
                columns.todo_title.is_(None),
                columns.todo_description.is_(None),
                columns.todo_due_date.is_(None),
            )
            .values(
                todo_title=title,
                todo_description=None,
                todo_due_date=None,
            )
            .execution_options(synchronize_session=False)
        )
        if result.rowcount != 1:
            raise RuntimeError(
                "Todo draft was not persisted; worker lease may be stale"
            )
        enqueue_notification(session, note.id, todo_draft_notification(note.id))
        session.commit()


async def handle_todo(note: Note) -> None:
    """Create a todo inbox task whose title is the original transcript."""
    if not note.transcript or not note.transcript.strip():
        raise ValueError("Cannot create a todo from an empty transcript")
    validate_todo_config()
    client = get_configured_client()
    logger.info("Todo workflow started for note %s", note.id)

    if (
        note.todo_title is None
        and note.todo_description is None
        and note.todo_due_date is None
    ):
        title = note.transcript.strip()
        logger.info("Persisting transcript as todo title for note %s", note.id)
        persist_todo_draft(note, title)
        note.todo_title = title
        note.todo_description = None
        note.todo_due_date = None
        logger.info("Todo title persisted for note %s", note.id)
    elif not note.todo_title:
        raise RuntimeError("Persisted todo draft is incomplete")

    assert note.todo_title is not None
    if await task_title_exists(client, note.todo_title):
        logger.info("Todo task already present in todo inbox for note %s", note.id)
        return

    await client.add_task(
        note.todo_title,
        description=note.todo_description,
        due_date=note.todo_due_date,
    )
    logger.info("Todo task created in todo inbox for note %s", note.id)
