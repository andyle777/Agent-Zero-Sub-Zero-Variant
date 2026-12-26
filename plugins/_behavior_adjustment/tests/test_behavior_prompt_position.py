"""Position contract for the behaviour system-prompt section (#2115).

Behaviour rules are per-project, so the section must sit at the
bottom of the assembled system prompt: extension filename order
(_20, after the core sections and _16 promptinclude) plus an
append puts it last, and editing the rules then invalidates only
the prompt tail instead of the whole cached prefix.
"""

import pytest

from plugins._behavior_adjustment.extensions.python.system_prompt import (
    _20_behavior_prompt as behavior_prompt,
)


class FakeAgent:
    def read_prompt(self, name, **kwargs):
        return f"<{name}>{kwargs.get('rules', '')}</{name}>"


@pytest.fixture
def rules_dir(monkeypatch, tmp_path):
    monkeypatch.setattr(
        behavior_prompt.memory,
        "get_memory_subdir_abs",
        lambda agent: str(tmp_path),
    )
    return tmp_path


async def assemble(agent, sections):
    system_prompt = list(sections)
    await behavior_prompt.BehaviorPrompt(agent).execute(system_prompt=system_prompt)
    return system_prompt


@pytest.mark.asyncio
async def test_behavior_section_lands_after_project_and_promptinclude(rules_dir):
    (rules_dir / "behavior.md").write_text("RULE ONE", encoding="utf-8")
    sections = ["MAIN", "TOOLS", "MCP", "SECRETS", "PROJECT", "PROMPTINCLUDE"]

    system_prompt = await assemble(FakeAgent(), sections)

    assert system_prompt[: len(sections)] == sections
    assert len(system_prompt) == len(sections) + 1
    behavior = system_prompt[-1]
    assert "RULE ONE" in behavior
    assert system_prompt.index(behavior) > system_prompt.index("PROJECT")
    assert system_prompt.index(behavior) > system_prompt.index("PROMPTINCLUDE")


@pytest.mark.asyncio
async def test_rule_edit_changes_only_the_final_section(rules_dir):
    rules_file = rules_dir / "behavior.md"
    rules_file.write_text("RULE ONE", encoding="utf-8")
    sections = ["MAIN", "TOOLS", "PROJECT", "PROMPTINCLUDE"]

    first = await assemble(FakeAgent(), sections)

    rules_file.write_text("RULE TWO", encoding="utf-8")
    second = await assemble(FakeAgent(), sections)

    # Every section before behaviour is byte-identical: the cached
    # prefix up to the behaviour section survives a rule edit.
    assert first[:-1] == second[:-1] == sections
    assert "\n".join(first[:-1]) == "\n".join(second[:-1])
    assert first[-1] != second[-1]
    assert "RULE TWO" in second[-1]


@pytest.mark.asyncio
async def test_default_rules_are_appended_when_no_rules_file_exists(rules_dir):
    system_prompt = await assemble(FakeAgent(), ["MAIN", "PROJECT"])

    assert system_prompt[:2] == ["MAIN", "PROJECT"]
    assert len(system_prompt) == 3
    assert "agent.system.behavior.md" in system_prompt[-1]
