### subzero_plan
decompose a job into a ranked branch plan before acting, or execute it as a gated tree
args: `task` the job to decompose; optional `mode` one of fusion (default), rlm, llm, agent
returns the ranked branches with foresight scores and prune reasons; when gated decomposition is enabled in the plugin config it also executes the surviving branches through a subordinate and returns the folded result
use for multi-part jobs where branch selection matters; do not use for single-step actions
