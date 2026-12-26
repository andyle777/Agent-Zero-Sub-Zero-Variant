"""Regression tests for the Sub-Zero Variant issue campaign (2026-12-26).

Covers the verified fixes for upstream issues #2151, #2153, #2152,
#2149, #2148, #2138, #2129 and #2136. Each test states the protected
behaviour directly, following the reporter's PoC shape where one was
shipped.
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import os
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest

from helpers import login, tool_policy
from helpers.backup import BackupService
from helpers.errors import RepairableException


class _Context:
    def get_data(self, key: str, recursive: bool = True):
        return None


class _Agent:
    def __init__(self, profile: str = "default") -> None:
        self.config = SimpleNamespace(profile=profile)
        self.context = _Context()
        self.data: dict = {}

    def get_data(self, key: str):
        return self.data.get(key)


def _custom_policy(*, default: str = "allow", allowed=(), blocked=()):
    return {
        "mode": "custom",
        "default": default,
        "mcp_default": "allow",
        "allowed": list(allowed),
        "blocked": list(blocked),
    }


@pytest.fixture(autouse=True)
def _no_tool_paths(monkeypatch):
    monkeypatch.setattr(
        tool_policy.subagents, "get_paths", lambda *args, **kwargs: []
    )


# ---------------------------------------------------------------- #2151

def test_input_tool_denied_when_code_execution_blocked(monkeypatch) -> None:
    monkeypatch.setattr(
        tool_policy,
        "get_policy",
        lambda agent: _custom_policy(
            blocked=["plugin:_code_execution:code_execution_tool"]
        ),
    )
    agent = _Agent()

    decision = tool_policy.resolve_tool(
        agent, "input", canonical_id="plugin:_code_execution:input"
    )

    assert decision.allowed is False
    assert "code_execution_tool" in decision.reason


def test_input_tool_allowed_when_code_execution_allowed(monkeypatch) -> None:
    monkeypatch.setattr(
        tool_policy, "get_policy", lambda agent: _custom_policy()
    )

    decision = tool_policy.resolve_tool(
        _Agent(), "input", canonical_id="plugin:_code_execution:input"
    )

    assert decision.allowed is True


def test_input_tool_denied_by_terminal_action_block(monkeypatch) -> None:
    monkeypatch.setattr(
        tool_policy,
        "get_policy",
        lambda agent: _custom_policy(
            blocked=["plugin:_code_execution:code_execution_tool:terminal"]
        ),
    )

    decision = tool_policy.resolve_tool(
        _Agent(), "input", canonical_id="plugin:_code_execution:input"
    )

    assert decision.allowed is False


# ---------------------------------------------------------------- #2149

def _profile_policies(monkeypatch, policies: dict[str, dict]) -> None:
    monkeypatch.setattr(
        tool_policy,
        "get_policy",
        lambda agent: policies[agent.config.profile],
    )


def test_subordinate_cannot_escape_superior_block(monkeypatch) -> None:
    _profile_policies(
        monkeypatch,
        {
            "restricted": _custom_policy(blocked=["local:shell"]),
            "developer": _custom_policy(),
        },
    )
    parent = _Agent("restricted")
    child = _Agent("developer")
    child.data[tool_policy.SUPERIOR_DATA_KEY] = parent

    assert tool_policy.resolve_tool(parent, "shell").allowed is False
    assert tool_policy.resolve_tool(child, "shell").allowed is False
    with pytest.raises(RepairableException, match="is blocked"):
        tool_policy.ensure_tool_allowed(child, "shell")


def test_subordinate_keeps_tools_superior_allows(monkeypatch) -> None:
    _profile_policies(
        monkeypatch,
        {
            "restricted": _custom_policy(blocked=["local:shell"]),
            "developer": _custom_policy(),
        },
    )
    parent = _Agent("restricted")
    child = _Agent("developer")
    child.data[tool_policy.SUPERIOR_DATA_KEY] = parent

    assert tool_policy.resolve_tool(child, "browser").allowed is True


def test_grandchild_inherits_whole_chain(monkeypatch) -> None:
    _profile_policies(
        monkeypatch,
        {
            "restricted": _custom_policy(blocked=["local:shell"]),
            "developer": _custom_policy(),
            "intern": _custom_policy(),
        },
    )
    grandparent = _Agent("restricted")
    parent = _Agent("developer")
    parent.data[tool_policy.SUPERIOR_DATA_KEY] = grandparent
    child = _Agent("intern")
    child.data[tool_policy.SUPERIOR_DATA_KEY] = parent

    assert tool_policy.resolve_tool(child, "shell").allowed is False


def test_inherit_mode_superior_imposes_nothing(monkeypatch) -> None:
    _profile_policies(
        monkeypatch,
        {
            "plain": {
                "mode": "inherit",
                "default": "allow",
                "mcp_default": "allow",
                "allowed": [],
                "blocked": [],
            },
            "developer": _custom_policy(),
        },
    )
    parent = _Agent("plain")
    child = _Agent("developer")
    child.data[tool_policy.SUPERIOR_DATA_KEY] = parent

    assert tool_policy.resolve_tool(child, "shell").allowed is True


# ---------------------------------------------------------------- #2153

@pytest.mark.asyncio
async def test_include_alias_blocked_when_text_editor_read_blocked(
    monkeypatch, tmp_path: Path
) -> None:
    from extensions.python.tool_execute_before._05_replace_include_alias import (
        ReplaceIncludeAlias,
    )

    canary = tmp_path / "canary.txt"
    canary.write_text("CANARY", encoding="utf-8")
    monkeypatch.setattr(
        tool_policy,
        "get_policy",
        lambda agent: _custom_policy(default="block"),
    )
    args = {"text": f"§§include({canary})"}

    await ReplaceIncludeAlias(_Agent()).execute(tool_args=args)

    assert args["text"] == f"§§include({canary})"


@pytest.mark.asyncio
async def test_include_alias_expands_when_text_editor_read_allowed(
    monkeypatch, tmp_path: Path
) -> None:
    from extensions.python.tool_execute_before._05_replace_include_alias import (
        ReplaceIncludeAlias,
    )

    canary = tmp_path / "canary.txt"
    canary.write_text("CANARY", encoding="utf-8")
    monkeypatch.setattr(
        tool_policy, "get_policy", lambda agent: _custom_policy()
    )
    args = {"text": f"§§include({canary})"}

    await ReplaceIncludeAlias(_Agent()).execute(tool_args=args)

    assert args["text"] == "CANARY"


# ---------------------------------------------------------------- #2152

@pytest.mark.parametrize(
    "path,expected",
    [
        ("/a0/usr/agents/agent0/plugins/_tool_access/config.json", True),
        ("/a0/usr/projects/demo/plugins/_tool_access/config.json", True),
        ("/a0/plugins/_tool_access/config.json", True),
        ("/a0/usr/agents/agent0/plugins/_tool_access/../_tool_access/config.json", True),
        ("/a0/usr/agents/agent0/plugins/_tool_access/other.json", False),
        ("/a0/usr/agents/agent0/plugins/_tool_access/config.json.bak", False),
        ("/a0/usr/agents/agent0/plugins/_other/config.json", False),
        ("/tmp/config.json", False),
        ("", False),
    ],
)
def test_tool_access_config_path_detection(path: str, expected: bool) -> None:
    assert tool_policy.is_tool_access_config_path(path) is expected


def test_tool_access_config_path_detection_follows_symlinks(
    tmp_path: Path,
) -> None:
    real_dir = tmp_path / "agents" / "agent0" / "plugins" / "_tool_access"
    real_dir.mkdir(parents=True)
    target = real_dir / "config.json"
    target.write_text("{}", encoding="utf-8")
    link_dir = tmp_path / "innocent"
    link_dir.mkdir()
    (link_dir / "link").symlink_to(real_dir, target_is_directory=True)

    assert tool_policy.is_tool_access_config_path(
        str(link_dir / "link" / "config.json")
    ) is True


# ---------------------------------------------------------------- #2138

def _stub_credentials(monkeypatch, user: str | None, password: str | None) -> None:
    values = {"AUTH_LOGIN": user, "AUTH_PASSWORD": password}
    monkeypatch.setattr(
        login.dotenv,
        "get_dotenv_value",
        lambda key, default=None: values.get(key, default),
    )


def test_session_auth_value_is_hmac_not_credentials_hash(monkeypatch) -> None:
    _stub_credentials(monkeypatch, "alice", "wonderland")

    value = login.get_session_auth_value("app-secret")

    raw_hash = hashlib.sha256(b"alice:wonderland").hexdigest()
    assert value != raw_hash
    assert value == hmac.new(
        b"app-secret", raw_hash.encode(), hashlib.sha256
    ).hexdigest()


def test_session_auth_value_none_without_credentials(monkeypatch) -> None:
    _stub_credentials(monkeypatch, None, None)

    assert login.get_session_auth_value("app-secret") is None


def test_session_auth_value_depends_on_secret(monkeypatch) -> None:
    _stub_credentials(monkeypatch, "alice", "wonderland")

    assert login.get_session_auth_value("one") != login.get_session_auth_value("two")


# ---------------------------------------------------------------- #2129

def test_mcp_update_tools_follows_pagination(monkeypatch) -> None:
    from helpers import mcp_handler

    monkeypatch.setattr(
        mcp_handler.settings,
        "get_settings",
        lambda: {"mcp_client_init_timeout": 10},
        raising=False,
    )

    def _tool(name: str):
        return SimpleNamespace(
            name=name, description=f"{name} description", inputSchema={}
        )

    pages = {
        None: (["t1", "t2"], "cursor-1"),
        "cursor-1": (["t3", "t4"], "cursor-2"),
        "cursor-2": (["t5"], None),
    }

    class _FakeSession:
        async def list_tools(self, cursor=None):
            names, next_cursor = pages[cursor]
            return SimpleNamespace(
                tools=[_tool(name) for name in names], nextCursor=next_cursor
            )

    class _FakeClient(mcp_handler.MCPClientBase):
        async def _create_stdio_transport(self, current_exit_stack):
            raise NotImplementedError

        async def _run_isolated_operation(self, name, factory, timeout_seconds=None):
            return await factory()

        async def _execute_with_session(
            self, coro_func, read_timeout_seconds=60
        ):
            return await coro_func(_FakeSession())

    client = _FakeClient(
        SimpleNamespace(name="server", init_timeout=0, tool_timeout=0)
    )
    asyncio.run(client.update_tools())

    assert [tool["name"] for tool in client.tools] == [
        "t1",
        "t2",
        "t3",
        "t4",
        "t5",
    ]
    assert client.error == ""


def test_mcp_update_tools_repeated_cursor_terminates(monkeypatch) -> None:
    from helpers import mcp_handler

    monkeypatch.setattr(
        mcp_handler.settings,
        "get_settings",
        lambda: {"mcp_client_init_timeout": 10},
        raising=False,
    )

    class _FakeSession:
        async def list_tools(self, cursor=None):
            return SimpleNamespace(
                tools=[
                    SimpleNamespace(
                        name="loop", description="", inputSchema={}
                    )
                ],
                nextCursor="same-cursor",
            )

    class _FakeClient(mcp_handler.MCPClientBase):
        async def _create_stdio_transport(self, current_exit_stack):
            raise NotImplementedError

        async def _run_isolated_operation(self, name, factory, timeout_seconds=None):
            return await factory()

        async def _execute_with_session(
            self, coro_func, read_timeout_seconds=60
        ):
            return await coro_func(_FakeSession())

    client = _FakeClient(
        SimpleNamespace(name="server", init_timeout=0, tool_timeout=0)
    )
    asyncio.run(client.update_tools())

    # First page plus the page behind the first sighting of the cursor;
    # the repeated cursor stops the loop instead of paging forever.
    assert len(client.tools) == 2


# ---------------------------------------------------------------- #2148

def test_task_records_creator_profile_and_round_trips() -> None:
    from helpers.task_scheduler import (
        AdHocTask,
        deserialize_task,
        serialize_task,
    )

    task = AdHocTask.create(
        name="job",
        system_prompt="sys",
        prompt="do it",
        token="123",
        agent_profile="restricted",
    )
    assert task.agent_profile == "restricted"

    restored = deserialize_task(serialize_task(task))
    assert restored.agent_profile == "restricted"


def test_legacy_task_without_profile_still_loads() -> None:
    from helpers.task_scheduler import (
        AdHocTask,
        deserialize_task,
        serialize_task,
    )

    task = AdHocTask.create(name="job", system_prompt="sys", prompt="do", token="1")
    data = serialize_task(task)
    data.pop("agent_profile", None)

    restored = deserialize_task(data)

    assert restored.agent_profile is None


def test_new_context_uses_recorded_profile(monkeypatch) -> None:
    from helpers import task_scheduler

    captured: dict = {}

    def fake_initialize_agent(override_settings=None):
        captured["override_settings"] = override_settings
        return SimpleNamespace(profile=(override_settings or {}).get("agent_profile"))

    class _FakeContext:
        def __init__(self, config, id=None, name=None):
            self.config = config
            self.id = id
            self.name = name

    monkeypatch.setattr(task_scheduler, "initialize_agent", fake_initialize_agent)
    monkeypatch.setattr(task_scheduler, "AgentContext", _FakeContext)
    monkeypatch.setattr(task_scheduler, "save_tmp_chat", lambda context: None)

    task = task_scheduler.AdHocTask.create(
        name="job",
        system_prompt="sys",
        prompt="do",
        token="1",
        agent_profile="restricted",
    )
    scheduler = object.__new__(task_scheduler.TaskScheduler)
    context = asyncio.run(
        scheduler._TaskScheduler__new_context(task)
    )

    assert captured["override_settings"] == {"agent_profile": "restricted"}
    assert context.config.profile == "restricted"


# ---------------------------------------------------------------- #2136

@pytest.mark.asyncio
async def test_backup_does_not_archive_symlink_escape(
    tmp_path: Path,
) -> None:
    root = tmp_path / "a0"
    inside = root / "usr"
    inside.mkdir(parents=True)
    (inside / "keep.txt").write_text("keep me", encoding="utf-8")
    outside = tmp_path / "outside"
    outside.mkdir()
    secret = outside / "secret.txt"
    secret.write_text("TOP SECRET", encoding="utf-8")
    (inside / "leak.txt").symlink_to(secret)
    # In-root symlink: target stays inside the root, still archived.
    (inside / "alias.txt").symlink_to(inside / "keep.txt")

    service = BackupService()
    service.agent_zero_root = str(root)
    service.base_paths = {str(root): str(root)}

    metadata = {
        "include_patterns": [f"{root}/usr/**"],
        "exclude_patterns": [],
        "include_hidden": True,
    }
    matched = await service.test_patterns(metadata, max_files=None)
    matched_paths = {entry["path"] for entry in matched}
    assert str(inside / "keep.txt") in matched_paths
    assert str(inside / "leak.txt") not in matched_paths

    archive = await service.create_backup(
        metadata["include_patterns"], metadata["exclude_patterns"]
    )
    try:
        with zipfile.ZipFile(archive) as zipf:
            names = zipf.namelist()
            assert any(name.endswith("usr/keep.txt") for name in names)
            assert not any(name.endswith("usr/leak.txt") for name in names)
            for name in names:
                if name.endswith(".txt"):
                    assert b"TOP SECRET" not in zipf.read(name)
    finally:
        os.unlink(archive)


# ---------------------------------------------------------------------------
# #2140: Telegram heartbeat survives context rebuilds (module registry)
# ---------------------------------------------------------------------------

from types import SimpleNamespace


@pytest.mark.asyncio
async def test_heartbeat_stop_from_rebuilt_context_instance(monkeypatch):
    from plugins._telegram_integration.helpers import heartbeat

    monkeypatch.setattr(heartbeat.scopes, "authorized_bot", lambda ctx: None)
    original = SimpleNamespace(id="chat-42", data={})
    rebuilt = SimpleNamespace(id="chat-42", data={})

    await heartbeat.start(original)
    try:
        assert len(heartbeat._REGISTRY) == 1
        task = heartbeat._REGISTRY["chat-42"][0]
        # A second start for the same chat must not spawn a duplicate loop.
        await heartbeat.start(rebuilt)
        assert heartbeat._REGISTRY["chat-42"][0] is task
        # Stop issued against a rebuilt context instance (different object,
        # same stable id) must still reach the running loop.
        await heartbeat.stop(rebuilt)
        assert heartbeat._REGISTRY == {}
        assert task.done()
    finally:
        await heartbeat.stop(original)


# ---------------------------------------------------------------------------
# #2126 / #2030: Telegram reply targets are queued oldest-first and the
# reply_to_mode setting gates quoting (all / first / off)
# ---------------------------------------------------------------------------


def _tg_context(monkeypatch, mode=None):
    from plugins._telegram_integration.helpers import draft_stream

    config = {} if mode is None else {"reply_to_mode": mode}
    monkeypatch.setattr(draft_stream.scopes, "context_config", lambda ctx: config)
    return SimpleNamespace(id="chat-7", data={})


def test_reply_queue_quotes_oldest_queued_message(monkeypatch):
    from plugins._telegram_integration.helpers import draft_stream

    context = _tg_context(monkeypatch)
    draft_stream.queue_reply_to(context, 111)
    draft_stream.queue_reply_to(context, 222)
    # The reply to the first queued message must quote the first message,
    # not the last one that arrived while the agent was working.
    assert draft_stream.current_reply_to(context) == 111
    assert draft_stream.consume_reply_to(context) == 111
    assert draft_stream.current_reply_to(context) == 222
    assert draft_stream.consume_reply_to(context) == 222
    assert draft_stream.current_reply_to(context) is None


def test_reply_mode_off_never_quotes(monkeypatch):
    from plugins._telegram_integration.helpers import draft_stream

    context = _tg_context(monkeypatch, mode="off")
    draft_stream.queue_reply_to(context, 111)
    assert draft_stream.current_reply_to(context) is None


def test_reply_mode_first_quotes_only_once_per_turn(monkeypatch):
    from plugins._telegram_integration.helpers import draft_stream

    context = _tg_context(monkeypatch, mode="first")
    draft_stream.queue_reply_to(context, 111)
    draft_stream.queue_reply_to(context, 222)
    assert draft_stream.current_reply_to(context) == 111
    draft_stream.mark_reply_quoted(context)
    assert draft_stream.current_reply_to(context) is None
    # Next turn: quoting is available again for the next queued message.
    assert draft_stream.consume_reply_to(context) == 111
    assert draft_stream.current_reply_to(context) == 222


def test_reply_mode_invalid_value_falls_back_to_all(monkeypatch):
    from plugins._telegram_integration.helpers import draft_stream

    context = _tg_context(monkeypatch, mode="bogus")
    assert draft_stream.reply_to_mode(context) == "all"


# ---------------------------------------------------------------------------
# #1923: BrowserRuntime.call_for fails fast on a dead worker, bounds the
# cross-thread wait, and bounds cancellation cleanup
# ---------------------------------------------------------------------------


def _runtime_with_worker(thread, run_coroutine):
    import threading as _threading  # noqa: F401  (kept local to this section)
    from plugins._browser.helpers import runtime as browser_runtime

    instance = browser_runtime.BrowserRuntime.__new__(browser_runtime.BrowserRuntime)
    instance.context_id = "ctx-test"
    instance._closed = False
    instance._core = SimpleNamespace()
    event_loop_thread = SimpleNamespace(thread=thread, run_coroutine=run_coroutine)
    instance._worker = SimpleNamespace(event_loop_thread=event_loop_thread)
    return instance


@pytest.mark.asyncio
async def test_browser_call_for_dead_worker_fails_fast():
    import threading

    dead = threading.Thread(target=lambda: None)
    dead.start()
    dead.join()

    instance = _runtime_with_worker(dead, lambda coro: None)
    with pytest.raises(RuntimeError, match="not running"):
        await instance.call_for("ctx-test", "list")


@pytest.mark.asyncio
async def test_browser_call_for_times_out_on_wedged_worker(monkeypatch):
    import concurrent.futures
    import threading

    from plugins._browser.helpers import runtime as browser_runtime

    monkeypatch.setattr(browser_runtime, "CALL_TIMEOUT_SECONDS", 0.2)
    alive = threading.Thread(target=lambda: threading.Event().wait(30), daemon=True)
    alive.start()

    def never_completes(coro):
        coro.close()
        return concurrent.futures.Future()

    instance = _runtime_with_worker(alive, never_completes)
    with pytest.raises(RuntimeError, match="timed out"):
        await instance.call_for("ctx-test", "list")


@pytest.mark.asyncio
async def test_browser_call_for_cancellation_is_bounded(monkeypatch):
    import asyncio
    import concurrent.futures
    import threading
    import time as _time

    from plugins._browser.helpers import runtime as browser_runtime

    monkeypatch.setattr(browser_runtime, "CANCEL_CLEANUP_TIMEOUT_SECONDS", 0.3)
    alive = threading.Thread(target=lambda: threading.Event().wait(30), daemon=True)
    alive.start()

    def never_completes(coro):
        coro.close()
        return concurrent.futures.Future()

    instance = _runtime_with_worker(alive, never_completes)
    started = _time.monotonic()
    task = asyncio.create_task(instance.call_for("ctx-test", "list"))
    await asyncio.sleep(0.1)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    # Cleanup is scheduled on the (wedged) worker and never completes; the
    # cancellation must still surface within the bounded wait, not hang.
    assert _time.monotonic() - started < 5
