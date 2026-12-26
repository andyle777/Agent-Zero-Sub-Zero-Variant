from __future__ import annotations

import asyncio
import re
import time
from contextlib import suppress

from agent import AgentContext
from helpers.print_style import PrintStyle
from plugins._telegram_integration.helpers import telegram_client as tc
from plugins._telegram_integration.helpers import scopes
from plugins._telegram_integration.helpers.constants import (
    CTX_TG_CHAT_ID,
    CTX_TG_HEARTBEAT_STOP,
    CTX_TG_HEARTBEAT_TASK,
)


HEARTBEAT_INTERVAL_SECONDS = 180

# Live heartbeat tasks are process state, not chat state (#2140). They used
# to be stored in context.data, but asyncio.Task/Event objects are not
# serializable and do not survive a context rebuild (lazy unload/reload):
# stop() then ran against a different context instance, found nothing, and
# the orphaned loop kept pinging forever with no way to reach it. A
# module-level registry keyed by the stable context id lets any context
# instance for the same chat start/stop the one running loop.
_REGISTRY: dict[str, tuple[asyncio.Task, asyncio.Event]] = {}


def _registry_key(context: AgentContext) -> str:
    return str(getattr(context, "id", None) or id(context))


def _sweep_finished() -> None:
    for key in [key for key, (task, _event) in _REGISTRY.items() if task.done()]:
        _REGISTRY.pop(key, None)


async def start(context: AgentContext) -> None:
    _sweep_finished()
    key = _registry_key(context)
    entry = _REGISTRY.get(key)
    if entry and not entry[0].done():
        return

    stop_event = asyncio.Event()
    task = asyncio.create_task(_heartbeat_loop(context, stop_event, time.monotonic()))
    _REGISTRY[key] = (task, stop_event)


async def stop(context: AgentContext) -> None:
    # Drop any legacy in-context references so stale entries cannot linger.
    context.data.pop(CTX_TG_HEARTBEAT_STOP, None)
    context.data.pop(CTX_TG_HEARTBEAT_TASK, None)

    entry = _REGISTRY.pop(_registry_key(context), None)
    if not entry:
        return
    task, stop_event = entry
    stop_event.set()
    if not task.done():
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task


async def _heartbeat_loop(
    context: AgentContext,
    stop_event: asyncio.Event,
    started_at: float,
) -> None:
    try:
        while True:
            try:
                await asyncio.wait_for(stop_event.wait(), timeout=HEARTBEAT_INTERVAL_SECONDS)
                return
            except asyncio.TimeoutError:
                await _send_heartbeat(context, time.monotonic() - started_at)
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        PrintStyle.debug(f"Telegram heartbeat stopped: {exc}")


async def _send_heartbeat(context: AgentContext, elapsed_seconds: float) -> bool:
    chat_id = context.data.get(CTX_TG_CHAT_ID)
    bot = scopes.authorized_bot(context)
    if not bot or not chat_id:
        return False

    text = heartbeat_text(elapsed_seconds, _current_reason(context))
    sent_id = await tc.raw_send_text(
        bot.bot.token,
        int(chat_id),
        text,
        parse_mode=None,
    )
    return bool(sent_id)


def heartbeat_text(elapsed_seconds: float, reason: str = "") -> str:
    minutes = max(1, int(round(elapsed_seconds / 60)))
    detail = reason or "working on your request"
    return f"Still working... ({minutes} min elapsed - {detail})"


def _current_reason(context: AgentContext) -> str:
    progress = str(getattr(getattr(context, "log", None), "progress", "") or "")
    progress = _clean_progress(progress)
    if not progress or progress.lower() == "waiting for input":
        return "working on your request"
    return progress


def _clean_progress(text: str) -> str:
    value = re.sub(r"icon://[a-zA-Z0-9_]+(?:\[[^\]]*\])?\s*", "", text)
    value = re.sub(r"\s+", " ", value).strip()
    if len(value) > 80:
        value = f"{value[:77].rstrip()}..."
    return value
