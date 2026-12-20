# Check reuse against fresh runs

Use a trusted checkout. These experiments install dependencies, build indexes and run project code. A replay tests which results a static key could recover. [Production runners](../../src/librarian/shell/interfaces/README.md) also need control over observable inputs and consistent evidence.

## Reproduce a missed failure

Run `uv run --frozen python -m tools.replay --correctness` at the repository root. It makes local copies of [shop](../../tests/data/repos/shop), changes VAT and compares each selected or reused case with two fresh runs. It also tries another pytest version through uv.

- Remove the VAT declaration before the baseline and the old keys still match. Fresh pytest fails `test_total` and both cases of `test_quote`. A second control finds the same stale passes and a missing case even when both runs fail.
- Audit the undeclared baseline and the plugin rejects both billing keys. Declare the data and the edit itself changes both keys. The two scaling keys stay the same. A revert can recover the original results.
- The command exits successfully when it detects the deliberate misses and the protected cases agree. It reports a flaky test, a collection failure and a declared always-run test separately. It keeps the fixture observations in disposable repositories.

## Compare two commits

Run `uv run --frozen python -m tools.replay --commits 2 --budget 4200 --commit-limit 2700` for the last two commits on the first-parent history. The limits are in seconds. Check how many commits finished and whether the case comparisons agreed.

Use `uv run --frozen python -m tools.replay --runs 5` to measure recorder overhead on the current revision. This alternates five fresh runs of the suite with five runs under the recorder. The report compares medians over completed pairs. The command exits with a failure if any requested pair is missing. Both replay and measurement keep observations in a disposable local repository.

For a breakdown of the total wall time, run the [measurement experiment](../measure_verification/README.md). Use `uv run --frozen python -m tools.cargo_reuse` to compare Rust build configurations with fresh offline Cargo runs.
