from helpers.extension import Extension


class SubzeroOutcome(Extension):
    """Acceptance phase for the _subzero_hybrid plugin
    (synthesis SZ-1, with the SZ-2 repair trigger).

    Runs at tool_execute_after, when the call's result
    exists. It writes the outcome class onto the foresight
    annotation the _20_subzero_foresight extension journalled
    before execution — grounded / repaired / cancelled /
    unstated, per engine.classify_outcome — and then offers
    the result to the Stage 3 repair wiring, which acts only
    on an external signal and only when repair_enabled is on
    (default off).

    Ordering: _20 at this point as well, after core
    _10_mask_secrets, mirroring the before-point contract.
    Tool arguments are not available at this extension point
    (the framework passes response and tool_name), so the
    repair wiring's preserved original carries the result
    excerpt; the annotation itself holds the call's score
    and reasons.

    Like the before extension, this one never raises and
    never touches the response: it is a journalling organ
    on the execution path, not a participant in it.
    """

    async def execute(
        self, response=None, tool_name: str = "", **kwargs
    ) -> None:
        if not self.agent or not tool_name:
            return
        try:
            from plugins._subzero_hybrid.helpers.hybrid import engine

            signal = engine.detect_external_signal(
                tool_name, response=response)
            if response is None:
                status = "cancelled"
            elif signal is not None:
                status = "failed"
            else:
                status = "completed"
            engine.record_tool_outcome(self.agent, tool_name, status)
            engine.run_repair_if_triggered(
                self.agent, tool_name, response=response)
        except Exception:
            # Advisory organ: an outcome failure must never
            # break tool execution.
            return
