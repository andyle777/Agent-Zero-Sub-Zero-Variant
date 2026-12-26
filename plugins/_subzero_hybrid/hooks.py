"""Config normalization hook for the _subzero_hybrid plugin.

The framework calls get_plugin_config / save_plugin_config
through helpers.plugins.call_plugin_hook; both routes return
the engine's normalized config so every consumer — the
foresight extension on the tool hot path, the subzero_plan
tool, the settings shell — sees the same coerced, clamped
shape regardless of what a scoped config file contains.
"""


def get_plugin_config(default=None, **kwargs):
    from plugins._subzero_hybrid.helpers.hybrid.engine import (
        normalize_config,
    )

    return normalize_config(default)


def save_plugin_config(settings=None, **kwargs):
    from plugins._subzero_hybrid.helpers.hybrid.engine import (
        normalize_config,
    )

    return normalize_config(settings)
