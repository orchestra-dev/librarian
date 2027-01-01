# Count runtime starts

Run `uv run --frozen python -m pytest -p tools.runtime_starts.plugin --runtime-starts` to count how often the tests start the STD runtime through [`run`](../../src/librarian/shell/runtime.py). The summary prints one line such as `runtime starts: 40250`, with the counts of parallel workers added up. Quote the number before and after a change that moves a start toward an entry point.
