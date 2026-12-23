# Direct QA comparison

From the evaluation checkout, run one preselected edit at a time.

```sh
LIBRARIAN_BASELINE_OBSERVER=/absolute/path/to/baseline-observer.py \
uv run --frozen python -m tools.measure.direct SOURCE OUTPUT BASELINE PAIRED_OUTPUT EDIT
```

Use sibling output directories under evaluation scratch to share the lock.
BASELINE is the clean, installed pinned Standards checkout. PAIRED_OUTPUT
contains results for the same edit. Use a new direct slot for each edit.

Both arms retain initial graph preparation, discovery and scheduling. Direct QA
runs the same checks with fresh decisions and traces their invocations. The
direct timer excludes outcome lookup, post-run validation, publication,
receipt handling and the separate Boolean observer. The report records coverage
gaps and candidate seconds saved when the comparison is supported.

Run the pinned fixture with `python -m tools.measure.direct.smoke BASELINE SCRATCH`.
