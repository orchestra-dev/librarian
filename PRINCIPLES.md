# Verify what changed

Changing one function can break a test three packages away and leave its neighbour untouched. Librarian explains that relationship from the source people edit. Standards runs the checks. Together they need to shorten the time from an edit to a correct verdict, including the cost of indexing and computing keys.

## The codebase as a graph

[Unison](https://www.unison-lang.org/docs/tour/_big-technical-idea/) identifies definitions by content and their references. Librarian uses a path and a qualified name to locate a symbol. A digest identifies the aspect a check reads, such as the signature or body. Each language and its build settings determine how references resolve. Mutually recursive definitions share a fingerprint, and a caller still depends on which member it calls.

A revision keeps the exact source, ordered parents, author and message. A branch names the latest revision. A revert can recover an earlier graph. [History](src/librarian/shell/history.py) stores these objects in SQLite or under the Git ref refs/librarian/history. One source tree can have several analyses with different settings, tools, dependencies, coverage and unresolved references.

The working index pairs each [SCIP document](https://github.com/scip-code/scip/blob/3e61061f62d3f9150698f5fa3823d21941c2480a/scip.proto) with a separately fingerprinted source snapshot. STD decodes the [fields Librarian uses](src/librarian/core/scip_schema.py). The snapshot readers share one syntax tree. Refresh follows changed facts to their readers, including lookups for absent names and inherited methods. Two callers in one file can keep independent answers. A change to the shared type context can require rebuilding the whole scope.

For local Python projects, including those with TypeScript, each isolated indexer sees its own sources, runtime, packages and generated configuration, plus shared settings, auxiliary files and directories. TypeScript isolation requires a configuration Librarian generates. Keeping a command's output requires exact coverage, intact bytes and proof that its inputs still apply. A partial Python patch cannot supply this proof. Librarian rechecks the project and runtimes before publication.

The [Python binding check](src/librarian/core/python_index.py) can preserve a complete index across a same-width local rename. In supported functions the compiler must identify one numbered local definition and every use at the same positions. A collision, an unsupported use or a change to any other input prevents that inference. The new source still gets its own snapshot and check keys. Other languages need evidence from their own binding rules.

## When a result still counts

Each session pins a graph root and index metadata. SQLite readers can finish while another process publishes a new root. Local checks can share an immutable graph across stages. Each boundary rechecks tracked files, mounted bytes and installed providers. If package ownership changed, Librarian prepares the index with the live inventory before handing out keys.

A unit is one check on one subject. Its support includes every fact that can affect the result, including a missing file that would redirect an import. In the [shop example](tests/data/repos/shop), changing VAT affects two tests and leaves the scaling tests alone. Omitting the [data declaration](tests/data/repos/shop/pyproject.toml) hides a dependency and can leave failing tests with unchanged keys. A trace can expose a missing input. It cannot rule out a different path tomorrow.

[Unison caches ordinary tests](https://www.unison-lang.org/docs/usage-topics/testing/) and runs I/O tests separately. An external command needs control over time, randomness and subprocesses as well as its inputs. Standards declares the invocation. Librarian builds a read-only view covering ordered arguments, working directory, environment, search roots, file bytes and modes, empty directories and executable location. Each child sees its own mounts. A host launch, an unsupported input or a changed private copy leaves the group unproven.

A deterministic file check starts with fresh memory and receives all input bytes. A clean, complete result in this worktree can count again for the same program, runtime, path and bytes. Reordering a batch changes its receipt while preserving individual calls. Verification reconstructs execution stamps from current inputs and private evidence. A missing or changed proof leaves its check unproven.

## Keep the model honest

The [core](src/librarian/core) computes keys without I/O. The [application](src/librarian/shell/application.py) supplies snapshots and recorded results. Explain what changed, how it reaches each check and which result applies. Distinguish unresolved dependencies from a known empty set. Compare against fresh runs. Different results under one key are a correctness failure. Change the model, stored format and callers together. Keep one implementation of each decision. Set incompatible data aside and rerun checks with missing evidence. Keep regression tests that explain a decision and remove the code and tests they replace.
