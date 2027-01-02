---
name: standards-python
description: The standards' rules for Python code. Use whenever you write or edit Python code.
---

# The Python standards

`checks skills` writes this file from the rules the project enables; change a rule, then rerun it. Each rule's failing and passing example is in [examples.md](examples.md).

## Naming

- bind the result of `yield from` to a name that describes its value, then return that name (`name-delegated-result`)
- give each value a name of its own, such as `stripped` and then `lowered`, or fold a loop's values with a comprehension or `reduce`. For effectful steps, compose a std pipeline with `first() >> step` and execute it with `> run` at the boundary (`name-each-value`)
- drop the binding from its scope or signature, or build a new container without the entry (`names-stay-bound`)
- name the member for the value it stands for and assign `auto()` (`strenum-auto`)

## Immutability

- build the mapping in one expression with the choice in the value: `FrozenOrderedDict.of({key: 1 if flag else 2})` (`conditional-same-target-subscript-assign`)
- annotate the module-level name `Final` and decorate the class `@final`. A `@record` or `@stateful` class is already final (`declarations-are-final`)
- use `OrderedSequence`, `OrderedMapping`, or `OrderedSet` to read a collection. Use `FrozenList`, `FrozenOrderedDict`, or `FrozenOrderedSet` when the annotation promises a frozen value (`immutable-annotations`)
- build a `FrozenList`, `FrozenOrderedDict` or `FrozenOrderedSet` from std.collections (`immutable-constructors`)
- build a `FrozenList`, `FrozenOrderedDict` or `FrozenOrderedSet` from std.collections; a membership test searches a set display; a concrete vendor argument may take a display at `pytest.main(args)`, `pygit2.Repository.create_commit(parents)` or `MCPServer.call_tool(arguments)` (`immutable-literals`)
- build the mapping in one expression and iterate that: `totals = FrozenOrderedDict.of_pairs((row.key, row.value) for row in rows)` (`init-populate-iterate-dict`)
- build the set in one expression: `FrozenOrderedSet.of(tag for row in rows for tag in row.tags())` (`manual-set-union-loop`)
- construct the merge once and freeze it: `FrozenOrderedDict.of({key: value for patch in patches for key, value in patch.items()})` (`mapping-merge`)
- drop duplicates in order with `FrozenOrderedSet.of(items)`, or map each key to a value with `FrozenOrderedDict.of_pairs((key, value) for key in keys)`, both from std.collections (`no-fromkeys`)
- build a new container and return it, and leave the parameter as it came (`parameters-are-not-mutated`)
- remove `@final` from the class (`records-are-already-final`)
- build the mapping in one expression: `FrozenOrderedDict.of_pairs((name, g(value)) for name, value in fields.items())` (`repeated-dict-key-assignment`)
- build a new record with `amend(old, to(Record, field=value))`, importing `amend` and `to` from `std.record` (`replace-the-record`)
- return an `Iterator` for a single pass. For a reusable contract, return a frozen value through `std.collections.OrderedSequence`, `std.collections.OrderedMapping` or `std.collections.OrderedSet` (`return-concrete`)
- return a new collection: `return FrozenList.of(x + 1 for x in xs)` (`slice-assign-listcomp-self`)
- build a `FrozenList` from std.collections: `FrozenList(a, b)` from items, `FrozenList.of(items)` from an iterable (`variadic-tuple`)
- build the mapping in one expression: `FrozenOrderedDict.of_pairs((row.key, row.value) for row in rows)` (`verbose-dict-update`)

## Control flow

- keep each function's cognitive complexity at 10 or under: return early, match on the shape, and move a nested branch into a named function (`STR002`)
- acquire it in a `with` that releases it, yield it from a context manager that closes it, or bind the acquisition and release with `key.managed(acquire, release)(argument)(work)` from `std.capabilities`. For a POSIX spawn, use `std.command.command` to wait for completion. For status and bytes use `executed`. When your std pin supports POSIX process groups, return `(argv >> executed(stops=Stops.GROUP)).limited(seconds=seconds)` for a foreground command. A deadline yields `TimedOut`. Cancellation sends SIGKILL to the owned group and reaps the direct child. Descendants that leave the group may survive. For a shared log, when std provides `checked`, set `output = ToFile(path=log, mode="append")` and compose `argv >> executed(stdout=output, stderr=MERGED, stops=Stops.GROUP) >> checked` for CommandFailed on nonzero exit. Apply `.limited(seconds=seconds)` to the composed effect. For `command_lines`, limit the consuming effect. Keep a supervisor for PID access, graceful escalation or external groups and reap its own child with `os.waitpid(pid, 0)`. For a worker that must outlive its caller and append both streams to one log, use `argv >> detached(log=path)` from `std.command` when your std pin provides it. Success confirms launch only. The host must reap orphans. Check the worker's state before retrying a cancelled launch. For SQLite, a transaction leaves the connection open. Yield the connection from a synchronous `@contextmanager` inside `with closing(connect(path)) as connection`. Return `entered(partial(database, path), catching=Error)` from `acquire` for typed opening errors. Wrap queries with `@catching(Error)` from `std.result`. Bind `db = capability(Database, Connection)`. Use `read_summary = db[acquire](summary)` in `path >> read_summary >> publish` to close before publication. For one connection per subscription use `during = db.built_by(acquire(path))` and `during(streamed(ids) >> exists)`. Exhaustion, failure, early stop and cancellation release it. Keep queries and cleanup on the opening thread. These calls block that thread. If blocking is unacceptable, run the entire lifetime on one worker. Separate dispatches can switch threads (`acquire-in-with`)
- bind the value where you test its truthiness, as in `if found := parse(row):`. Preserve explicit comparisons with `None` (`bind-in-the-test`)
- write the value in the head: `match parse(raw):` when no arm reads it, `match (parsed := parse(raw)):` when one does (`bind-the-match-subject`)
- bound it: take a known number with `islice`, stop on a condition with `takewhile`, or iterate a finite source (`bounded-iteration`)
- pass the action into a loop, `for value in values: emit(value)`, and keep comprehensions for the values they build. Compose std effects with `each` and choose the concurrency limit explicitly (`comprehension-used-but-ignored-result`)
- `match` on the variable, `match x: case 1: ... case 2: ...`, or chain the tests with `elif` (`consecutive-if-same-variable`)
- return the value in one expression: `return x or None`, or `return x` when the falsy value may pass through (`defensive-if-return-same`)
- use a `{name: handler}` table for string keys. Keep the original matching path for possible non-string inputs. Preserve the fallback or fall-through for unknown keys. Call the handler outside any lookup error handler (`dispatch-by-string-equality`)
- give each branch a condition of its own, and keep one branch per condition (`duplicated-if-condition`)
- match on `next(first, None)`, compute the fallback in `case None`, and return the hit in `case hit`. Use a distinct sentinel when the iterator can yield `None`. Bind an intentionally eager default before calling `next` (`eager-next-default`)
- invert the test into a guard that returns first, such as `if not ok: return Err(problem)`. Write the work after the guard (`else-is-a-guard`)
- release the resource in a context manager, `with`, or a `try`/`finally` that owns it (`explicit-lifetime`)
- hash the open file in one call: `hashlib.file_digest(file, "sha256")` (`fixed-chunk-file-hash`)
- write the result as one expression, `return x.y if x is not None else None`, or take `x` as a value that is never `None` (`guard-return-none`)
- invert the test into a guard that leaves with `return` or `continue`, and write the work after it at the body's indent (`happy-path-is-flat`)
- invert the test and write the branch that acts: `if not ready: start()` (`if-pass-else-action`)
- end the `match` with `case _:`, and write `assert_never(subject)` there when the arms are meant to be exhaustive (`match-ends-in-a-catchall`)
- use a `{name: handler}` table for string keys. Keep the original matching path for possible non-string inputs. Preserve the fallback or fall-through for unknown keys. Call the handler outside any lookup error handler (`match-string-dispatch`)
- test the value itself: `if x:` (`pointless-bool-cast`)
- test the values themselves: `if a and b:` (`redundant-bool-in-condition`)
- end the loop body with its last statement; the loop moves on to the next item by itself (`redundant-continue`)
- return the value once, with no test: `return r` (`redundant-guard-same-return`)
- test the value itself: `if x:` is false for `None` and for empty (`redundant-none-empty-check`)
- apply the function over the values with `any`: `any(g(x) for x in (a, b, c, d))` (`repeated-function-or-chain`)
- join the skip conditions in one guard, `if item.a or item.b: continue`, or filter the source (`repeated-if-continue`)
- use `retry(on=Pending)[schedule](body)` with the matching failure. Keep the readiness check inside the body and one-time publication outside. For n attempts use `take(n - 1)` pauses after the first attempt (`retry-with-schedule`)
- bracket the group you mean: `(a & b) >> f` to run `f` on the pair, or `a & (b >> f)` to run it on `b` (`shift-under-and-is-bracketed`)
- write the fallback once: `stdout or ""` (`stdout-or-if-stdout`)
- start it with `group.create_task(...)` inside `async with TaskGroup() as group:`. For file operations, compose effects from `std.files` (`structured-tasks`)
- return the conditions joined in one expression: `return is_open(a) and is_open(b) and a == b` (`tail-predicate-chain`)
- test for the value and put it first: `x if x is not None else y` (`ternary-none-comparison`)
- return the conditions in one expression: `return a.ok and a.ready()` (`verbose-and-return`)
- write the shared statements once and choose only the value in an expression: `sign = 1 if x > 0 else -1` (`verbose-dict-elif-updates`)
- return the conditions in one expression: `return a.ok or a.ready()` (`verbose-or-return`)

## Functions

- call the target directly in place of a function that only passes its arguments on to another call (`STR001`)
- compose a public std effect with `>>`. For example, use `path >> read >> text` from `std.files` to read text. Keep blocking SDK calls behind one named shell adapter. When std provides `blocking.step`, declare that synchronous adapter with `@blocking.step` and pipe its input in, as in `folder >> worktree`. Import `blocking` from `std`. Ok and Err pass through. Use `@blocking.step(catching=OSError)` or a tuple for expected exceptions. Other exceptions propagate. Attach cleanup to the acquisition. Interruption waits for the active call before cleanup (`asyncio-to-thread`)
- move a cohesive operation and its callers to their owner and remove the superseded entry point (`class-method-count`)
- have the closure take the value and return the new one, and bind the result: `total = step(total, item)` (`closures-return-values`)
- provide the environment once at the runtime boundary. When the std pin supports inheritance, omit both keywords to inherit it or use `argv >> executed(env_add=overrides)` to overlay values at execution. Keep `env=` for a full replacement, including `env={}`. Supplying both is an error. Check the Environment requirement before changing a host copy (`command-environment`)
- compose the existing steps with `>>`. Keep `@do` when a later step also needs an earlier value (`compose-forwarded-steps`)
- compose dependent commands with `resolve >> command >> arguments >> command > run`. The next command starts only on success. Keep independent checks, recovery and cleanup explicit. Review the builder's thread and service lifetime (`dependent-commands`)
- for processes, use `std.command.command` for text on success and `CommandFailed` on nonzero exit, `std.command.executed` for bytes and exit status, or `std.command.command_status` for inherited output and a status. Use `command_lines` to stream stdout. Build the words with `argv = Argv(program, *arguments)` and pipe them in, as in `argv >> command`. To pass settings, use `argv >> executed(cwd=root) >> checked`. Use `std.command.executed` when nonzero status is data. A named step can read the status and bytes on `Exited` and apply the caller's decoding and failure policy. Launch and file errors return `OSError`. When your std pin supports stream routes, use `argv >> executed(stdin=payload, stderr=MERGED) >> judge` for merged capture. Omitted stdin gives EOF. Use `stdin=INHERIT` to read the parent's input. Both outputs default to capture. Use `stdout=PARENT_STDERR, stderr=INHERIT` to keep parent stdout clean, or `DISCARD` for a silent stream. Redirected streams return empty bytes. For a shared append log use `stdout=ToFile(path=log, mode="append"), stderr=MERGED`. A file route opens before launch and defaults to truncation. Capture first for atomic publication or to keep the old file on launch failure. Return the effect from `std.files` in the enclosing pipeline. Pipe bytes or text into the place that matches the write. Use `payload >> File(cache)` to publish a complete file. It stages beside the destination and replaces it atomically. Review ownership, ACLs and crash durability separately. Use `line >> Log(log)` for a log entry. Preserve the newline and encoding. A short write can leave a partial entry. Use `winner >> New(marker)` for a first writer. An existing file stays intact. Handle FileExistsError from a competing writer. Keep parent creation and error handling explicit. For structured data use `config >> encode(Toml(Config)) >> File(path)` or `encode(Json(Config, tags=Tags.OMITTED))` for untagged JSON. Keep the existing serializer when exact bytes matter. For directories, use `folder >> ensured_directory` from `std.files` for `mkdir(parents=True, exist_ok=True)` with the default mode. In a `@step` over `@do`, use `yield from (target.parent >> ensured_directory)` and return the target. Then use `prepare_parent >> locked[guard](replace)` to prepare the directory before taking the lock and replacing the file. Leave preparation out when the lock or write requires an existing parent. For other creation policies, keep a named shell operation that preserves the mode, handling of existing directories and missing ancestors, and any restriction on which directories below a root it can create. For `unlink()` or `missing_ok=False`, use `path >> unlinked` from `std.files`. A missing file fails the step. With `missing_ok=True`, use `(path >> unlinked).on(FileNotFoundError) | Ok(None)` for the removal alone. Do this before starting the tool so a missing executable still fails. Remove a symlink without touching its target. Skip existence prechecks. Let directory and permission errors prevent launch. For future outputs, use `path >> resolved_path` from `std.files` when only missing components are acceptable. It follows symlinks before `..` and reports loops, permission failures and non-directory ancestors. Use `dependencies >> resolved_path ^ FrozenList` for ordered paths. Check workspace membership separately. This can expose errors hidden by default resolution. With `std.blocking`, keep best-effort lookup if the caller relies on it using `blocking.call(path.resolve, catching=OSError)`. For required inputs, preserve `strict=True` so a missing input still fails with `path >> blocking.step(catching=OSError)(Path.resolve)(strict=True)`. Keep dynamic flags under caller control. For other direct I/O, move the call into an async `@effect` function (`direct-io`)
- give the method a collaborator through a field or a capability from `std.capabilities`, and bind the concrete implementation where the shell assembles the work (`effects-are-collaborators`)
- delete the `__init__`; the class inherits the default constructor (`empty-init`)
- give `@failing` or `@effect(failing=...)` a concrete success type that cannot contain the failure class (`failure-overlap`)
- write one helper that returns the row or `None`, and call it: `row = fetch_one_or_none(cursor)` (`fetchone-none-check`)
- return a lazy std.files step. Use `path >> file_kind` or `path >> file_size` to follow links. Use `path >> link_stat` for the link itself, including a dangling link, and `path >> file_stat` for its target. Read several fields from the same stat result. Preserve the original OSError for missing or inaccessible files (`file-metadata-pipeline`)
- keep at most two positional parameters, after `self` or `cls`, and put a `*` before the rest (`keyword-only-tail`)
- write the keywords out after a `*`, annotate the bag `**options: Unpack[Options]` with a `TypedDict`, or forward a `ParamSpec` as `**kwargs: P.kwargs` (`keywords-are-declared`)
- return a typed error from a named function, such as `def fail() -> Err[ValueError]: return Err(ValueError())` (`lambda-generator-throw`)
- declare one parameter per value, or unpack the sequence with a pattern: `match args: case [first, second]: ...` (`len-arity-raise`)
- when std provides `checked`, set `output = ToFile(path=log, mode="append")` and compose `argv >> executed(stdout=output, stderr=MERGED, stops=Stops.GROUP) >> checked` for CommandFailed on nonzero exit. Apply `.limited(seconds=seconds)` to the composed effect. Preserve cwd, env, group ownership and the deadline. A relative log opens in the parent's working directory. Opening or launching can fail with OSError. Success carries Finished with both text fields empty. Omit checked to keep every exit status as data (`logged-command`)
- start std once with `serve(server) > run` at application startup. Decorate `async def serve(server: MCPServer) -> Ok[int]` with `@effect`. In its body, use `await server.run_stdio_async()` and `return Ok(0)`. Await the work in handlers. Bind request capabilities for one request (`mcp-runtime-entry`)
- Use a span with `Effect.traced` from std.effect. (`measure-through-telemetry`)
- when std provides metrics, return a finite batch with `streamed(survivors.items()) >> survivor ^ write_metrics("standards")`. Import streamed from std.stream and the metric operations from std.telemetry. Build each reading with `gauge("mutation.survivors", count, attributes=tags)`, including zeros. Use `counter("checks.runs", delta=1)` only for a nonnegative increment. Preserve names, attributes and export failure handling. The consumer appends one line with a shared timestamp after success. Keep cumulative totals distinct from deltas and use written or Effect.traced for spans (`metric-export`)
- pass an existing named callable or define a function with `def` (`named-functions`)
- compose a pipeline in execution order, such as `read_input(path) >> parse >> validate` for an effect. For a stream use `rows >> step ^ FrozenList`. Run it once at the boundary. In synchronous code, pass a generator to its consumer or name the intermediate values. Plain record construction can stay together, and so can the fields of a record change, `amend(old, to(Record, field=value))` (`nested-calls`)
- use `yield from work` in `@std.effect.do` or `await work` inside an async effect. Return the effect from synchronous helpers. Start the runtime once at application startup with `work > run`. When an external host owns the loop and your std version provides it, enter with `await (work > run_async)` in its callback (`nested-effect-run`)
- record elapsed work in a span with `Effect.traced` and counts as OpenTelemetry metrics. Use Tuner to report them (`no-report-tables`)
- read the value from `self` in the method, or make the parameter required (`optional-param-self-getter-fallback`)
- declare the function with `@blocking.step` and pipe its first argument in: `folder >> worktree(depth=1)`. For expected exceptions, declare it with `@blocking.step(catching=OSError)`. For a library function, name the step once: `resolved: Final = blocking.step(catching=OSError)(Path.resolve)`, then `path >> resolved(strict=True)`. If the function accepts no named settings, wrap it in one that does (`partial-blocking-call`)
- pass the single argument positionally when either spelling works, as in `normalize(text)`. Keep a required keyword (`positional-single-argument`)
- loop over a constant sequence of validators: `for validate in VALIDATORS: validate(x)` (`repeated-validation-calls`)
- return an `Iterator` from a single-pass producer, including an exported one, and let the reader collect it where needed. For a reusable or indexed sequence, keyed mapping or ordered set, declare `std.collections.OrderedSequence`, `std.collections.OrderedMapping` or `std.collections.OrderedSet` and return a frozen value (`return-the-stream`)
- when your std pin provides `run_async`, use `await (work > run_async)` in an external host callback. Configure the terminal with keyword options, as in `await (work > run_async(core_limit=1))`. Inside a std effect, use `await work` (`run-async-argument`)
- compose the steps with `>>` and finish with `work > run`. Give configuration to the terminal, as in `source >> process > run(core_limit=1)`. In an external async host use `await (work > run_async)` (`run-terminal`)
- use `std.files.temp_directory` for scratch space. For one check, bind `during = workspace.built_by(temp_directory(prefix="check-"))` on a `workspace` capability for Path, then return `during(workspace >> check)`. The directory closes before the next step, including on failure or cancellation. A bare `temp_directory() >> check` lasts until the enclosing scope exits. Use `std.files.allocate_directory` when the caller owns cleanup. When the std pin supports runtime temporary directories, omit `inside=` to read TMPDIR from the active Environment at execution. An empty or missing TMPDIR uses the system default. Keep a concrete `inside=path` for staging or an isolated tool environment. Review any changes in cleanup error handling (`scratch-directory`)
- use `std.runtime.reserved_cores` with a shared user cache. For a fresh four-job limit, bind `reserve = jobs.built_by(reserved_cores(at_most=4, wait=True))` on an int capability. Return `reserve(jobs >> mutants)` to release slots after this check, including on failure or cancellation. The tool gets the count actually granted. If you hold one slot, request only the extras with `reserved_cores(at_most=3) >> partial(add, 1)` without waiting. A nonblocking reservation can return zero. Keep ownership explicit when a fork inherits locks (`shared-cpu-reservation`)
- keep application messages in the logger. Record measured work with `Effect.traced` and send aggregate counts as OpenTelemetry metrics (`telemetry-over-logging`)
- write a function that takes the constructor's arguments with the method's. A `@final` class that overrides a recognized framework hook already has the base's public interface (`too-few-public-methods`)
- take the fields as required keyword parameters, or pass the caller's updates through as they came (`update-if-present-dict`)
- give the parameter its default in the signature: `def f(x: int = 1)` (`verbose-none-default`)
- test at the call site with `re.fullmatch(PATTERN, text)`, or a string method such as `text.isidentifier()` (`wrapper-isvalid-oneliner`)
- `yield` each value from the loop. Readers that need to reuse the result collect it with `FrozenList.of(events(payloads))` (`yield-the-stream`)

## Types

- annotate a collection as `OrderedSet` or `OrderedCollection` from `std.collections` (`IMM005`)
- from `std.collections`, accept `OrderedSequence[T]` for reads and use `FrozenList[T]` for frozen values. For mappings, accept `OrderedMapping[K, V]` for reads and use `FrozenOrderedDict[K, V]` for frozen values (`IMM006`)
- accept the abstract type it reads through, such as `OrderedSequence`, `OrderedMapping`, or `OrderedSet` from `std.collections` (`accept-abstract`)
- write the declared attribute, `self.field = value`, and build a changed frozen record with `amend(old, to(Record, field=value))`, importing `amend` and `to` from `std.record` (`attributes-are-declared`)
- give the field an enum or a union of records whose cases name its values (`bool-field`)
- use a predicate such as `def is_count(value: object) -> TypeGuard[int]` to narrow to integers while excluding Boolean values (`bool-numeric-triple-guard`)
- accept an enum or a union of records so callers can name their choice (`bool-parameter`)
- decode the nested payload into `@record`s where it enters and read named fields such as `config.section.name`. For an index with dynamic keys, declare the nested mapping's key and value types and use a typed mapping as the fallback (`chained-dict-get`)
- call the class by its name, `Held(...)`, and declare each class with a `class` statement (`classes-are-named`)
- in the shell, spell the parameters with `Callable[[int], str]` or preserve them with `ParamSpec`. Pass computed values into core or name the required behaviour with a protocol (`closed-callables`)
- declare fixed shapes as independent `TypedDict` classes with `closed=True`. For additional keys, specify their value type with `extra_items=` (`closed-typeddict`)
- when std preserves declared defaults, pass only supplied values. Omission keeps the record default. Preserve explicit zero and repeated options. Return `validated(values, Schema)` from std.codec for a single synchronous check. Keep `decode(Schema)` in a pipeline and retain independent configuration layers (`copied-record-defaults`)
- declare the fields on the class, and build a changed value with `amend(old, to(Record, field=value))` from `std.record` or a named constructor (`declared-class-hooks`)
- decode an extensible report with `Json(Case).parse(text)` or `path >> read >> decode(Json(Case))`. Give each partial record its own `@record(unknown="ignore")` and use `@keyed(camel)` for wire names. Keep owned schemas strict and keep real conversions in named steps (`decode-report-record`)
- decode the nested data into `@record`s where it enters, and read named fields: `config.build.cache.path` (`deep-dict-access`)
- annotate each parameter with the type the function needs, and decode untyped input into it where it enters (`defensive-function-isinstance-heavy`)
- annotate the parameters without `None`, resolve missing values where the input enters, and pass the resolved values in (`defensive-function-nullable-heavy`)
- annotate the parameters with the types they need, and decode untyped input into them once, in the shell where it enters (`defensive-isinstance-raise-heavy`)
- annotate the parameter with the type it needs, `def f(x: int)`, and let the type checker hold callers to it (`defensive-isinstance-return`)
- take parameters that are never `None` and resolve missing values once in the caller, or chain the steps through a `Result` from `std.result` (`defensive-none-return-heavy`)
- annotate the parameters with the types the function reads, without `None`, and resolve them where the input enters (`defensive-validator-returnmix`)
- delete the property and read the attribute; name the field for what the property was called (`direct-attributes`)
- when the kind determines behaviour, match on distinct record variants such as `case Function():`. Keep independent labels as data and pass them through directly (`dispatch-on-a-kind-field`)
- use a mapping for a lookup. When callers need the enum type, give each member a frozen record value with the classification, such as `language.value.family`. Use `@unique` to catch equal values. For all members, iterate the enum (`enum-member-set`)
- declare the union and use `validated(payload, json.External[Output])` or `text >> decode(Json(json.External[Output]))` from std.codec. Use `json.External[Output]` on a nested field. This keeps one outer key naming the record, validates only its body and rejects a second $type. Check accepted inputs and error messages before changing the decoder (`external-record-dispatch`)
- use `Path` for paths on the host filesystem. Use `PurePosixPath` when the format specifies POSIX syntax, such as a Git tree entry. Give serialized input a text name such as `path_text` and decode it where it enters. Use a domain name such as `json_pointer` for other kinds of addresses. (`filesystem-path-type`)
- annotate the parameters with the types the work needs, and decode the input into them once, where it enters (`function-with-many-type-guards`)
- name the element type. Accept `OrderedMapping[str, int]` for a lookup and store `FrozenOrderedDict[str, int]` for a frozen mapping. Use a `@record` or a `Protocol` for named fields (`generic-with-any`)
- use `Path` for a file on the host. Keep a repository name as `PurePosixPath` until you locate the file with `root / name` (`host-filesystem-path`)
- keep the shared fields on one record and carry the choice as a typed label. Use separate variants when the choice changes the data or behaviour (`identical-record-branches`)
- declare it with the type keyword: `type Name = ...` (`implicit-type-alias`)
- accept the type the operation needs and decode external input where it enters. When variants genuinely need different behavior, use class patterns in a `match`. An `__eq__` method may guard its operand before returning `NotImplemented` for an unsupported type. (`isinstance-branch`)
- annotate the parameter with the type it needs, `def f(x: int)`, and decode untyped input into it in the shell where it enters (`isinstance-guard-raise`)
- match the input variants and return an existing target value directly (`isinstance-return-constructor`)
- dispatch with class patterns: `match x: case int(): return "int" case str(): return "str"` (`isinstance-return-ladder`)
- give the bounded value a domain type that checks the bound where it is built, and take that type as the parameter (`isinstance-then-bound-check`)
- name the fields in a `@record` or a `NamedTuple`, and read them by name: `row.width` (`long-tuple-unpacking`)
- define `MISSING: Final = sentinel("MISSING")` at module level and compare with `is` (`module-object-sentinel`)
- take parameters that are never `None`, and resolve missing values once where the input enters (`multi-none-or-chain`)
- match the pair once: `match (left, right): case (int(), int()): return left == right` (`mutual-isinstance-or-and`)
- name the fields in a `@record` or a `NamedTuple`, and return that; a tuple whose every element is a type parameter of the enclosing function or class may stay (`name-the-fields`)
- name each attribute the code reads, and declare each field the class holds (`namespaces-are-declared`)
- decorate a record `@record` and an exception `@error`, both from `std.record` (`no-dataclass`)
- read a declared field, call the operation the dunder stands for, or keep the name in a field of its own; `__await__` may hand over another awaitable's `__await__`, since `await` has no synchronous form (`no-reflection`)
- hold the other object in a field and call it, or name the shared shape as a `Protocol` the class satisfies; the check reports this only when the base comes from the file's own package (`own-hook-base`)
- join named segments with `base / child`. Use `Path(text)` for a filesystem path supplied as text and `Path(*segments)` for a sequence of components. (`path-composition`)
- set the attribute in `__init__` and annotate it without `None`, so every method can read it as it is (`per-method-assert-not-none`)
- when the std pin supports Protobuf, install the protobuf extra and pass the generated message class to `decode(Protobuf(Index))` from `std.codec`. For bytes already in memory, handle the Result from `Protobuf(Index).parse(data)`. Keep projection and merge policy in the caller. For byte-preserving updates use `fields(data)` from `std.codec.protobuf` and copy the original slices including each tag and length (`protobuf-input`)
- use a frozen collection of value types or a record. Keep live runtime objects in a regular class (`record-field-value-type`)
- use `@keyed(camel)` from `std.schema` or `@keyed({"job_limit": "jobs"})` for aliases. Keep the unknown-field policy on `@record` and review any other settings before removing `@with_config` (`record-key-policy`)
- put the fields whose presence depends on the choice in separate record variants. Keep shared fields on the enclosing record. For independent settings, keep the closed choice and optional value together on one record. Keep a fixed wire layout on a `@closed_record` and convert it at the boundary (`record-tagged-union-discriminator`)
- import `field`, `fields`, `amend`, `to`, `asdict` and `is_record` from `std.record`, beside `record`, `stateful` and `error` (`records-come-from-std`)
- annotate the value without `None` and convert it as it is: `str(x)` (`redundant-coerce-to-str`)
- annotate the parameters with the types they need, and decode untyped input into them in the shell where it enters (`repeated-isinstance-validation`)
- return a `Result` from `std.result` whose `Err` names the condition that failed, or take inputs that already meet the conditions (`return-none-guard-ladder`)
- read `proc.returncode` as it is; it is an `int` already (`returncode-int-cast`)
- wrap the result in the domain type: `return Money(total * (1 - rate))` (`rewrap-the-domain-type`)
- put the more specific record first, reject unknown fields or give each variant a distinct Literal on the same wire key. Use @keyed for foreign names. Keep validation free of side effects because rejected candidates can run it too. Declare the constraints and let std select the variant with `text >> decode(Json(Event))` or `validated(value, Event)` (`shadowed-record-variant`)
- drop the annotation and specialise the call: `nothing = Jump[range](found=(), resume=0)` (`specialise-the-call`)
- declare the input type and use `std.codec.Json(Record)` for JSON or `std.codec.validated(value, Record)` for Python data. Keep scalar types exact. Use `std.schema.TextForm` for domain types stored as text. Only std owns Pydantic validation and serialization (`std-codecs`)
- annotate it `Iterator[...]`, `AsyncIterator[...]`, `Generator[...]`, `AsyncGenerator[...]` or std's `Steps[...]`: one pass consumes a stream (`stream-is-an-iterator`)
- parse the text where it enters into a domain type such as `PurePosixPath`, `Glob`, `ModuleName` or a typed identifier (`stringly-typed-field`)
- hold the other object in a field or share its `Protocol`. For a framework, use a `@final` class with `@override` methods. State in `__init__` requires a recognized framework base and documented hooks (`structural-inheritance`)
- when std preserves quoted TOML strings, use `TomlTable` or `TomlValue` from std.codec for generic data. Keep frozen containers with the existing `FrozenTomlValue` in Standards. Remove the extra Field ordering. Keep explicit precedence when a domain type should win (`toml-scalar-order`)
- dispatch with class patterns: `match x: case int(): ... case str(): ...` (`type-probe-ladder`)
- declare the union and dispatch on it with `match subject: case A(): ... case B(): ...` (`type-tests-are-variants`)
- drop the type argument and give the type where the value lands: `names: FrozenList[str] = FrozenList.of(found)` or `sizes: FrozenOrderedDict[str, int] = FrozenOrderedDict.of_pairs(pairs)`, or a declared return or parameter type (`type-the-reader-by-its-target`)
- annotate it `-> TypeIs[T]`, where `T` is the class it tests or the union of the classes (`typeis-predicate`)
- use `decode(Utf8) >> decode(Json(Schema))` for UTF-8 bytes. Check the command status first and keep raw stderr on failure. For a synchronous result, bind `Utf8.parse(data)` then `Json(Schema).parse(text)`. Use only the JSON step for text (`utf8-json`)
- when std provides it, return `validated(value, Schema)` from `std.codec`. It checks one parsed value, including a whole mapping or sequence, and returns a Result immediately. Keep `decode(Schema)` in a larger pipeline. Keep the JSON check when the wire format matters. Removing a round trip can change the accepted values and turn Invalid JSON into Invalid data (`validate-parsed-value`)

## Errors

- validate the input once where it enters, by decoding it into a domain type, and pass that type into the helper (`defensive-fstring-raise-heavy`)
- annotate the parameter with the type it needs, and decode untyped input into that type once, in the shell where it enters (`defensive-validator-function`)
- decode the input into a domain type that enforces the value constraint where it enters (`double-guard-same-value`)
- declare the fields the error carries, such as `line: int` in an `@error` class, or reuse an existing error type (`empty-exception-subclass`)
- return a `Result` from `std.result`: `Ok(value)` on success, `Err(...)` on failure (`go-style-err-tuple-return`)
- declare the vendor exceptions a shell function handles with std's `@catching(...)` decorator (`guarded-vendor-calls`)
- read the file once with `path >> read` from `std.files` and handle the resulting `OSError` if the read fails (`lbyl-isfile-before-open`)
- decorate the function with `@catching(...)` from `std.result`, or from `std.effect` for an async step, naming the exceptions it turns into an `Err`; any other exception stays a defect (`no-try-except`)
- decode the input into a domain type where it enters, and take that type, so the function has nothing left to reject (`raise-guard-ladder`)
- check the conditions in one validator that returns a `Result` from `std.result`, and return its `Err` (`repeated-if-return-error`)
- return a `Result` from `std.result` and `match` it: `case Ok(value): ... case Err(error): ...` (`tuple-value-err-caller-unpack`)

## Imports

- import the name as it is; when it clashes with a builtin or another name in the module, import the module and write `module.name`. In a module listed under `[tool.standards] interfaces`, use `from module import Name as Name` for an explicit public re-export (`imports-keep-their-names`)
- import unconditionally at the top of the module, and pass a dependency that varies in as a parameter (`static-imports`)
- import the module with an `import` statement (`static-modules`)
- Use `std.telemetry.written` at the entry point and `Effect.traced` to report work. (`telemetry-configured-once`)

## Layers

- list in `[tool.standards] pure` only a module that a core module imports and no layer contract or built-in pure module covers (`PUR002`)
- Declare each command as a frozen record and read it with `ARGV >> parsed(Record)` from `std.program`. Give `parsed` a union of records for several commands, named after their classes. Type each field as `Positional[T]`, `Option[T]` or `Flag[T]` and put its default in the same place, for example `depth: Option[int] = Option(default=1, text="maximum hops")`. Use a value type such as `class Depth(Whole, least=0)` for a bound. (`command-record-parser`)

## Collections

- build a set as `FrozenOrderedSet` from `std.collections`, which keeps insertion order; a set literal stays fine as the right side of `in` (`IMM004`)
- reach a value through a named field, a mapping lookup, iteration or unpacking. For a position in a frozen sequence, use local names and check `position < 0 or position >= len(items)`. Return the invalid-position error in the guard, then read `items[position]` in the next statement (`IMM007`)
- use `[item] = items` to unpack exactly one item. Both `(item,) = items` and `item, = items` hide the length check in a comma. Unpacking raises `ValueError` for empty or longer inputs (`IMM008`)
- compose `std.stream.each(step, at_once=1)` after a step that returns a collection. Use `Ok(items)` to start from a whole collection. Set a limit for concurrent work. Keep formerly unbounded work explicit with `at_once=None` when upgrading to a serial default. Preserve spacing, sorting and failure order. Serial failure can leave the rest of an iterator unread. Keep `stream >> step ^ FrozenList` for streams (`collection-pipeline`)
- return a generator such as `(value for line in rows if (value := parse(line)) is not None)`. Use `FrozenList` when callers need a reusable sequence (`comprehension-past-a-guard`)
- collect it once with `FrozenList.of($NAME)` where it is built, and traverse the collection (`consume-iterator-once`)
- read with `d.get(key)` and test for `None`, so an empty value stays apart from a missing key: `if (value := d.get(key)) is not None:` (`dict-get-empty-string-default`)
- name the fold: `sum`, `math.prod`, `min`, `max`, `any`, `all`, `str.join`, a union or unpacking, or `functools.reduce` over a generator. For effectful steps, compose a std pipeline with `first() >> step` and execute it with `> run` at the boundary (`fold-the-accumulator`)
- iterate the sequence, `for x in xs:`, or pair each item with its index: `for i, x in enumerate(xs):` (`for-range-len`)
- match on the lookup: `match d.get(key):` with `case None:` and `case found:` (`get-then-none-check`)
- relate the pairs with `pairs ^ related()`, importing `related` from `std.consumers`, and read a key's values with `relation.at(key)` (`hand-built-relation`)
- test the container itself: `if not xs:` when empty, `if xs:` when not (`len-as-condition`)
- test the container itself: `if xs:` (`len-comparison`)
- when your std pin supports the limit, use `if ids ^ duplicated(at_most=1):` for a truth test. To name the first hit, use `match ids ^ duplicated(at_most=1):` with `case [repeated]:` and `case _:`. A repeated `None` gives `[None]`. No hit gives `[]`. In `ABBA`, the repeated value is `B` and the final `A` stays unread. Pass computed keys as a generator. Keep the full scan when reading the tail matters (`limit-duplicates`)
- build from the mapping itself, which iterates its keys: `FrozenList.of(d)` (`list-dict-keys`)
- write a generator in the constructor: `FrozenList.of(str(x) for x in xs)`, with `if` for a filter (`list-map-filter`)
- count the occurrences with `words ^ tallied()`, importing `tallied` from `std.consumers` (`manual-dict-counter-if-else`)
- take the first match with `next`: `next((item for item in items if item.ok), None)` (`manual-find-return-none`)
- sort a generator in the return: `return sorted(item.name for item in items)` (`materialize-then-sort-return`)
- keep first-seen unique values in an `OrderedSet` and use an `OrderedSequence` when positions matter. Accept `Iterable` for one traversal or `OrderedCollection` for repeatable traversal. Use `items ^ duplicated()` with `duplicated` from std.consumers to test for duplicates (`nested-frozen-collection-conversion`)
- iterate a source that holds no `None`, filtered where it is built, and annotate its element type without `None` (`none-continue-in-loop`)
- create the iterator on each run inside a step, such as `parse_report = step(numbered) >> each(parse_line)` and `report >> parse_report`. For incremental reads create it inside an `@stream` source. Use `FrozenList.of(rows)` once only for a finite snapshot shared across runs. Buffering changes memory use, timing and early termination (`one-shot-pipeline-input`)
- use a named field, mapping lookup, iteration, or unpacking (`operator-item-access`)
- name the idea: move the conditions into a predicate, `if is_selectable(cell, player=player)`, or a nested stream into a function of its own (`readability-budget`)
- a record enters the pipeline once, even when empty. For its rows use `streamed(report) >> rule_id` from std.stream, or select a collection field only if it represents exactly the same rows. Pass the record directly to a step that summarizes it (`record-as-stream`)
- look each item up in a constant mapping: `FrozenList.of(label for code in codes if (label := LABELS.get(code)) is not None)` (`repetitive-list-append-elif`)
- sort the mapping itself, which iterates its keys: `sorted(d)` (`sorted-dict-keys-wrap`)
- sort the pairs with `pairs = sorted(d.items())` and return `FrozenOrderedDict.of_pairs(pairs)` (`sorted-key-indexed-dict-comprehension`)
- pass a generator expression: `sorted(f(x) for x in xs)` (`sorted-list-comprehension-wrap`)
- store the collected values, a `FrozenList` or a `frozenset`, and hand out a fresh iterator from a method (`stateless-fields`)
- map each character to its token in a constant `FrozenOrderedDict`, look the character up, and build the tokens in one expression (`tokenizer-char-append-branch`)
- give one default: `data.get("name", "anonymous")`, or `data.get("name") or "anonymous"` when an empty value counts as missing (`triple-attr-none-default-chain`)
- iterate the source directly: `for x in xs:` (`unnecessary-list-call`)
- read with `d.get("name")`, or `d.get("name", default)` (`verbose-dict-key-access`)
- select the missing items in one expression: `FrozenList.of(item for item in required if item not in present)`, with `present = FrozenOrderedSet.of(target)` (`verbose-missing-remove-loop`)
- keep each pair together in one sequence of records, `for point in points: f(point.x, point.y)`, or iterate a mapping's `.items()` (`zip-pairs-by-position`)

## Text

- parse with the one conversion the format calls for: `int(text)` for an integer, or `float(text)` and keep the float (`double-conversion-int-float`)
- join the patterns into one alternation, `re.search("a|b", text)`, and return the value once (`duplicate-regex-return`)
- pass a generator expression: `"".join(str(x) for x in xs)` (`join-list-comprehension`)
- look the text up in a constant mapping: `FLAGS.get(text)` with `FLAGS = FrozenOrderedDict.of({"true": True, "false": False})` (`manual-bool-str-parse`)
- convert with `float(text)`, which reads `1` and `1.5` alike, in a function decorated with `@catching(ValueError)` from `std.result`, so text that isn't a number becomes an `Err` (`manual-float-dot-check`)
- join the parts in one call: `" ".join(parts)` (`manual-line-continuation-join`)
- strip the quotes in one call: `text.strip('"')` (`manual-quote-strip`)
- remove the prefix in one call: `text.removeprefix(prefix)` (`manual-removeprefix-replace`)
- pass the paths from the shell to the formatter and use `entry.relative_to(root).as_posix()` for each name (`oswalk-relpath-sep-replace`)
- strip once and test the result: `if not (text := line.strip()): continue` (`redundant-blank-check`)
- remove the suffix in one call: `name.removesuffix(".py")` (`suffix-slice-removesuffix`)
- format the values in an f-string: `f"{x}{y}"` (`verbose-string-concat-str`)
- format the value into the literal with an f-string: `f"n={x}"` (`verbose-string-literal-plus-str`)
- convert once, to the type you need: `str(x)`, or parse to an `int` and keep the `int` (`verbose-type-conversion-chain`)
- put HTML in .html, CSS in .css, and scripts in .ts or .tsx assets (`web-literal-source`)

## Tests

- assert on the value the code under test returns, such as `assert parsed(raw) == expected` (`assert-meaningful`)
- use a Hypothesis strategy, fixed test data or a controlled clock (`deterministic-test-input`)
- commit the input as a Hypothesis `@example` (`hypothesis-explicit-seed`)
- use round-trip, idempotence and metamorphic properties for pure core logic, test the shell with examples at its seam, and leave draw settings to the active Hypothesis profile (`hypothesis-profile-owned`)
- pass the collaborator or the environment in as a parameter, and hand the test a fake runner or a temporary folder (`no-monkeypatch`)
- call the shared setup from the test as a helper function; build an expensive result that no test mutates once, in a helper cached with `functools.cache` (`setup-from-helpers`)
- call the rule's function, or run its case through the in-process case runner `standards_testkit.cases.ran`; only a test file declared in `[[e2e]]` in checks.toml starts the program, at most 8 times (`starts-own-program`)
- test one shell module per file. Fake collaborators reached through test helpers or pytest fixtures, or use a versioned recording. The check follows static fixture requests, including autouse and usefixtures. It skips dynamic getfixturevalue calls and plugin discovery (`test-shell-boundary`)

## Modules

- import `main` from the shell in `__main__.py` and put only raise SystemExit(main()) under if **name** == "**main**"; point each project.scripts entry to its own <package>.**main**:main (`cli-main`)
- move the call into a function the entry point calls, or under `if __name__ == "__main__":` (`pure-import-time`)
- write the code in the source and import the module with an `import` statement (`static-builtins`)
- delete a function, class, variable or import that no code outside tests uses, together with the tests that only exercise it (`unused`)

## In core modules

These rules apply only to core modules. A core module imports only core modules, the pure standard library modules and what its part's `[tool.standards] pure` lists. The project's settings say which modules are core:

- In `.`, the layer contracts in `pyproject.toml` make `librarian.core` core, and `[tool.standards] pure` lists `google.protobuf.descriptor_pb2`, `google.protobuf.descriptor_pool`, `google.protobuf.message_factory`, `packaging.specifiers`, `packaging.version` and `std.codec`.

### Functions

- take plain values or synchronous streams of values in public core functions, and keep streams out of fields. A plain `def` that returns `std.effect.Effect` can take a port declared as the payload of a std service or capability. Bind that port in the shell, along with files, clients and callbacks (`PUR003`)

### Imports

- import in a core module only core modules, the pure standard library modules and what `[tool.standards] pure` lists; import the rest in the shell and pass its results into the core (`PUR001`)

### Layers

- read the time in the shell and pass it into the core (`clock-read`)
- return `Err(...)` from `std.result` and declare a `Result` return type (`core-no-raise`)
- iterate over a finite collection with `for`, or fold the steps with `functools.reduce` (`core-no-while`)
- match the `Result` the call returns and handle its `Err`, or return the result to the caller (`handle-results`)
- call it in the shell and pass its result into the core (`the-core-touches-nothing`)
- declare the `TypedDict` in the shell, where the effect that receives the payload decodes it into a domain type, and pass that domain type into the core (`typeddict-in-shell`)

## The ruff profile

- Every ruff rule is on, except `D`, `DOC`, `line-too-long`, `doc-line-too-long`, `missing-trailing-comma`, `missing-copyright-notice`, `return-in-generator`, `typing-only-first-party-import`, `typing-only-third-party-import`, `typing-only-standard-library-import`.
- `pylint.max-statements` is 20.
- `pylint.max-public-methods` is 12.
- These APIs are banned: `threading`, `multiprocessing`, `datetime.datetime.now`, `datetime.datetime.utcnow`, `datetime.datetime.today`, `datetime.date.today`, `uuid.uuid1`, `uuid.uuid4`, `random.random`, `random.randint`, `random.randrange`, `random.uniform`, `random.choice`, `random.choices`, `random.sample`, `random.shuffle`, `random.getrandbits`, `random.seed`, `json.load`, `json.loads`, `json.JSONDecoder`, `tomllib.load`, `tomllib.loads`, `csv.reader`, `csv.DictReader`, `csv.writer`, `csv.DictWriter`, `msgpack.unpack`, `msgpack.unpackb`, `msgpack.Unpacker`, `cbor2.load`, `cbor2.loads`, `pickle`, `_pickle`, `cPickle`, `copy`, `copyreg`, `marshal`, `shelve`, `ast.literal_eval`, `orjson.loads`, `ujson.load`, `ujson.loads`, `simplejson.load`, `simplejson.loads`, `simplejson.JSONDecoder`, `tomli.load`, `tomli.loads`, `toml.load`, `toml.loads`, `yaml.load`, `yaml.load_all`, `yaml.safe_load`, `yaml.safe_load_all`, `yaml.full_load`, `yaml.full_load_all`, `yaml.unsafe_load`, `yaml.unsafe_load_all`, `pydantic_core.SchemaValidator`, `pydantic_core.from_json`, `typing.cast`, `typing.no_type_check`, `typing.no_type_check_decorator`, `typing.TYPE_CHECKING`, `typing.TypeVar`, `typing.ParamSpec`, `typing.TypeVarTuple`, `typing.Generic`, `typing.TypeAlias`, `typing_extensions.TypeVar`, `typing_extensions.ParamSpec`, `typing_extensions.TypeVarTuple`, `typing_extensions.Generic`, `typing_extensions.TypeAlias`.

## The basedpyright profile

- basedpyright checks in `all` mode.
