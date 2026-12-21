---
name: standards-python
description: The standards' rules for Python code. Use whenever you write or edit Python code.
---

# The Python standards

`checks skills` writes this file from the rules the project enables; change a rule, then rerun it. Each rule's failing and passing example is in [examples.md](examples.md).

## Naming

- give each value a name of its own, such as `stripped` and then `lowered`, or fold a loop's values with a comprehension or `reduce` (`name-each-value`)
- drop the binding from its scope or signature, or build a new container without the entry (`names-stay-bound`)
- name the member for the value it stands for and assign `auto()` (`strenum-auto`)

## Immutability

- build the mapping in one expression with the choice in the value: `FrozenOrderedDict.of({key: 1 if flag else 2})` (`conditional-same-target-subscript-assign`)
- annotate the module-level name `Final` and decorate the class `@final` (`declarations-are-final`)
- use `OrderedSequence`, `OrderedMapping`, or `OrderedSet` to read a collection. Use `FrozenList`, `FrozenOrderedDict`, or `FrozenOrderedSet` when the annotation promises a frozen value (`immutable-annotations`)
- build a `FrozenList`, `FrozenOrderedDict` or `FrozenOrderedSet` from std.collections (`immutable-constructors`)
- build a `FrozenList`, `FrozenOrderedDict` or `FrozenOrderedSet` from std.collections; a membership test searches a set display; a module that imports pygit2 may pass a list display straight to a call, since its API demands a list (`immutable-literals`)
- build the mapping in one expression and iterate that: `totals = FrozenOrderedDict((row.key, row.value) for row in rows)` (`init-populate-iterate-dict`)
- build the set in one expression: `FrozenOrderedSet(tag for row in rows for tag in row.tags())` (`manual-set-union-loop`)
- construct the merge once and freeze it: `FrozenOrderedDict.of({key: value for patch in patches for key, value in patch.items()})` (`mapping-merge`)
- drop duplicates in order with `FrozenOrderedSet(items)`, or map each key to a value with `FrozenOrderedDict((key, value) for key in keys)`, both from std.collections (`no-fromkeys`)
- build a new container and return it, and leave the parameter as it came (`parameters-are-not-mutated`)
- build the mapping in one expression: `FrozenOrderedDict((name, g(value)) for name, value in fields.items())` (`repeated-dict-key-assignment`)
- build a new record with `replace(record, field=value)` (`replace-the-record`)
- return an `Iterator` for a single pass. For a reusable contract, return a frozen value through `std.collections.OrderedSequence`, `std.collections.OrderedMapping` or `std.collections.OrderedSet` (`return-concrete`)
- return a new collection: `return FrozenList(x + 1 for x in xs)` (`slice-assign-listcomp-self`)
- build a `FrozenList(...)` from std.collections (`variadic-tuple`)
- build the mapping in one expression: `FrozenOrderedDict((row.key, row.value) for row in rows)` (`verbose-dict-update`)

## Control flow

- keep each function's cognitive complexity at 10 or under: return early, match on the shape, and move a nested branch into a named function (`STR002`)
- bind the value in the test and test the binding itself: `if found := parse(row):` (`bind-in-the-test`)
- write the value in the head: `match parse(raw):` when no arm reads it, `match (parsed := parse(raw)):` when one does (`bind-the-match-subject`)
- bound it: take a known number with `islice`, stop on a condition with `takewhile`, or iterate a finite source (`bounded-iteration`)
- run a side effect in a `for` loop, `for x in xs: print(x)`, and keep comprehensions for the values they build (`comprehension-used-but-ignored-result`)
- `match` on the variable, `match x: case 1: ... case 2: ...`, or chain the tests with `elif` (`consecutive-if-same-variable`)
- return the value in one expression: `return x or None`, or `return x` when the falsy value may pass through (`defensive-if-return-same`)
- use a `{name: handler}` table for string keys. Keep the original matching path for possible non-string inputs. Preserve the fallback or fall-through for unknown keys. Call the handler outside any lookup error handler (`dispatch-by-string-equality`)
- give each branch a condition of its own, and keep one branch per condition (`duplicated-if-condition`)
- invert the test into a guard that leaves first, `if not ok: raise`, and write the work after it one indent shallower (`else-is-a-guard`)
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
- bracket the group you mean: `(a & b) >> f` to run `f` on the pair, or `a & (b >> f)` to run it on `b` (`shift-under-and-is-bracketed`)
- write the fallback once: `stdout or ""` (`stdout-or-if-stdout`)
- start it with `group.create_task(...)` inside `async with TaskGroup() as group:`; for blocking work, await `asyncio.to_thread(...)` (`structured-tasks`)
- return the conditions joined in one expression: `return is_open(a) and is_open(b) and a == b` (`tail-predicate-chain`)
- test for the value and put it first: `x if x is not None else y` (`ternary-none-comparison`)
- return the conditions in one expression: `return a.ok and a.ready()` (`verbose-and-return`)
- write the shared statements once and choose only the value in an expression: `sign = 1 if x > 0 else -1` (`verbose-dict-elif-updates`)
- return the conditions in one expression: `return a.ok or a.ready()` (`verbose-or-return`)

## Functions

- call the target directly in place of a function that only passes its arguments on to another call (`STR001`)
- have the closure take the value and return the new one, and bind the result: `total = step(total, item)` (`closures-return-values`)
- move the call into an async `@effect` function (`direct-io`)
- delete the `__init__`; the class inherits the default constructor (`empty-init`)
- give `@failing` or `@effect(failing=...)` a concrete success type that cannot contain the failure class (`failure-overlap`)
- write one helper that returns the row or `None`, and call it: `row = fetch_one_or_none(cursor)` (`fetchone-none-check`)
- keep at most two positional parameters, after `self` or `cls`, and put a `*` before the rest (`keyword-only-tail`)
- write the keywords out after a `*`, annotate the bag `**options: Unpack[Options]` with a `TypedDict`, or forward a `ParamSpec` as `**kwargs: P.kwargs` (`keywords-are-declared`)
- write a `def` that raises: `def fail() -> Never: raise ValueError` (`lambda-generator-throw`)
- declare one parameter per value, or unpack the sequence with a pattern: `match args: case [first, second]: ...` (`len-arity-raise`)
- pass an existing named callable or define a function with `def` (`named-functions`)
- read the value from `self` in the method, or make the parameter required (`optional-param-self-getter-fallback`)
- loop over a constant sequence of validators: `for validate in VALIDATORS: validate(x)` (`repeated-validation-calls`)
- return an `Iterator` from a single-pass producer, including an exported one, and let the reader collect it where needed. For a reusable or indexed sequence, keyed mapping or ordered set, declare `std.collections.OrderedSequence`, `std.collections.OrderedMapping` or `std.collections.OrderedSet` and return a frozen value (`return-the-stream`)
- write a function that takes the constructor's arguments with the method's (`too-few-public-methods`)
- take the fields as required keyword parameters, or pass the caller's updates through as they came (`update-if-present-dict`)
- give the parameter its default in the signature: `def f(x: int = 1)` (`verbose-none-default`)
- test at the call site with `re.fullmatch(PATTERN, text)`, or a string method such as `text.isidentifier()` (`wrapper-isvalid-oneliner`)
- `yield` each value from the loop. Readers that need to reuse the result collect it with `FrozenList(events(payloads))` (`yield-the-stream`)

## Types

- annotate a collection as `OrderedSet` or `OrderedCollection` from `std.collections`, or as `Membership` from `std.collections` when the code only tests membership (`IMM005`)
- annotate a homogeneous sequence as `FrozenList[T]` and a read-only mapping as `FrozenOrderedDict[K, V]`, both from `std.collections` (`IMM006`)
- accept the abstract type it reads through, such as `OrderedSequence`, `OrderedMapping`, or `OrderedSet` from `std.collections` (`accept-abstract`)
- write the declared attribute, `self.field = value`, and build a changed frozen record with `dataclasses.replace` (`attributes-are-declared`)
- give the field an enum or a union of records whose cases name its values (`bool-field`)
- name the test once in a predicate that leaves `bool` out, `def is_count(value: object) -> TypeIs[int]:`, and call it (`bool-numeric-triple-guard`)
- accept an enum or a union of records so callers can name their choice (`bool-parameter`)
- decode the nested payload into `@record`s where it enters, and read named fields: `config.section.name` (`chained-dict-get`)
- call the class by its name, `Held(...)`, and declare each class with a `class` statement (`classes-are-named`)
- spell the parameters, `Callable[[int], str]`, or carry them through a `ParamSpec`: `def decorate[**P, R](f: Callable[P, R]) -> Callable[P, R]` (`closed-callables`)
- pass `closed=True`, or `extra_items=` with the type the other keys hold (`closed-typeddict`)
- declare the fields on the class, and build a changed value with `dataclasses.replace` or a named constructor (`declared-class-hooks`)
- decode the nested data into `@record`s where it enters, and read named fields: `config.build.cache.path` (`deep-dict-access`)
- annotate each parameter with the type the function needs, and decode untyped input into it where it enters (`defensive-function-isinstance-heavy`)
- annotate the parameters without `None`, resolve missing values where the input enters, and pass the resolved values in (`defensive-function-nullable-heavy`)
- annotate the parameters with the types they need, and decode untyped input into them once, in the shell where it enters (`defensive-isinstance-raise-heavy`)
- annotate the parameter with the type it needs, `def f(x: int)`, and let the type checker hold callers to it (`defensive-isinstance-return`)
- take parameters that are never `None` and resolve missing values once in the caller, or chain the steps through a `Result` from `std.result` (`defensive-none-return-heavy`)
- annotate the parameters with the types the function reads, without `None`, and resolve them where the input enters (`defensive-validator-returnmix`)
- delete the property and read the attribute; name the field for what the property was called (`direct-attributes`)
- make it a union of one frozen record per kind, each with only its own fields, and `match` on the record, for example `match symbol: case Function(): ...` (`dispatch-on-a-kind-field`)
- annotate the parameters with the types the work needs, and decode the input into them once, where it enters (`function-with-many-type-guards`)
- name the element type, `dict[str, int]`, or spell the shape as a `@record` or a `Protocol` (`generic-with-any`)
- declare it with the type keyword: `type Name = ...` (`implicit-type-alias`)
- annotate the parameter with the type it needs, `def f(x: int)`, and decode untyped input into it in the shell where it enters (`isinstance-guard-raise`)
- return the value as it is when it already has the type, and call the constructor on the types it converts from: `if isinstance(x, str): return Path(x)` (`isinstance-return-constructor`)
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
- set the attribute in `__init__` and annotate it without `None`, so every method can read it as it is (`per-method-assert-not-none`)
- use a frozen collection of value types or a record. Keep live runtime objects in a regular class (`record-field-value-type`)
- make it a union of one frozen record per kind, each with only its own fields, and `match` on the record. A `kind`, `type` or `tag` field annotated with `str` needs two nullable fields beside it. An enum or a `Literal` of two or more values needs one. A `@closed_record` class keeps the layout its wire format fixes, so convert it to and from the per-kind records at one seam (`record-tagged-union-discriminator`)
- annotate the value without `None` and convert it as it is: `str(x)` (`redundant-coerce-to-str`)
- annotate the parameters with the types they need, and decode untyped input into them in the shell where it enters (`repeated-isinstance-validation`)
- return a `Result` from `std.result` whose `Err` names the condition that failed, or take inputs that already meet the conditions (`return-none-guard-ladder`)
- read `proc.returncode` as it is; it is an `int` already (`returncode-int-cast`)
- wrap the result in the domain type: `return Money(total * (1 - rate))` (`rewrap-the-domain-type`)
- drop the annotation and specialise the call: `nothing = Jump[range](found=(), resume=0)` (`specialise-the-call`)
- annotate it `Iterator[...]`, `AsyncIterator[...]`, `Generator[...]`, `AsyncGenerator[...]` or std's `Steps[...]`: one pass consumes a stream (`stream-is-an-iterator`)
- parse the text where it enters into a domain type such as `PurePosixPath`, `Glob`, `ModuleName` or a typed identifier (`stringly-typed-field`)
- hold the other object in a field and call it, or name the shared shape as a `Protocol` the class satisfies; to fill a framework's hooks, make the class `@final` and give it only `@override` methods, with no `__init__` and no state (`structural-inheritance`)
- dispatch with class patterns: `match x: case int(): ... case str(): ...` (`type-probe-ladder`)
- declare the union and dispatch on it with `match subject: case A(): ... case B(): ...` (`type-tests-are-variants`)
- annotate it `-> TypeIs[T]`, where `T` is the class it tests or the union of the classes (`typeis-predicate`)

## Errors

- validate the input once where it enters, by decoding it into a domain type, and pass that type into the helper (`defensive-fstring-raise-heavy`)
- annotate the parameter with the type it needs, and decode untyped input into that type once, in the shell where it enters (`defensive-validator-function`)
- test the value in one guard that joins the conditions, `if not isinstance(x, str) or not x: raise ...`, or decode it into a domain type (`double-guard-same-value`)
- declare the fields the error carries, `@final @error class ParseError(Exception): line: int`, or raise an existing error (`empty-exception-subclass`)
- return a `Result` from `std.result`: `Ok(value)` on success, `Err(...)` on failure (`go-style-err-tuple-return`)
- declare the vendor exceptions a shell function handles with std's `@catching(...)` decorator (`guarded-vendor-calls`)
- open the file in a function decorated with `@catching(OSError)` from `std.result`, so a missing file becomes an `Err`, or let it reach the caller (`lbyl-isfile-before-open`)
- decorate the function with `@catching(...)` from `std.result`, or from `std.effect` for an async step, naming the exceptions it turns into an `Err`; any other exception stays a defect (`no-try-except`)
- decode the input into a domain type where it enters, and take that type, so the function has nothing left to reject (`raise-guard-ladder`)
- check the conditions in one validator that returns a `Result` from `std.result`, and return its `Err` (`repeated-if-return-error`)
- return a `Result` from `std.result` and `match` it: `case Ok(value): ... case Err(error): ...` (`tuple-value-err-caller-unpack`)

## Imports

- import the name as it is; when it clashes with a builtin or another name in the module, import the module and write `module.name` (`imports-keep-their-names`)
- import unconditionally at the top of the module, and pass a dependency that varies in as a parameter (`static-imports`)
- import the module with an `import` statement (`static-modules`)

## Layers

- list in `[tool.standards] pure` only a module that a core module imports and no layer contract or built-in pure module covers (`PUR002`)

## Collections

- build a set as `FrozenOrderedSet` from `std.collections`, which keeps insertion order; a set literal stays fine as the right side of `in` (`IMM004`)
- reach a value through a named field, a mapping lookup, iteration or unpacking (`IMM007`)
- build the container in one expression: `found = [value for line in rows if (value := parse(line)) is not None]`, or hand back the generator (`comprehension-past-a-guard`)
- collect it once with `FrozenList($NAME)` where it is built, and traverse the collection (`consume-iterator-once`)
- read with `d.get(key)` and test for `None`, so an empty value stays apart from a missing key: `if (value := d.get(key)) is not None:` (`dict-get-empty-string-default`)
- name the fold: `sum`, `math.prod`, `min`, `max`, `any`, `all`, `str.join`, a union or unpacking, or `functools.reduce` over a generator (`fold-the-accumulator`)
- iterate the sequence, `for x in xs:`, or pair each item with its index: `for i, x in enumerate(xs):` (`for-range-len`)
- match on the lookup: `match d.get(key):` with `case None:` and `case found:` (`get-then-none-check`)
- test the container itself: `if not xs:` when empty, `if xs:` when not (`len-as-condition`)
- test the container itself: `if xs:` (`len-comparison`)
- build from the mapping itself, which iterates its keys: `FrozenList(d)` (`list-dict-keys`)
- write a generator in the constructor: `FrozenList(str(x) for x in xs)`, with `if` for a filter (`list-map-filter`)
- count in one expression: `FrozenOrderedDict.of(Counter(words))` (`manual-dict-counter-if-else`)
- take the first match with `next`: `next((item for item in items if item.ok), None)` (`manual-find-return-none`)
- sort a generator in the return: `return sorted(item.name for item in items)` (`materialize-then-sort-return`)
- iterate a source that holds no `None`, filtered where it is built, and annotate its element type without `None` (`none-continue-in-loop`)
- use a named field, mapping lookup, iteration, or unpacking (`operator-item-access`)
- name the idea: move the conditions into a predicate, `if is_selectable(cell, player=player)`, or a nested stream into a function of its own (`readability-budget`)
- look each item up in a constant mapping: `FrozenList(label for code in codes if (label := LABELS.get(code)) is not None)` (`repetitive-list-append-elif`)
- sort the mapping itself, which iterates its keys: `sorted(d)` (`sorted-dict-keys-wrap`)
- sort the items: `FrozenOrderedDict(sorted(d.items()))` (`sorted-key-indexed-dict-comprehension`)
- pass a generator expression: `sorted(f(x) for x in xs)` (`sorted-list-comprehension-wrap`)
- store the collected values, a `FrozenList` or a `frozenset`, and hand out a fresh iterator from a method (`stateless-fields`)
- map each character to its token in a constant `FrozenOrderedDict`, look the character up, and build the tokens in one expression (`tokenizer-char-append-branch`)
- give one default: `data.get("name", "anonymous")`, or `data.get("name") or "anonymous"` when an empty value counts as missing (`triple-attr-none-default-chain`)
- iterate the source directly: `for x in xs:` (`unnecessary-list-call`)
- read with `d.get("name")`, or `d.get("name", default)` (`verbose-dict-key-access`)
- select the missing items in one expression: `FrozenList(item for item in required if item not in present)`, with `present = FrozenOrderedSet(target)` (`verbose-missing-remove-loop`)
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
- walk with `Path(root).rglob("*")` and name each path with `path.relative_to(root).as_posix()` (`oswalk-relpath-sep-replace`)
- strip once and test the result: `if not (text := line.strip()): continue` (`redundant-blank-check`)
- remove the suffix in one call: `name.removesuffix(".py")` (`suffix-slice-removesuffix`)
- format the values in an f-string: `f"{x}{y}"` (`verbose-string-concat-str`)
- format the value into the literal with an f-string: `f"n={x}"` (`verbose-string-literal-plus-str`)
- convert once, to the type you need: `str(x)`, or parse to an `int` and keep the `int` (`verbose-type-conversion-chain`)

## Tests

- assert on the value the code under test returns, such as `assert parsed(raw) == expected` (`assert-meaningful`)
- pass the collaborator or the environment in as a parameter, and hand the test a fake runner or a temporary folder (`no-monkeypatch`)
- call the shared setup from the test as a helper function; build an expensive result that no test mutates once, in a helper cached with `functools.cache` (`setup-from-helpers`)
- call the rule's function, or run its case through the in-process case runner `standards_testkit.cases.ran`; only a test file declared in `[[e2e]]` in checks.toml starts the program, at most 8 times (`starts-own-program`)

## Modules

- import `main` from the shell in `__main__.py` and put only raise SystemExit(main()) under if **name** == "**main**"; point each project.scripts entry to its own <package>.**main**:main (`cli-main`)
- move the call into a function the entry point calls, or under `if __name__ == "__main__":` (`pure-import-time`)
- write the code in the source and import the module with an `import` statement (`static-builtins`)
- delete a function, class, variable or import that no code outside tests uses, together with the tests that only exercise it (`unused`)

## In core modules

These rules apply only to core modules. A core module imports only core modules, the pure standard library modules and what its part's `[tool.standards] pure` lists. The project's settings say which modules are core:

- In `.`, the layer contracts in `pyproject.toml` make `librarian.core` core, and `[tool.standards] pure` lists `google.protobuf.descriptor_pb2`, `google.protobuf.descriptor_pool`, `google.protobuf.message_factory`, `packaging.specifiers`, `packaging.version` and `std.codec`.

### Functions

- take plain values or synchronous streams of values in public core functions, and keep streams out of fields. Keep files, clients, ports and callbacks in the shell. Write a plain `def` that returns a `std.effect` description for the shell to run (`PUR003`)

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
- These APIs are banned: `threading`, `multiprocessing`, `datetime.datetime.now`, `datetime.datetime.utcnow`, `datetime.datetime.today`, `datetime.date.today`, `uuid.uuid1`, `uuid.uuid4`, `random.random`, `random.randint`, `random.randrange`, `random.uniform`, `random.choice`, `random.choices`, `random.sample`, `random.shuffle`, `random.getrandbits`, `random.seed`, `json.load`, `json.loads`, `json.JSONDecoder`, `tomllib.load`, `tomllib.loads`, `csv.reader`, `csv.DictReader`, `csv.writer`, `csv.DictWriter`, `msgpack.unpack`, `msgpack.unpackb`, `msgpack.Unpacker`, `cbor2.load`, `cbor2.loads`, `pickle`, `_pickle`, `cPickle`, `copy`, `copyreg`, `marshal`, `shelve`, `ast.literal_eval`, `orjson.loads`, `ujson.load`, `ujson.loads`, `simplejson.load`, `simplejson.loads`, `simplejson.JSONDecoder`, `tomli.load`, `tomli.loads`, `toml.load`, `toml.loads`, `yaml.load`, `yaml.load_all`, `yaml.safe_load`, `yaml.safe_load_all`, `yaml.full_load`, `yaml.full_load_all`, `yaml.unsafe_load`, `yaml.unsafe_load_all`, `pydantic_core.SchemaValidator`, `pydantic_core.from_json`, `typing.cast`, `typing.no_type_check`, `typing.no_type_check_decorator`, `typing.TYPE_CHECKING`, `typing.TypeVar`, `typing.ParamSpec`, `typing.TypeVarTuple`, `typing.Generic`, `typing.TypeAlias`, `typing_extensions.TypeVar`, `typing_extensions.ParamSpec`, `typing_extensions.TypeVarTuple`, `typing_extensions.Generic`, `typing_extensions.TypeAlias`.

## The basedpyright profile

- basedpyright checks in `all` mode.
