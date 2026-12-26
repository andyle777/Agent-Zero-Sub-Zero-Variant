from helpers.extension import Extension


class SubzeroForesight(Extension):
    """Stage 1 advisory foresight for the _subzero_hybrid plugin.

    Ordering is the contract: extension classes at this point
    run sorted by file name across core and plugin folders, so
    _20 runs after _tool_access's _10_enforce_tool_policy (and
    after core _05 include expansion). Policy has therefore
    already allowed or denied this call before foresight sees
    it; the annotation is advisory data about a call that
    policy decided, never an input to that decision.

    The extension only journals a score with reasons on the
    agent. It never mutates tool_args, never raises, and is a
    no-op when the plugin config mode is "off" (or when the
    plugin is disabled, in which case this file is not on the
    agent's extension path at all).
    """

    async def execute(
        self, tool_name: str = "", tool_args: dict | None = None, **kwargs
    ) -> None:
        if not self.agent or not tool_name:
            return
        try:
            from plugins._subzero_hybrid.helpers.hybrid import engine

            engine.annotate_tool_call(self.agent, tool_name, tool_args or {})
        except Exception:
            # Advisory organ: a foresight failure must never
            # break tool execution. annotate_tool_call already
            # swallows its own errors; this is the outer wall.
            return
