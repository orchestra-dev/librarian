# Verify what changed

A change to one function can break a test three packages away and leave the function next to it untouched. Librarian's goal is to show that relationship for any language whose tools can resolve it, and to explain which previous checks still count.

## The codebase as a graph

[Unison](https://www.unison-lang.org/docs/tour/_big-technical-idea/) identifies definitions by content, including references to other definitions. Names point to those definitions. Librarian reconstructs dependencies from source that people edit with their existing tools. Each language's rules and build settings determine what a reference means. A path and a qualified name locate a symbol. A digest identifies the version of the aspect a check reads. An interface check can depend on a signature while a test depends on the body. A move can redirect an import. Mutually recursive definitions share a group fingerprint. A caller still depends on which member it calls.

A branch names the latest recorded revision. Each revision keeps the exact source, ordered parents, author and message. Editing a definition creates a new version for it and its resolved callers. Removing a name leaves older views intact. A revert creates a revision that can point back to the original source and graph. [History](src/librarian/shell/history.py) stores the same objects in SQLite or under the Git ref refs/librarian/history. Each source tree can have several analyses when build settings, installed dependencies or tools change what a reference means. Every view keeps its own coverage and unresolved references.

The working index projects the current files and their resolved references into SQLite. An analysis manifest names each source and its parsed snapshot by digest. Freshness checks use the manifest. An edit adds snapshots for the files it changes and reuses the other references. Each path pairs the fingerprint of its original [SCIP document](https://github.com/scip-code/scip/blob/3e61061f62d3f9150698f5fa3823d21941c2480a/scip.proto) with the fingerprint of its parsed snapshot. STD decodes the [fields Librarian uses](src/librarian/core/scip_schema.py). A patch reads only the paths of unchanged documents and copies their original bytes. Either can change independently. The previous graph identifies unchanged documents by digest and mount. Refresh opens documents and snapshots for edits and affected callers. A change to the shared type context can require all of them. Each document supplies bindings and declared types. Each definition keeps its lookups, including names and inherited methods that were missing. Refresh follows changed facts to their readers. For each lookup that needs a new answer, it follows names to the documents that supply them. Two callers in one file can reuse their answers independently. Changes to class membership, generic aliases, implementation relationships or document order can require rebuilding the shared scope. A body edit can change a test key while every call still points to the same definition. The worktree retains parsed facts for tracked files and mounted dependencies, including names and string literals. Recording the exact source takes an explicit call.

In a local Python and TypeScript project, a change to a TypeScript file can leave the Python index intact. Librarian runs the pinned Python indexer with a read-only copy of the project that excludes the declared TypeScript files. It preserves every directory and includes settings and auxiliary files. The indexer can also see its pinned packages and runtime files. Librarian records the output of each command separately and checks the files each one covered. It can then replace the entire TypeScript output, including references from unchanged callers, while keeping the original Python bytes.

This requires the same source inventory, search order, tools, environment and settings. Librarian checks the project and runtime again before publishing. When it opens a projected index, it compares every tracked file with the recorded inputs, including files without symbols. A partial Python update cannot supply proof for the whole Python command. If the installation or file layout cannot be isolated, a TypeScript edit runs both indexers. Index evidence covers graph construction only. Each QA result still needs its own proof.

## When a result still counts

Each verification session pins one graph root and its index metadata. A SQLite snapshot lets readers finish while another process publishes a new root. The checks share the resulting immutable graph after the reader closes. A unit is one check on one subject. Its **support** includes every fact that can affect the result, even the absence of a file that would redirect an import. A pass can count on another branch or after a revert when the runner controls those inputs, the key matches and the observations agree.

In the [shop example](tests/data/repos/shop), changing VAT changes the keys for `test_total` and `test_quote`. The two scaling tests keep their keys, even though one shares a file with the billing tests. Remove the [data declaration](tests/data/repos/shop/pyproject.toml) before both runs and all four keys stay the same while three cases fail.

[Unison caches ordinary tests](https://www.unison-lang.org/docs/usage-topics/testing/) and runs I/O tests separately. In other languages a test can read the clock or contact a service without saying so in its type. Control the input and include it in the key, or run the test every time. A trace can reveal a missing dependency. It cannot rule out a different path tomorrow.

For an external tool, Standards declares the command, working directory, environment and inputs. Librarian builds the read-only view that the child will see. It records the bytes and executable mode of every file, the names of directories including empty ones, and the order of the arguments. A search root includes its whole visible tree. Adding a new provider earlier in the search order changes the proof even if the old provider stays untouched.

Commands in one group share an input only when they declare the same source, selection and destination. Each child sees just its own mounts. A later verification builds a new snapshot from the current inputs.

Some tools find their standard library relative to their executable. On Linux the runner can expose a fixed `/proc/self/exe` link to the declared program. The link is part of the invocation. The rest of the process filesystem stays hidden.

The runner checks that the private copy stayed intact. To verify a receipt, Standards reconstructs the same commands and Librarian checks the current inputs against the evidence in this worktree. A missing input, an unsupported file or a host launch leaves the group without a proof. This covers the visible file tree. A check that depends on time, randomness, subprocesses or generated output still has to run.

For a deterministic file check, Standards starts each call with fresh memory and supplies the entire input as bytes. The runner controls every operation available to the program. Librarian identifies a call by the program and runtime, the path and the input bytes. It can reuse a complete, clean answer for the same call in this worktree. A file with findings or an incomplete analysis runs again. The receipt covers the ordered batch, including every outcome. Reordering files changes the receipt while leaving the individual calls intact.

When a check uses worktree evidence, its execution stamp includes the digest of that evidence. Verification rebuilds the stamp before reporting the check. A missing or changed proof leaves that check unproven. Other checks keep their own stamps.

## What the graph should explain

The [core](src/librarian/core) computes keys without I/O. The [application](src/librarian/shell/application.py) supplies the snapshot and recorded results. Show which input changed, how it reaches the check and which result applies. Distinguish unresolved dependencies from a known empty set. A name match can help navigation. Narrow reuse from packages to files, definitions or individual aspects only where the language and check support it.

Compare decisions with fresh runs. A different result under the same key is a correctness failure. Count time spent indexing, computing keys and running checks together. Narrower dependencies pay off only when they save work overall.

## Remove what a change replaces

Change the model, its stored format and its callers together. Delete the code they replace. Keep one implementation of each decision so the graph, the runner and the report agree. Set incompatible data aside and rerun checks whose results are missing. Review removals alongside additions. Keep regressions that explain a decision and delete tests that serve only a retired interface.
