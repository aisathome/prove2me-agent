# SPDX-License-Identifier: Apache-2.0
"""The poster: a trial's plan made into the gateway's tasks, checked against the runtime's own contract first.

`p2m-runtime post PLAN [--trial-file F] [--root DIR] [--dry-run]` reads a plan (`data/plan.schema.json`) and posts
each leaf's first (outline) task, in the research runtime's task format unchanged, so a task posted here and one
posted by the research runtime's `p2m_queue.py add` are the same bytes and the same task id (a repeat post of either
is answered "exists"):

1. `approval`: the trial's settings file must carry the approval line, and the plan must be made from those settings;
2. `plan`: the tasks, from the scaffold's declaration (`post` in `data/scaffolds/<name>.json`: round 1, the fix
   rounds, the statement index) and the plan's settings;
3. every task's spec through `spec.check`, the runtime's contract: a task a runner would refuse is never posted;
4. `bundle`: each selection the tasks use, published to the store by content hash, its id in the tasks;
5. the tasks to the gateway's queue (idempotent by id), then `campaign`: the trial's public campaign.

The trial's private inputs (the plan, the settings file, the selections under `raw/` and the leaf registry
`leaves.jsonl`) are read from the folder given as `--root` (by default the plan's folder's parent, the research
layout `plans/`, `trials/`, `raw/`, `leaves.jsonl`); nothing of them is in this package. The gateway, the queue key
and the store are configuration (`config.py`: parts "gateway" and "store").
"""
