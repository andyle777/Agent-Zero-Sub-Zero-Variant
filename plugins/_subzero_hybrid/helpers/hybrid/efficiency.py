"""Efficiency accounting for the hybrid layer (26 Dec 2026).

Ported from Samus's scaffold prototype (~/workspace/samus/
scaffold/efficiency.py) into the _subzero_hybrid plugin,
R&D pass 1 (26 Dec 2026). Unchanged apart from this note.

Andy's numbers rule: a figure leaves with a unit, a denominator
and a time window, or it doesn't leave. This module is that rule
as code — a RunLedger that counts what a run actually spent
(provider calls, tool calls, tree nodes visited vs pruned, cache
hits) and renders ONE summary line where every number carries
its unit and its denominator, over a stated window.

Tokens: most providers here don't report usage, so
tokens are ESTIMATED from bytes (bytes/4, the standard rough
ratio) and are labelled "est." wherever they appear. When a
provider DOES report usage, the reported counts are kept in
separate fields and shown separately — an estimate never gets
quietly promoted into a measurement.

Energy honesty: electricity and water-cooling gains from doing
less compute are real only as reduced compute. This ledger
measures the compute proxies (tokens, calls, nodes, cache hits).
It does NOT measure watts or litres, and nothing in this module
invents a conversion — see hybrid-design.md.
"""

import json
import time

# The estimate ratio: ~4 bytes of UTF-8 text per token. A rough
# industry heuristic, used only where a figure is labelled est.
BYTES_PER_TOKEN = 4


def estimate_tokens(byte_count):
    """Estimated tokens for a byte count, rounded UP — an
    estimate that under-counts would flatter the run."""
    return (int(byte_count) + BYTES_PER_TOKEN - 1) // BYTES_PER_TOKEN


class RunLedger:
    """Counts one run window. Start it, feed it events as the
    run happens (the tree, the loop and the provider wrapper
    below all know how), then read summary() — one line, every
    figure with unit, denominator and window."""

    def __init__(s):
        s.started_at = time.monotonic()
        s.tasks_completed = 0
        s.provider_calls = 0
        s.tokens_est_in = 0
        s.tokens_est_out = 0
        s.tokens_reported_in = None   # None until a provider reports
        s.tokens_reported_out = None
        s.tool_calls = 0
        s.nodes_visited = 0
        s.nodes_pruned = 0
        s.cache_hits = 0
        s.cache_misses = 0

    # ---------------------------------------------------- events
    def record_task(s):
        s.tasks_completed += 1

    def record_provider_call(s, in_bytes, out_bytes,
                             reported_in=None, reported_out=None):
        s.provider_calls += 1
        s.tokens_est_in += estimate_tokens(in_bytes)
        s.tokens_est_out += estimate_tokens(out_bytes)
        if reported_in is not None:
            s.tokens_reported_in = (s.tokens_reported_in or 0) \
                + int(reported_in)
        if reported_out is not None:
            s.tokens_reported_out = (s.tokens_reported_out or 0) \
                + int(reported_out)

    def record_tool_call(s, n=1):
        s.tool_calls += n

    def record_node(s, pruned=False):
        if pruned:
            s.nodes_pruned += 1
        else:
            s.nodes_visited += 1

    def record_cache(s, hit):
        if hit:
            s.cache_hits += 1
        else:
            s.cache_misses += 1

    # ---------------------------------------------------- report
    def elapsed(s):
        return time.monotonic() - s.started_at

    def summary(s, window_seconds=None):
        """One line. Every figure: value + unit, a denominator
        where a ratio exists, and the window at the end."""
        window = s.elapsed() if window_seconds is None \
            else window_seconds
        nodes_total = s.nodes_visited + s.nodes_pruned
        cache_total = s.cache_hits + s.cache_misses
        parts = [f"{s.tasks_completed} task(s)"]
        parts.append(f"{s.provider_calls} provider calls")
        tokens = (f"~{s.tokens_est_in + s.tokens_est_out} tokens "
                  f"est. (bytes/{BYTES_PER_TOKEN}, in+out)")
        if s.tokens_reported_in is not None:
            rep = (s.tokens_reported_in or 0) \
                + (s.tokens_reported_out or 0)
            tokens += f"; {rep} tokens reported by provider"
        parts.append(tokens)
        parts.append(f"{s.tool_calls} tool calls")
        if nodes_total:
            parts.append(
                f"{s.nodes_visited} nodes visited / "
                f"{s.nodes_pruned} pruned of {nodes_total} "
                f"({100.0 * s.nodes_pruned / nodes_total:.1f}% pruned)")
        if cache_total:
            parts.append(
                f"cache {s.cache_hits} hits / {s.cache_misses} "
                f"misses of {cache_total} lookups")
        parts.append(f"window {window:.2f} s")
        return "efficiency: " + ", ".join(parts)


class CountingProvider:
    """Wraps any provider with a complete() method and feeds a
    RunLedger: every
    complete() call is counted, with byte-based token estimates
    (and the provider's own reported usage, when it supplies a
    "usage" field, kept separate). The wrapper changes nothing
    about the call — same arguments in, same response out — so
    accounting can be added to any run without touching the loop.
    """

    def __init__(s, provider, ledger):
        s.provider = provider
        s.ledger = ledger

    def complete(s, system, messages, tool_specs):
        in_bytes = len(system.encode("utf-8")) + sum(
            len(json.dumps(m).encode("utf-8")) for m in messages)
        response = s.provider.complete(system, messages, tool_specs)
        if "text" in response:
            out_bytes = len(str(response["text"]).encode("utf-8"))
        else:
            out_bytes = len(json.dumps(
                response.get("tool_calls", [])).encode("utf-8"))
        usage = response.get("usage") or {}
        s.ledger.record_provider_call(
            in_bytes, out_bytes,
            reported_in=usage.get("input_tokens"),
            reported_out=usage.get("output_tokens"))
        if "tool_calls" in response:
            s.ledger.record_tool_call(len(response["tool_calls"]))
        return response
