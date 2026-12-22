# Examples of the TypeScript standards

## `name-each-value`

Fails:

```typescript
const clean = (text: string): string => {
  let label = text.trim();
  label = label.toLowerCase();
  return label;
};
export { clean };
```

Passes:

```typescript
const clean = (text: string): string => {
  const trimmed = text.trim();
  return trimmed.toLowerCase();
};
export { clean };
```

## `module-binding`

Fails:

```typescript
let count = 0;
```

Passes:

```typescript
export const sum = (): number => count + total;
```

## `module-collection`

Fails:

```typescript
const cache = new Map<string, number>();
```

Passes:

```typescript
export const count = (limit: number): number => {
  const seen = new Set<number>();
  return seen.size + limit;
};
```

## `readonly-members`

Fails:

```typescript
export class Counter {
  count = 0;
}
```

Passes:

```typescript
export class Counter {
  readonly count = 0;
  static readonly start = 0;
  read(): number {
    return this.count;
  }
}
```

## `readonly-types`

Fails:

```typescript
export type Names = string[];
```

Passes:

```typescript
export type Names = readonly string[];
```

## `defensive-if-return-same`

Fails:

```typescript
export const label = (name: string) => {
  if (name) {
    return name;
  }
  return "anonymous";
};
```

Passes:

```typescript
export const label = (name: string) => name || "anonymous";
```

## `dispatch-by-string-equality`

Fails:

```typescript
export const run = (op: string) => {
  if (op === "add") {
    return 1;
  }
  if (op === "sub") {
    return 2;
  }
  return 0;
};
```

Passes:

```typescript
export const run = (op: Op) => {
  switch (op) {
    case "add":
      return 1;
    case "sub":
      return 2;
  }
};
```

## `duplicate-regex-return`

Fails:

```typescript
export const kind = (text: string) => {
  if (/^\d+$/u.test(text)) {
    return "number";
  }
  if (/^0x[\da-f]+$/u.test(text)) {
    return "number";
  }
  return "other";
};
```

Passes:

```typescript
export const kind = (text: string) => {
  if (/^\d+$/u.test(text)) {
    return "number";
  }
  if (/^\w+$/u.test(text)) {
    return "word";
  }
  return "other";
};
```

## `guard-return-none`

Fails:

```typescript
export const city = (user: User | undefined) => {
  if (user === undefined) {
    return undefined;
  }
  return user.address.city;
};
```

Passes:

```typescript
export const city = (user: User | undefined) => user?.address.city;
```

## `isinstance-return-ladder`

Fails:

```typescript
const kind = (value: unknown): string => {
  if (typeof value === "number") {
    return "number";
  }
  if (typeof value === "string") {
    return "text";
  }
  return "other";
};
```

Passes:

```typescript
const kind = (value: number | string): string => {
  if (typeof value === "number") {
    return "number";
  }
  return "text";
};
```

## `mutual-isinstance-or-and`

Fails:

```typescript
const same = (left: number | string, right: number | string): boolean => {
  if (typeof left === "number" || typeof right === "number") {
    return typeof left === "number" && typeof right === "number" && left === right;
  }
  return left === right;
};
```

Passes:

```typescript
const same = (left: number | string, right: number | string): boolean => {
  if (typeof left !== typeof right) {
    return false;
  }
  return left === right;
};
```

## `redundant-bool-in-condition`

Fails:

```typescript
if (Boolean(name) && ready) {
  start();
}
```

Passes:

```typescript
if (name !== undefined && ready) {
  start();
}
```

## `redundant-guard-same-return`

Fails:

```typescript
const pick = (ready: boolean, value: number): number => {
  if (ready) {
    return value;
  }
  return value;
};
```

Passes:

```typescript
const pick = (ready: boolean, value: number): number => {
  if (ready) {
    return value;
  }
  return 0;
};
```

## `repeated-function-or-chain`

Fails:

```typescript
export const any = (a: number, b: number, c: number, d: number): boolean =>
  isOdd(a) || isOdd(b) || isOdd(c) || isOdd(d);
```

Passes:

```typescript
export const any = (a: number, b: number, c: number, d: number): boolean =>
  [a, b, c, d].some(isOdd);
```

## `stdout-or-if-stdout`

Fails:

```typescript
export const text = (stdout: string | undefined): string => (stdout ? stdout || "" : "");
```

Passes:

```typescript
export const text = (stdout: string | undefined): string => stdout ?? "";
```

## `tail-predicate-chain`

Fails:

```typescript
export const same = (a: boolean, b: boolean): boolean => {
  if (!a) {
    return false;
  }
  if (!b) {
    return false;
  }
  return a === b;
};
```

Passes:

```typescript
export const same = (a: boolean, b: boolean): boolean => a && b && a === b;
```

## `triple-attr-none-default-chain`

Fails:

```typescript
export const name = (data: Data): string => (data.name ?? "") || "anonymous";
```

Passes:

```typescript
export const name = (data: Data): string => data.name ?? "anonymous";
```

## `type-probe-ladder`

Fails:

```typescript
export const run = (x: unknown): void => {
  if (typeof x === "number") {
    count(x);
  }
  if (typeof x === "string") {
    print(x);
  }
};
```

Passes:

```typescript
export const run = (x: unknown, y: unknown): void => {
  if (typeof x === "number") {
    count(x);
  }
  if (typeof y === "string") {
    print(y);
  }
};
```

## `verbose-and-return`

Fails:

```typescript
export const ready = (task: Task): boolean => {
  if (!task.ok) {
    return false;
  }
  return task.ready();
};
```

Passes:

```typescript
export const ready = (task: Task): boolean => task.ok && task.ready();
```

## `verbose-or-return`

Fails:

```typescript
export const ready = (task: Task): boolean => {
  if (task.ok) {
    return true;
  }
  return task.ready();
};
```

Passes:

```typescript
export const ready = (task: Task): boolean => task.ok || task.ready();
```

## `nested-effect-run`

Fails:

```typescript
import { Effect } from "effect";
const message = Effect.succeed("Ada");
export const greeting = Effect.gen(function* () {
  return Effect.runSync(message);
});
```

Passes:

```typescript
import { Effect } from "effect";
const message = Effect.succeed("Ada");
export const greeting = Effect.gen(function* () {
  return yield* message;
});
```

## `repeated-validation-calls`

Fails:

```typescript
const run = (input: Input): void => {
  validateName(input);
  validateSize(input);
};
```

Passes:

```typescript
const run = Effect.fn(function* (input: Input) {
  yield* validateName(input);
  yield* checkSize(input);
});
```

## `wrapper-isvalid-oneliner`

Fails:

```typescript
export const isValidName = (name: string): boolean => /^\w+$/u.test(name);
```

Passes:

```typescript
export const isValidName = (name: string): boolean => name.length > 0 && name.trim() === name;
```

## `bool-field`

Fails:

```typescript
interface Options {
  readonly enabled: boolean;
}
```

Passes:

```typescript
interface Options {
  readonly mode: ReadMode;
}
```

## `bool-parameter`

Fails:

```typescript
function load(strict: boolean): void {}
```

Passes:

```typescript
function isMarkdown(name: string): boolean {
  return name.endsWith(".md");
}
```

## `deep-dict-access`

Fails:

```typescript
export const leaf = (tree: Tree) => tree[0][1][2][3];
```

Passes:

```typescript
export const cell = (grid: Grid) => grid[0]?.[1]?.[2];
```

## `defensive-function-isinstance-heavy`

Fails:

```typescript
export const area = (width: unknown, height: unknown) => {
  if (typeof width !== "number") {
    return 0;
  }
  if (typeof height !== "number") {
    return 0;
  }
  return width * height;
};
```

Passes:

```typescript
export const size = (value: string | number) => {
  if (typeof value === "string") {
    return value.length;
  }
  return value;
};
```

## `defensive-function-nullable-heavy`

Fails:

```typescript
export const greet = (user: User | undefined, shop: Shop | null) => {
  if (user === undefined) {
    return "";
  }
  if (shop === null) return "";
  return `${user.name} at ${shop.name}`;
};
```

Passes:

```typescript
export const greet = (user: User) => `hello ${user.name}`;
```

## `defensive-isinstance-return`

Fails:

```typescript
export const size = (value: unknown) => {
  if (typeof value !== "string") {
    return 0;
  }
  return value.length;
};
```

Passes:

```typescript
export const size = (value: string) => value.length;
```

## `isinstance-guard-raise`

Fails:

```typescript
const size = (value: unknown) =>
  Effect.gen(function* () {
    if (typeof value !== "number") {
      return yield* Effect.fail(new NotNumber());
    }
    return value;
  });
```

Passes:

```typescript
const decode = Schema.decodeUnknownEffect(Schema.String);
```

## `json-parse`

Fails:

```typescript
export const parsed = (text: string): unknown => JSON.parse(text);
```

Passes:

```typescript
import { Schema } from "effect";
const Payload = Schema.fromJsonString(Schema.Struct({ name: Schema.String }));
export const decode = (text: string) => Schema.decodeUnknownSync(Payload)(text);
```

## `len-arity-raise`

Fails:

```typescript
const triple = (values: ReadonlyArray<string>) => {
  if (values.length < ARITY) {
    return Effect.fail(new WrongArity());
  }
  return Effect.succeed(values);
};
```

Passes:

```typescript
const pair = (values: readonly [string, string]) => Effect.succeed(values);
```

## `long-tuple-unpacking`

Fails:

```typescript
const [first, second, third, fourth, fifth] = row;
```

Passes:

```typescript
const [first, second, third, fourth] = row;
```

## `manual-bool-str-parse`

Fails:

```typescript
const flag = (text: string): Option.Option<boolean> => {
  if (text === "true") {
    return Option.some(true);
  } else if (text === "false") {
    return Option.some(false);
  }
  return Option.none();
};
```

Passes:

```typescript
const decodeFlag = Schema.decodeUnknownEffect(Schema.Literals(["true", "false"]));
```

## `manual-float-dot-check`

Fails:

```typescript
const size = (text: string): number => (text.includes(".") ? Number.parseFloat(text) : 0);
```

Passes:

```typescript
const decodeSize = Schema.decodeUnknownEffect(Schema.FiniteFromString);
```

## `multi-none-or-chain`

Fails:

```typescript
const sum = (left: number | undefined, right: number | undefined): number => {
  if (left === undefined || right === undefined) {
    return 0;
  }
  return left + right;
};
```

Passes:

```typescript
const sum = (left: Option.Option<number>, right: Option.Option<number>) =>
  Option.all([left, right]).pipe(Option.map(([first, second]) => first + second));
```

## `plain-class`

Fails:

```typescript
export class Counter {}
```

Passes:

```typescript
import { Context, Data, Schema } from "effect";
export class Person extends Schema.Class<Person>("Person")({ name: Schema.String }) {}
export class Circle extends Schema.TaggedClass<Circle>()("Circle", { radius: Schema.Number }) {}
export class Invalid extends Schema.TaggedError<Invalid>()("Invalid", { reason: Schema.String }) {}
export class Point extends Data.Class<{ readonly x: number }> {}
export class Square extends Data.TaggedClass("Square")<{ readonly side: number }> {}
export class Missing extends Data.TaggedError("Missing")<{ readonly path: string }> {}
export class Failed extends Data.Error<{ readonly reason: string }> {}
export class Clock extends Context.Service<Clock, { readonly now: number }>()("Clock") {}
```

## `raise-guard-ladder`

Fails:

```typescript
const check = (input: Input) =>
  Effect.gen(function* () {
    if (input.empty) {
      return yield* Effect.fail(new Empty());
    }
    if (input.size > limit) {
      return yield* Effect.fail(new TooLarge());
    }
    return input;
  });
```

Passes:

```typescript
const check = (input: Input) =>
  Effect.gen(function* () {
    if (input.empty) {
      return yield* Effect.fail(new Empty());
    }
    return input;
  });
```

## `redundant-coerce-to-str`

Fails:

```typescript
const label = (count: number | undefined): string => (count === undefined ? "" : String(count));
```

Passes:

```typescript
const label = (count: number): string => String(count);
```

## `response-json`

Fails:

```typescript
export const direct = (response: Response) => response.json();
```

Passes:

```typescript
import { Schema } from "effect";
const Payload = Schema.fromJsonString(Schema.Struct({ name: Schema.String }));
export const decode = async (response: Response) =>
  Schema.decodeUnknownSync(Payload)(await response.text());
```

## `return-none-guard-ladder`

Fails:

```typescript
export const pick = (a: boolean, b: boolean): number | undefined => {
  if (a) {
    return undefined;
  }
  if (b) {
    return undefined;
  }
  return 1;
};
```

Passes:

```typescript
export const pick = (a: boolean, b: boolean): number | undefined => {
  if (a) {
    return undefined;
  }
  if (b) {
    return 0;
  }
  return 1;
};
```

## `schema-any`

Fails:

```typescript
const Payload = Schema.Any;
```

Passes:

```typescript
const Name = Schema.String;
```

## `stringly-typed-field`

Fails:

```typescript
interface Job {
  readonly path: string;
}
```

Passes:

```typescript
interface Job {
  readonly path: RepoPath;
  readonly jobId: JobId;
}
```

## `untyped-parser`

Fails:

```typescript
import { load as decode } from "js-yaml";
export { decode };
```

Passes:

```typescript
import * as yaml from "yaml";
export const render = yaml.stringify;
export const parseDocument = yaml.parseDocument;
```

## `verbose-type-conversion-chain`

Fails:

```typescript
export const text = (x: string): string => String(Number(x));
```

Passes:

```typescript
export const text = (x: number): string => String(x);
```

## `except-return-static-sentinel`

Fails:

```typescript
export const read = load.pipe(Effect.catch(() => Effect.succeed(undefined)));
```

Passes:

```typescript
export const read = load.pipe(Effect.catchTag("Missing", () => Effect.succeed(undefined)));
```

## `go-style-err-tuple-return`

Fails:

```typescript
export const parse = (text: string) => {
  return [null, "empty input"];
};
```

Passes:

```typescript
export const pair = (key: string, value: number) => {
  return [key, value] as const;
};
```

## `lbyl-isfile-before-open`

Fails:

```typescript
const read = (path: string) =>
  Effect.gen(function* () {
    const fs = yield* FileSystem.FileSystem;
    if (yield* fs.exists(path)) {
      return yield* fs.readFileString(path);
    }
    return "";
  });
```

Passes:

```typescript
const read = (path: string) =>
  Effect.gen(function* () {
    const fs = yield* FileSystem.FileSystem;
    return yield* fs.readFileString(path);
  });
```

## `parse-and-fallback-exception`

Fails:

```typescript
const port = (text: string): number => Number.parseInt(text, 10) || 8080;
```

Passes:

```typescript
const port = (text: string) => Schema.decodeUnknownEffect(Schema.NumberFromString)(text);
```

## `repeated-if-return-error`

Fails:

```typescript
export const check = (a: boolean, b: boolean): string => {
  if (a) {
    return "error: a";
  }
  if (b) {
    return "error: b";
  }
  return "";
};
```

Passes:

```typescript
export const check = (a: boolean, b: boolean): string => {
  if (a) {
    return "error: a";
  }
  if (b) {
    return "ok";
  }
  return "";
};
```

## `throw`

Fails:

```typescript
export const fail = (): never => {
  throw new Error("no");
};
```

Passes:

```typescript
export const fail = (): Effect.Effect<never, Failed> => Effect.fail(new Failed());
```

## `try-catch`

Fails:

```typescript
export const guarded = (run: () => number): number => {
  try {
    return run();
  } catch {
    return 0;
  }
};
```

Passes:

```typescript
export const guarded = (run: Effect.Effect<number, Failed>) =>
  Effect.catchTag(run, "Failed", () => Effect.succeed(0));
```

## `tuple-value-err-caller-unpack`

Fails:

```typescript
export const total = (text: string): number | Error => {
  const [value, error] = parse(text);
  if (error) {
    return error;
  }
  return value;
};
```

Passes:

```typescript
export const total = (text: string): number => {
  const [value, rest] = split(text);
  return value + rest;
};
```

## `static-imports`

Fails:

```typescript
const module = await import("./parse.js");
```

Passes:

```typescript
import { parse } from "./parse.js";
```

## `react-effect-hook`

Fails:

```typescript
import React from "react";
React.useEffect(() => {});
```

Passes:

```typescript
import React from "react";
const useEffect = "useState";
React.useState;
React[useEffect];
React[0];
```

## `chained-dict-get`

Fails:

```typescript
export const price = (
  prices: ReadonlyMap<string, ReadonlyMap<string, number>>,
  shop: string,
  sku: string,
) => prices.get(shop)?.get(sku);
```

Passes:

```typescript
export const price = (prices: ReadonlyMap<string, number>, sku: string) => prices.get(sku);
```

## `comprehension-used-but-ignored-result`

Fails:

```typescript
xs.map((x) => log(x));
```

Passes:

```typescript
export const doubled = (xs: ReadonlyArray<number>) => xs.map((x) => x * 2);
```

## `dict-get-empty-string-default`

Fails:

```typescript
export const title = (titles: ReadonlyMap<string, string>, key: string) => {
  const found = titles.get(key) ?? "";
  if (found) {
    return found;
  }
  return "untitled";
};
```

Passes:

```typescript
export const title = (titles: ReadonlyMap<string, string>, key: string) => {
  const found = titles.get(key);
  if (found !== undefined) {
    return found;
  }
  return "untitled";
};
```

## `init-populate-iterate-dict`

Fails:

```typescript
const totals = new Map<string, number>();
for (const row of rows) {
  totals.set(row.key, row.value);
}
for (const [key, value] of totals) {
  use(key, value);
}
```

Passes:

```typescript
const totals = new Map(rows.map((row) => [row.key, row.value]));
for (const [key, value] of totals) {
  use(key, value);
}
```

## `manual-dict-counter-if-else`

Fails:

```typescript
for (const word of words) {
  counts.set(word, (counts.get(word) ?? 0) + 1);
}
```

Passes:

```typescript
const counts = (words: ReadonlyArray<string>) =>
  Record.map(
    Array.groupBy(words, (word) => word),
    (group) => group.length,
  );
```

## `manual-find-return-none`

Fails:

```typescript
const ready = (items: ReadonlyArray<Item>): Item | undefined => {
  for (const item of items) {
    if (item.ok) {
      return item;
    }
  }
  return undefined;
};
```

Passes:

```typescript
const ready = (items: ReadonlyArray<Item>): Option.Option<Item> =>
  Array.findFirst(items, (item) => item.ok);
```

## `manual-set-union-loop`

Fails:

```typescript
const tags = new Set<string>();
for (const row of rows) {
  for (const tag of row.tags) {
    tags.add(tag);
  }
}
```

Passes:

```typescript
const tags = new Set(rows.flatMap((row) => row.tags));
```

## `materialize-then-sort-return`

Fails:

```typescript
const names = (items: ReadonlyArray<Item>): ReadonlyArray<string> => {
  const names = items.map((item) => item.name);
  return names.toSorted(Order.String);
};
```

Passes:

```typescript
const names = (items: ReadonlyArray<Item>): ReadonlyArray<string> =>
  items.map((item) => item.name).toSorted(Order.String);
```

## `repeated-dict-key-assignment`

Fails:

```typescript
const update = (fields: Fields, a: string, b: string): void => {
  fields["a"] = parse(a);
  fields["b"] = parse(b);
};
```

Passes:

```typescript
export const build = (a: string, b: string): Fields => ({ a: parse(a), b: render(b) });
```

## `repetitive-list-append-elif`

Fails:

```typescript
const label = (codes: ReadonlyArray<number>): Array<string> => {
  const labels = [];
  for (const code of codes) {
    if (code === 1) {
      labels.push("one");
    } else if (code === 2) {
      labels.push("two");
    } else if (code === 3) {
      labels.push("three");
    }
  }
  return labels;
};
```

Passes:

```typescript
const labels: ReadonlyMap<number, string> = new Map([
  [1, "one"],
  [2, "two"],
  [3, "three"],
]);
export const label = (codes: ReadonlyArray<number>): ReadonlyArray<string> =>
  codes.flatMap((code) => labels.get(code) ?? []);
```

## `sorted-key-indexed-dict-comprehension`

Fails:

```typescript
export const sorted = (
  record: Readonly<Record<string, number>>,
): Readonly<Record<string, number>> =>
  Object.fromEntries(
    Object.keys(record)
      .toSorted()
      .map((key) => [key, record[key]]),
  );
```

Passes:

```typescript
export const sorted = (
  record: Readonly<Record<string, number>>,
): Readonly<Record<string, number>> =>
  Object.fromEntries(
    Object.entries(record).toSorted(([left], [right]) => left.localeCompare(right)),
  );
```

## `unnecessary-list-call`

Fails:

```typescript
for (const item of [...items]) {
  print(item);
}
```

Passes:

```typescript
for (const item of items) {
  print(item);
}
```

## `update-if-present-dict`

Fails:

```typescript
const copy = (updates: Updates, a: string | undefined, b: string | undefined): void => {
  if (a !== undefined) {
    updates["a"] = a;
  }
  if (b !== undefined) {
    updates["b"] = b;
  }
};
```

Passes:

```typescript
export const fields = (a: string | undefined, b: string | undefined): Fields => ({
  ...(a === undefined ? {} : { a }),
  ...(b === undefined ? {} : { b }),
});
```

## `verbose-dict-elif-updates`

Fails:

```typescript
const sign = (fields: Fields, x: number): void => {
  if (x > 0) {
    prepare();
    fields["sign"] = 1;
    finish();
  } else if (x < 0) {
    prepare();
    fields["sign"] = -1;
    finish();
  }
};
```

Passes:

```typescript
const sign = (fields: Fields, x: number): void => {
  prepare();
  fields["sign"] = x > 0 ? 1 : -1;
  finish();
};
```

## `verbose-dict-key-access`

Fails:

```typescript
export const name = (record: Readonly<Record<string, string>>): string | undefined => {
  let value;
  if ("name" in record) {
    value = record["name"];
  }
  return value;
};
```

Passes:

```typescript
export const name = (record: Readonly<Record<string, string>>): string | undefined =>
  record["name"];
```

## `verbose-dict-update`

Fails:

```typescript
const index = (rows: ReadonlyArray<Row>): Record<string, number> => {
  const out: Record<string, number> = {};
  for (const row of rows) {
    out[row.key] = row.value;
  }
  return out;
};
```

Passes:

```typescript
export const index = (rows: ReadonlyArray<Row>): Readonly<Record<string, number>> =>
  Object.fromEntries(rows.map((row) => [row.key, row.value]));
```

## `manual-line-continuation-join`

Fails:

```typescript
let line = "";
for (const part of parts) {
  line += " " + part;
}
```

Passes:

```typescript
const line = (parts: ReadonlyArray<string>): string => parts.join(" ");
```

## `manual-removeprefix-replace`

Fails:

```typescript
const bare = (text: string, prefix: string): string =>
  text.startsWith(prefix) ? text.replace(prefix, "") : text;
```

Passes:

```typescript
const bare = (text: string, prefix: string): string =>
  text.startsWith(prefix) ? text.slice(prefix.length) : text;
```

## `oswalk-relpath-sep-replace`

Fails:

```typescript
const relative = (root: string, file: string): string =>
  path.relative(root, file).replaceAll(path.sep, "/");
```

Passes:

```typescript
const relative = (root: string, file: string): string => path.relative(root, file);
```

## `tokenizer-char-append-branch`

Fails:

```typescript
const step = (lexer: Lexer, token: Token): void => {
  lexer.tokens.push(token);
  lexer.pos += 1;
};
```

Passes:

```typescript
const step = (lexer: Lexer, token: Token): void => {
  lexer.tokens.push(token);
};
```

## `verbose-string-concat-str`

Fails:

```typescript
export const join = (x: number, y: number): string => String(x) + String(y);
```

Passes:

```typescript
export const join = (x: number, y: number): string => `${x}${y}`;
```

## `no-monkeypatch`

Fails:

```typescript
vi.mock("./clock");
```

Passes:

```typescript
const greeting = greet(fakeClock);
```

## `setup-from-helpers`

Fails:

```typescript
beforeEach(() => {
  reset();
});
```

Passes:

```typescript
it("counts words", () => {
  expect(counts(sample())).toBe(1);
});
```

## `starts-own-program`

Fails:

```typescript
const child = child_process.spawn(process.execPath, ["./bin/cli.js", "run"]);
```

Passes:

```typescript
const done = await execa("git", ["status"]);
```
