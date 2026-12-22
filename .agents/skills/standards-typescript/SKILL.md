---
name: standards-typescript
description: The standards' rules for TypeScript code. Use whenever you write or edit TypeScript code.
---

# The TypeScript standards

`checks skills` writes this file from the rules the project enables; change a rule, then rerun it. Each rule's failing and passing example is in [examples.md](examples.md).

## Naming

- give each result a separate `const` binding or combine the steps in one expression (`name-each-value`)

## Immutability

- use `const`, or keep the binding inside a function (`module-binding`)
- add `as const` or a readonly type such as `ReadonlyMap`, or build it inside a function (`module-collection`)
- mark the property `readonly`, and return a new value instead of changing it (`readonly-members`)
- use `readonly T[]`, `ReadonlyArray`, `ReadonlyMap` or `ReadonlySet` (`readonly-types`)

## Control flow

- return one expression, such as `x || fallback` or `x ?? fallback` (`defensive-if-return-same`)
- type the value as a union of string literals and `switch` over it, which `switch-exhaustiveness-check` keeps complete, or use `Match.value` (`dispatch-by-string-equality`)
- join the patterns into one with `|`, or test a readonly array of patterns with `.some` (`duplicate-regex-return`)
- return `x?.field` or `x === undefined ? … : …` in one expression, or map an `Option` with `Option.map` (`guard-return-none`)
- match on the value with `Match.type` and `Match.when`, or on its tag with `Match.tagsExhaustive`, so the cases are checked for exhaustiveness (`isinstance-return-ladder`)
- leave early when the two values' types differ, `typeof left !== typeof right`, then compare them once (`mutual-isinstance-or-and`)
- compare the value explicitly, such as `value !== undefined`, and drop the `Boolean` call (`redundant-bool-in-condition`)
- drop the guard and keep the one `return` (`redundant-guard-same-return`)
- test the values in one call: `[a, b, c, d].some(f)` (`repeated-function-or-chain`)
- keep only the fallback: `x ?? fallback`, or `x || fallback` when an empty value also falls back (`stdout-or-if-stdout`)
- return the conjunction: `return a && b && …` (`tail-predicate-chain`)
- pick one default path, such as `data.name ?? "anonymous"` (`triple-attr-none-default-chain`)
- dispatch once with effect's `Match`, or model the value as a tagged union and `switch` on `_tag` (`type-probe-ladder`)
- fold the check into the final return: `return x && …` (`verbose-and-return`)
- fold the check into the final return: `return x || …` (`verbose-or-return`)

## Functions

- compose work with `yield* work` in a generator or return it from `Effect.flatMap`. Start the runtime at the program entry point (`nested-effect-run`)
- run them as one, such as `Effect.forEach([validateName, validateSize], (validate) => validate(input))`, or fold them into one Schema (`repeated-validation-calls`)
- call `pattern.test(value)` where it is needed, or decode with a Schema whose pattern filter names the format (`wrapper-isvalid-oneliner`)

## Types

- give the field an enum or a union of records whose cases name its values (`bool-field`)
- accept an enum or a union of records so callers can name their choice (`bool-parameter`)
- decode the data into a Schema struct and read its named fields (`deep-dict-access`)
- decode unknown input with Schema at the boundary and pass the decoded type on; narrow a union with `Match` or its `_tag` (`defensive-function-isinstance-heavy`)
- settle absence once at the boundary: a required field in the Schema, a default, or one `Option` the function maps over (`defensive-function-nullable-heavy`)
- decode unknown input with Schema at the boundary and pass the decoded type on; narrow a union with `Match` or its `_tag` (`defensive-isinstance-return`)
- decode `unknown` input with a Schema at the boundary, then trust the declared type (`isinstance-guard-raise`)
- decode JSON text with `Schema.fromJsonString` and a declared payload schema (`json-parse`)
- type the values as a tuple, or decode them with `Schema.Tuple`, so the arity is in the type (`len-arity-raise`)
- give the values names: return a struct, such as a `Schema.Struct`, and destructure it by field (`long-tuple-unpacking`)
- decode the text at the boundary with `Schema.Literals(["true", "false"])` and derive the boolean from the decoded value (`manual-bool-str-parse`)
- decode the text with `Schema.NumberFromString` or `Schema.FiniteFromString`, which fails on what isn't a number (`manual-float-dot-check`)
- make the values required at the boundary, or combine them with `Option.all` and handle absence once (`multi-none-or-chain`)
- extend `Schema.Class`, `Schema.TaggedClass`, `Schema.TaggedError`, a `Data` class or a `Context.Service` from effect, or use a plain value (`plain-class`)
- decode the input at the boundary with a Schema whose checks carry each failure, then trust the decoded type (`raise-guard-ladder`)
- make the value required in its type, or render its absence on purpose with `Option.match` (`redundant-coerce-to-str`)
- read the body with `.text()` and decode it with `Schema.fromJsonString` and a declared payload schema (`response-json`)
- decode optional input once at the boundary into a type without `undefined`, or return an `Option` (`return-none-guard-ladder`)
- decode the value with a schema of its shape, such as `Schema.Struct` (`schema-any`)
- give the field a domain type and decode the string at the boundary (`stringly-typed-field`)
- decode the parser's output with a declared schema at the boundary, such as `Schema.decodeUnknown` (`untyped-parser`)
- decode the text once with a Schema, such as `Schema.NumberFromString`, and keep the decoded value (`verbose-type-conversion-chain`)

## Errors

- catch the failures you expect by tag with `Effect.catchTag` and let the rest stay in the error channel (`except-return-static-sentinel`)
- fail the Effect with a `Data.TaggedError`, so the failure is in its type (`go-style-err-tuple-return`)
- read the file directly and recover from the read's not-found failure in the error channel (`lbyl-isfile-before-open`)
- decode with a Schema and let its failure reach the caller in the error channel, or return an `Option` the caller handles (`parse-and-fallback-exception`)
- decode the input once with a Schema whose filters name each failure, or collect the checks into one validator (`repeated-if-return-error`)
- fail with a `Data.TaggedError` through `Effect.fail`, so the error is in the Effect's type (`throw`)
- handle typed errors with `Effect.catchTag`, `Effect.ensuring` or `Effect.acquireRelease`, and wrap code that throws in `Effect.try` (`try-catch`)
- return an `Effect` that fails with a tagged error, and let the caller `yield*` it (`tuple-value-err-caller-unpack`)

## Imports

- import Node's built-in modules only in the shell, and pass what they give into core and UI code as values (`lint/import/no-nodejs-modules`)
- import the module with an `import` statement at the top of the file (`static-imports`)

## Layers

- reach `window`, `document` and `localStorage` from a component through an atom over `@effect/platform-browser` (`lint/eslint/no-restricted-globals`)
- let the shell and the UI meet only through contracts in core, collect into a `ReadonlyMap` or `ReadonlySet` in place of Effect's hash-ordered collections, and run a component's effects in an atom of `effect/reactivity` (`lint/eslint/no-restricted-imports`)
- return an effect from core and UI code and run it in the shell, and reach browser APIs from a component through an atom over `@effect/platform-browser` (`lint/eslint/no-restricted-properties`)
- run the effect in an atom of `effect/reactivity` (`react-effect-hook`)

## Collections

- key one `ReadonlyMap` by the pair of keys, or decode the data into a Schema struct and read its fields (`chained-dict-get`)
- use the array it returns, or run the effects with `for...of` or `Effect.forEach` (`comprehension-used-but-ignored-result`)
- test the lookup itself with `!== undefined`, or carry it as an `Option` with `Option.fromNullable` (`dict-get-empty-string-default`)
- build it in one expression, such as `new Map(rows.map((row) => [row.key, row.value]))` or `Record.fromEntries`; when each entry needs an effect, collect the pairs with `Effect.forEach` first (`init-populate-iterate-dict`)
- count in one expression: group with `Array.groupBy` and map each group to its length with `Record.map` (`manual-dict-counter-if-else`)
- use `items.find(predicate)`, or effect's `Array.findFirst`, which returns an `Option` (`manual-find-return-none`)
- build the set in one expression, such as `new Set(rows.flatMap((row) => row.tags))` (`manual-set-union-loop`)
- chain the sort onto the expression and return it, such as `return items.map(name).toSorted(order)` (`materialize-then-sort-return`)
- build it in one expression, such as `Object.fromEntries(keys.map((key) => [key, f(key)]))` or an object literal (`repeated-dict-key-assignment`)
- look each item up in a `ReadonlyMap` and keep the hits, such as `codes.flatMap((code) => labels.get(code) ?? [])` (`repetitive-list-append-elif`)
- sort its entries: `Object.fromEntries(Object.entries(record).toSorted(([left], [right]) => left.localeCompare(right)))` (`sorted-key-indexed-dict-comprehension`)
- iterate the collection itself: `for (const item of items)` (`unnecessary-list-call`)
- build the object in one literal with conditional spreads, `{ ...(a === undefined ? {} : { a }) }`, or pass the optional fields through (`update-if-present-dict`)
- compute the value in one expression, such as a ternary or a `ReadonlyMap` lookup, and set it once (`verbose-dict-elif-updates`)
- read it once: `record[key]` and `map.get(key)` are `undefined` when the key is absent; add `?? fallback` for a default (`verbose-dict-key-access`)
- build it in one expression: `Object.fromEntries(rows.map((row) => [row.key, row.value]))` or `new Map(rows.map(…))` (`verbose-dict-update`)

## Text

- map the parts to strings and join them in one expression, such as `parts.join(" ")` (`manual-line-continuation-join`)
- cut the prefix by its length, `text.slice(prefix.length)` (`manual-removeprefix-replace`)
- drop the rewrite and use the path as `path.relative` or the effect `Path` service returns it (`oswalk-relpath-sep-replace`)
- map each character to its token through a `ReadonlyMap` and build the tokens in one pass, such as `Array.from(text, (char) => tokens.get(char))` (`tokenizer-char-append-branch`)
- use a template literal: `` `${x}${y}` `` (`verbose-string-concat-str`)

## Tests

- pass fixed IDs and controlled clocks to tests and draw varying inputs through property strategies (`lint/standards-test/nondeterministic-input`)
- install `fast-check@4.11.0` as a dev dependency in the participating project or workspace, use the shared seed and run count, and commit regression cases with `examples`. Give core types their own arbitrary and test the shell with examples at its seam. (`lint/standards-test/property-profile`)
- pass the collaborator or the environment in as a parameter, and hand the test a fake of it (`no-monkeypatch`)
- call the shared setup from the test as a helper function; build an expensive result that no test mutates once, in a module-level constant or a cached helper (`setup-from-helpers`)
- call the function under test, or run its case in process; only a test file declared in `[[e2e]]` in checks.toml starts the program, at most 8 times (`starts-own-program`)

## Modules

- delete an export, file or dependency that no code outside tests uses, together with the tests that only exercise it (`unused`)

## In core modules

These rules apply only to core modules.

### Imports

- import in the core only core packages, Effect's modules that hold data or describe effects, and HTTP API and RPC definitions; import the rest in the shell and pass its values into the core (`purity`)
