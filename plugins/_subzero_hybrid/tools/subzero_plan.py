import asyncio

from helpers.tool import Response, Tool
from plugins._subzero_hybrid.helpers.hybrid import engine

VALID_MODES = ("fusion", "rlm", "llm", "agent")


class SubzeroPlanTool(Tool):
    """The hybrid as an explicit tool: decompose a job, rank
    its branches, and return the plan as data before acting.

    Default (stage 1, advisory): the tree is walked with a dry
    executor — scores, prune decisions and the ledger are
    real, nothing executes. With gated_decomposition enabled
    in the plugin config (stage 2), the same tree executes:
    leaves are dispatched to a subordinate agent through the
    standard call_subordinate machinery, inside the configured
    budgets, and the folded result is returned.
    """

    async def execute(self, **kwargs) -> Response:
        task = str(self.args.get("task") or "").strip()
        if not task:
            return Response(
                message="subzero_plan requires a non-empty `task` argument.",
                break_loop=False,
            )
        mode = str(self.args.get("mode") or "fusion").strip().lower()
        if mode not in VALID_MODES:
            return Response(
                message=(
                    f"Unknown mode '{mode}'. Use one of: "
                    + ", ".join(VALID_MODES)
                    + "."
                ),
                break_loop=False,
            )

        config = engine.get_config(self.agent)

        if not config["gated_decomposition"]:
            outcome = engine.build_plan(task, config, mode=mode)
            engine.record_tree_journal(
                self.agent, outcome.get("journal"), config)
            return Response(message=engine.render_plan(outcome),
                            break_loop=False)

        # Stage 2: gated decomposition. The subordinate is
        # created here, on the event loop; the synchronous
        # tree then runs in a worker thread and its leaves
        # bridge back to the loop per leaf.
        from tools.call_subordinate import get_or_create_subordinate

        subordinate = get_or_create_subordinate(
            self.agent, slot=engine.SUBORDINATE_SLOT, message=task
        )
        executor = engine.make_subordinate_executor(
            self.agent,
            subordinate,
            loop=asyncio.get_running_loop(),
            timeout=config["leaf_timeout_seconds"],
        )
        outcome = await asyncio.to_thread(
            engine.run_gated, task, config, executor, mode
        )
        engine.record_tree_journal(
            self.agent, outcome.get("journal"), config)
        return Response(message=engine.render_plan(outcome),
                        break_loop=False)
