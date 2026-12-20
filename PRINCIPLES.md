# Verify what changed

A change to one function can break a test three packages away and leave the function next to it untouched. Librarian's goal is to show that relationship for any language whose tools can resolve it, and to explain which previous checks still count.

## The codebase as a graph
[Unison](https://www.unison-lang.org/docs/tour/_big-technical-idea/) identifies definitions by content, including references to other definitions. Names point to those definitions. Librarian reconstructs dependencies from a checkout that people edit with their existing tools. Each language's rules and build settings determine what a reference means.

A path and a qualified name tell us where to find a symbol. A digest tells us which version of a particular aspect we read. An interface check can depend on a signature while a test depends on the implementation. A move can matter when the program observes a path or resolves an import differently. Mutually recursive definitions share a group fingerprint. A caller still depends on which member it calls.

The current implementation requires a Git checkout. [The design for portable history](https://github.com/orchestra-dev/librarian/issues/315) gives Librarian responsibility for revision identity and ancestry. Moving a history between Git and SQLite should preserve the exact source, the dependency graph for each build and the parents of each revision. A revert creates a new revision that can point to an earlier graph. Reanalysing the same source with a different compiler can produce a different graph.

The graph must account for what the code reads outside definitions. A test can depend on a fixture, a setting, a data file, or the absence of a file that would take precedence in a search. A useful view lets a reader follow any of those facts to the work that depends on it.

## When a result still counts

A unit is one check on one subject. Its **support** is the set of facts that can affect its result, including the facts needed to discover its inputs. The key identifies the unit, its check and the versions of those facts. A previous pass can count on another branch or after a revert when the runner controls the inputs, the key matches and the observations agree.

In the [shop example](tests/data/repos/shop), changing the VAT rate changes the keys for `test_total` and `test_quote`. The two tests of `scaled` keep their keys, even though one shares a file with the billing tests. Remove the [data declaration](tests/data/repos/shop/pyproject.toml) before both runs and all four keys stay the same across the edit. The billing tests can now fail under a key that has a pass.

[Unison caches ordinary tests](https://www.unison-lang.org/docs/usage-topics/testing/) and runs I/O tests separately. In other languages a test can read the clock or contact a service without saying so in its type. Control the input, declare it and include it in the key, or run the test every time. A trace of yesterday's run can reveal a missing dependency. It cannot rule out a different path tomorrow.

## What the graph should explain

For each check, show which input changed, which dependency led to it and which recorded result applies. Distinguish an unresolved dependency from a known empty set. A name match can help someone navigate. It cannot justify skipping verification.

Each language earns finer reuse as its analysis improves. Start with a whole package when that covers the inputs. Narrow to files, definitions or individual aspects only where the language and the check allow it. When the inputs cannot be bounded, decline reuse.

Judge changes against fresh runs. A different result under the same key is a correctness failure. Measure the time spent indexing, computing keys and running checks together. A narrower dependency set pays off only if it saves work overall.

The [core](src/librarian/core) selects inputs and computes keys without I/O. The [application](src/librarian/shell/application.py) coordinates the stores for the checkout, graph, index, holds and outcomes. The [interfaces](src/librarian/shell/interfaces) expose those operations to tools and people.
