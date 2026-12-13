# Examples of the Python standards

## `name-each-value`

Fails:

```python
def cleaned(raw):
    text = raw.strip()
    text = text.lower()
    return text
```

Passes:

```python
def cleaned(raw):
    text = raw.strip()
    return text
```

## `names-stay-bound`

Fails:

```python
def counted(rows):
    total = len(rows)
    del total
    return len(rows)
```

Passes:

```python
def counted(rows):
    total = len(rows)
    return total
```

## `strenum-auto`

Fails:

```python
from enum import StrEnum


class ShipmentStatus(StrEnum):
    PENDING = "pending"
    IN_TRANSIT = "in_transit"
```

Passes:

```python
from enum import StrEnum, auto


class ShipmentStatus(StrEnum):
    PENDING = auto()
    IN_TRANSIT = auto()
```

## `conditional-same-target-subscript-assign`

Fails:

```python
def f(d, key, flag):
    if flag:
        d[key] = 1
    else:
        d[key] = 2
```

Passes:

```python
def f(key, flag):
    return FrozenOrderedDict({key: 1 if flag else 2})
```

## `declarations-are-final`

Fails:

```python
LIMIT = 3
```

Passes:

```python
from typing import Final

LIMIT: Final = 3
```

## `immutable-annotations`

Fails:

```python
from collections.abc import Mapping


def counted(rows: Mapping[str, list[int]]) -> int:
    return len(rows)
```

Passes:

```python
from collections.abc import Mapping, Sequence


def counted(rows: Mapping[str, Sequence[int]]) -> int:
    seen: FrozenOrderedSet[str] = FrozenOrderedSet(())
    return len(seen) + len(rows)
```

## `immutable-constructors`

Fails:

```python
TABLE = dict()
```

Passes:

```python
def counted(rows: Sequence[int]) -> None:
    listed = FrozenList(rows)
    index = FrozenOrderedDict(())
    print(listed, index)
```

## `immutable-literals`

Fails:

```python
import pygit2

parents = [parent.id]
```

Passes:

```python
def counted(rows: Sequence[int]) -> None:
    listed = (1, 2)
    mapped = FrozenOrderedDict({"one": 1})
    setted = FrozenOrderedSet((1, 2))
    doubled = FrozenList(row * 2 for row in rows)
    keyed = FrozenOrderedDict({row: row for row in rows})
    unique = FrozenOrderedSet(row for row in rows)
    print(listed, mapped, setted, doubled, keyed, unique)
```

## `init-populate-iterate-dict`

Fails:

```python
def f(rows):
    totals = {}
    for row in rows:
        totals[row.key] = row.value
    for key, value in totals.items():
        g(key, value)
```

Passes:

```python
def f(rows):
    totals = FrozenOrderedDict((row.key, row.value) for row in rows)
    for key, value in totals.items():
        g(key, value)
```

## `manual-set-union-loop`

Fails:

```python
def f(rows):
    tags = set()
    for row in rows:
        tags.update(row.tags())
    return tags
```

Passes:

```python
def f(rows):
    return FrozenOrderedSet(tag for row in rows for tag in row.tags())
```

## `mapping-merge`

Fails:

```python
def merged(patches):
    acc = {}
    for patch in patches:
        acc.update(patch)
    return acc
```

Passes:

```python
def merged(patches):
    acc = {}
    for patch in patches:
        acc.update(normalize(patch))
    return acc
```

## `no-fromkeys`

Fails:

```python
keys = dict.fromkeys(rows)
```

Passes:

```python
def unique(rows: Sequence[str]) -> FrozenOrderedSet[str]:
    return FrozenOrderedSet(rows)
```

## `parameters-are-not-mutated`

Fails:

```python
def with_tag(tags: list[str]) -> list[str]:
    tags.append("reviewed")
    return tags
```

Passes:

```python
def total(prices: Sequence[int]) -> int:
    return sum(prices)
```

## `repeated-dict-key-assignment`

Fails:

```python
def f(d, a, b):
    d["a"] = g(a)
    d["b"] = g(b)
```

Passes:

```python
def f(d, a, b):
    d["a"] = g(a)
    d["b"] = h(b)
```

## `replace-the-record`

Fails:

```python
from std.record import record


@record
class Order:
    total: int


def applied(order: Order, rate: int) -> None:
    order.total = order.total * rate
```

Passes:

```python
from dataclasses import replace

from std.record import record


@record
class Order:
    total: int


def applied(order: Order, rate: int) -> Order:
    return replace(order, total=order.total * rate)
```

## `return-concrete`

Fails:

```python
from collections.abc import Iterable

Row = tuple


def ranked(rows: Iterable[Row]) -> list[Row]:
    return sorted(rows)
```

Passes:

```python
from collections.abc import Iterable

Row = tuple


def ranked(rows: Iterable[Row]) -> tuple[Row, ...]:
    return tuple(sorted(rows))
```

## `slice-assign-listcomp-self`

Fails:

```python
def f(xs):
    xs[:] = [x + 1 for x in xs]
```

Passes:

```python
def f(xs):
    return [x + 1 for x in xs]
```

## `variadic-tuple`

Fails:

```python
rows = tuple(found)
```

Passes:

```python
rows = FrozenList(found)
```

## `verbose-dict-update`

Fails:

```python
def f(rows):
    out = {}
    for row in rows:
        out[row.key] = row.value
    return out
```

Passes:

```python
def f(rows):
    return {row.key: row.value for row in rows}
```

## `bind-in-the-test`

Fails:

```python
def written(rows):
    found = parse(rows)
    if found:
        print(found)
```

Passes:

```python
def written(rows):
    if found := parse(rows):
        print(found)
```

## `bind-the-match-subject`

Fails:

```python
def named(raw):
    parsed = parse(raw)
    match parsed:
        case _:
            return parsed
```

Passes:

```python
def named(raw):
    match parse(raw):
        case _:
            return None
```

## `bounded-iteration`

Fails:

```python
def values():
    for value in count():
        yield value
```

Passes:

```python
def values():
    for value in repeat(1, 3):
        yield value
```

## `comprehension-used-but-ignored-result`

Fails:

```python
[print(x) for x in xs]
```

Passes:

```python
names = [str(x) for x in xs]
```

## `consecutive-if-same-variable`

Fails:

```python
def f(x):
    if x == 1:
        return "one"
    if x == 2:
        return "two"
    return "many"
```

Passes:

```python
def f(x, y):
    if x == 1:
        return "one"
    if y == 2:
        return "two"
    return "many"
```

## `defensive-if-return-same`

Fails:

```python
def f(x):
    if x:
        return x
    return None
```

Passes:

```python
def f(x):
    if x:
        return x + 1
    return None
```

## `dispatch-by-string-equality`

Fails:

```python
def f(op):
    if op == "ADD":
        return 1
    if op == "SUB":
        return 2
    return 0
```

Passes:

```python
def f(op):
    if op == "add":
        return 1
    if op == "sub":
        return 2
    return 0
```

## `duplicated-if-condition`

Fails:

```python
if a:
    f()
elif a:
    g()
```

Passes:

```python
if a:
    f()
elif b:
    g()
```

## `else-is-a-guard`

Fails:

```python
def written(rows, path):
    if rows:
        first = len(rows)
        second = len(path)
    else:
        raise ValueError
    return first + second
```

Passes:

```python
def written(rows, path):
    if rows:
        print(path)
        return len(rows)
    else:
        return None
```

## `explicit-lifetime`

Fails:

```python
class Value:
    def __del__(self):
        pass
```

Passes:

```python
class Value:
    def __init__(self):
        pass
```

## `fixed-chunk-file-hash`

Fails:

```python
while True:
    chunk = f.read(4096)
    if not chunk:
        break
    h.update(chunk)
```

Passes:

```python
digest = hashlib.file_digest(f, "sha256")
```

## `guard-return-none`

Fails:

```python
def f(x):
    if x is None:
        return None
    return x.y
```

Passes:

```python
def f(x):
    if x is None:
        return 0
    return x.y
```

## `happy-path-is-flat`

Fails:

```python
def written(rows, path):
    found = len(rows)
    if found:
        print(path)
        print(found)
```

Passes:

```python
def written(rows, path):
    if not rows:
        return None
    print(path)
    return len(rows)
```

## `if-pass-else-action`

Fails:

```python
def f(x):
    if x:
        pass
    else:
        g()
```

Passes:

```python
def f(x):
    if not x:
        g()
```

## `match-ends-in-a-catchall`

Fails:

```python
def named(found):
    match found:
        case Rejected():
            return "no"
        case Approved():
            return "yes"
```

Passes:

```python
def named(found):
    match found:
        case Rejected():
            return "no"
        case _:
            assert_never(found)
```

## `pointless-bool-cast`

Fails:

```python
if bool(x):
    f()
```

Passes:

```python
if x:
    f()
```

## `redundant-bool-in-condition`

Fails:

```python
if bool(a) and b:
    f()
```

Passes:

```python
if a and b:
    f()
```

## `redundant-continue`

Fails:

```python
for x in xs:
    f(x)
    continue
```

Passes:

```python
for x in xs:
    if x:
        continue
    f(x)
```

## `redundant-guard-same-return`

Fails:

```python
def f(c, r):
    if c:
        return r
    return r
```

Passes:

```python
def f(c, r):
    if c:
        return r
    return 0
```

## `redundant-none-empty-check`

Fails:

```python
def f(x):
    return x is not None and len(x) > 0
```

Passes:

```python
def f(x):
    return bool(x)
```

## `repeated-function-or-chain`

Fails:

```python
def f(a, b, c, d):
    return g(a) or g(b) or g(c) or g(d)
```

Passes:

```python
def f(a, b, c, d):
    return any(g(x) for x in (a, b, c, d))
```

## `repeated-if-continue`

Fails:

```python
def f(items):
    for item in items:
        if item.a:
            continue
        if item.b:
            continue
        g(item)
```

Passes:

```python
def f(items):
    for item in items:
        if item.a or item.b:
            continue
        g(item)
```

## `shift-under-and-is-bracketed`

Fails:

```python
paired = fetch_user & fetch_orders >> summarise
```

Passes:

```python
paired = (fetch_user & fetch_orders) >> summarise
```

## `stdout-or-if-stdout`

Fails:

```python
out = (stdout or "") if stdout else ""
```

Passes:

```python
out = stdout or ""
```

## `structured-tasks`

Fails:

```python
async def launch(job):
    return create_task(job)
```

Passes:

```python
async def fan_out(sources: Sequence[str]) -> None:
    async with asyncio.TaskGroup() as group:
        for source in sources:
            _ = group.create_task(fetch_report(Path(source)))
```

## `tail-predicate-chain`

Fails:

```python
def f(a, b):
    if not a:
        return False
    if not b:
        return False
    return a == b
```

Passes:

```python
def f(a, b):
    if not a:
        return False
    return a == b
```

## `ternary-none-comparison`

Fails:

```python
def f(x, y):
    return y if x is None else x
```

Passes:

```python
def f(x, y):
    return x if x is not None else y
```

## `verbose-and-return`

Fails:

```python
def f(a):
    if not a.ok:
        return False
    return a.ready()
```

Passes:

```python
def f(a):
    return a.ok and a.ready()
```

## `verbose-dict-elif-updates`

Fails:

```python
def f(d, x):
    if x > 0:
        a()
        d["sign"] = 1
        b()
    elif x < 0:
        a()
        d["sign"] = -1
        b()
```

Passes:

```python
def f(d, x):
    a()
    d["sign"] = 1 if x > 0 else -1
    b()
```

## `verbose-or-return`

Fails:

```python
def f(a):
    if a.ok:
        return True
    return a.ready()
```

Passes:

```python
def f(a):
    return a.ok or a.ready()
```

## `closures-return-values`

Fails:

```python
def counted(items):
    total = 0

    def step(item):
        nonlocal total
        total += item

    for item in items:
        step(item)
    return total
```

Passes:

```python
def counted(items):
    def step(carried, item):
        return carried + item

    return reduce(step, items, 0)
```

## `empty-init`

Fails:

```python
class Box:
    def __init__(self):
        pass
```

Passes:

```python
class Box:
    def __init__(self):
        self.size = 1
```

## `fetchone-none-check`

Fails:

```python
def f(cursor):
    row = cursor.fetchone()
    if row is None:
        return 0
    return row[0]
```

Passes:

```python
def f(cursor):
    row = cursor.fetchall()
    if row is None:
        return 0
    return row[0]
```

## `keyword-only-tail`

Fails:

```python
Document = str


def render(doc: Document, minify: bool, inline_css: bool) -> str:
    return doc
```

Passes:

```python
Document = str


def render(
    doc: Document, *, minify: bool = False, inline_css: bool = False
) -> str:
    return doc
```

## `keywords-are-declared`

Fails:

```python
from domain import Unpack


def configured(**options: Unpack[str]) -> None: ...
```

Passes:

```python
from typing import NotRequired, TypedDict, Unpack


class Options(TypedDict):
    width: int
    label: NotRequired[str]


def configured(**options: Unpack[Options]) -> int:
    return options["width"]
```

## `lambda-generator-throw`

Fails:

```python
fail = lambda: (_ for _ in ()).throw(ValueError())
```

Passes:

```python
def fail():
    raise ValueError
```

## `len-arity-raise`

Fails:

```python
def f(args):
    if len(args) != ARITY:
        raise ValueError
    return args
```

Passes:

```python
def f(args):
    if not args:
        raise ValueError
    return args
```

## `optional-param-self-getter-fallback`

Fails:

```python
class A:
    def f(self, x=None):
        x = x if x is not None else self.default()
        return x
```

Passes:

```python
class A:
    def f(self):
        return self.default()
```

## `repeated-validation-calls`

Fails:

```python
def f(x):
    validate_name(x)
    validate_size(x)
```

Passes:

```python
def f(x):
    validate_name(x)
    check_size(x)
```

## `too-few-public-methods`

Fails:

```python
class Exporter:
    def __init__(self, root: str) -> None:
        self._root = root

    def render(self) -> bytes:
        return self._root.encode()
```

Passes:

```python
def render(root: str, rows: Sequence[str]) -> bytes:
    return "\n".join(rows).encode()
```

## `update-if-present-dict`

Fails:

```python
def f(updates, a, b):
    if a is not None:
        updates["a"] = a
    if b is not None:
        updates["b"] = b
```

Passes:

```python
def f(updates, a):
    if a is not None:
        updates["a"] = a
```

## `verbose-none-default`

Fails:

```python
def f(x=None):
    if x is None:
        x = 1
    return x
```

Passes:

```python
def f(x=1):
    return x
```

## `wrapper-isvalid-oneliner`

Fails:

```python
import re


def is_valid_name(name: str) -> bool:
    return bool(re.fullmatch(r"\w+", name))
```

Passes:

```python
def is_valid_name(name: str) -> bool:
    return name.isidentifier()
```

## `yield-the-stream`

Fails:

```python
def events(payloads):
    found: list[object] = []
    for payload in payloads:
        try:
            found.append(parse_event(payload))
        except UnknownEventError:
            continue
    return tuple(found)
```

Passes:

```python
def rendered(self, headers):
    parts: list[bytes] = []
    for name, value in headers:
        key, self.last = name.encode(), value.encode()
        parts.append(key)
    return b"".join(parts)
```

## `accept-abstract`

Fails:

```python
def total(prices: list[int]) -> int:
    return sum(prices)
```

Passes:

```python
from collections.abc import Sequence


def with_tag(tags: Sequence[str] = ()) -> tuple[str, ...]:
    return (*tags, "reviewed")
```

## `attributes-are-declared`

Fails:

```python
class Marked:
    def applied(self, field, value):
        setattr(self, field, value)
```

Passes:

```python
def applied(registry, field, value):
    registry.set_attr(field, value)
```

## `bool-numeric-triple-guard`

Fails:

```python
def f(x):
    return not isinstance(x, bool) and isinstance(x, int)
```

Passes:

```python
def f(x):
    return isinstance(x, int) and x > 0
```

## `chained-dict-get`

Fails:

```python
def f(config):
    return config.get("a").get("b")
```

Passes:

```python
def f(config):
    return config["a"]["b"]
```

## `classes-are-named`

Fails:

```python
class Held:
    def doubled(self):
        return type(self)(self.total * 2)
```

Passes:

```python
def named(node):
    return CONTAINERS[type(node)]
```

## `closed-callables`

Fails:

```python
from collections.abc import Callable


def read(callback: Callable) -> None:
    pass
```

Passes:

```python
from collections.abc import Callable


def read(callback: Callable[[int], str]) -> None:
    pass
```

## `closed-typeddict`

Fails:

```python
from typing import TypedDict


class RowPayload(TypedDict):
    amount: int
```

Passes:

```python
from typing import TypedDict


class RowPayload(TypedDict, closed=True):
    amount: int
```

## `declared-class-hooks`

Fails:

```python
class Value:
    def __init_subclass__(cls):
        pass
```

Passes:

```python
class Value:
    def __init__(self):
        pass
```

## `deep-dict-access`

Fails:

```python
def f(d):
    return d["a"]["b"]["c"]["d"]
```

Passes:

```python
def f(d):
    return d["a"]["b"]
```

## `defensive-function-isinstance-heavy`

Fails:

```python
def f(a, b):
    if not isinstance(a, int):
        return 0
    if isinstance(b, str):
        return 1
    return 2
```

Passes:

```python
def f(a):
    if not isinstance(a, int):
        return 0
    return 1
```

## `defensive-function-nullable-heavy`

Fails:

```python
def f(a, b):
    if a is None:
        return 0
    if b is None:
        return 0
    return a + b
```

Passes:

```python
def f(a, b):
    if a is None:
        return 0
    return a + b
```

## `defensive-isinstance-raise-heavy`

Fails:

```python
def f(a, b, c):
    if not isinstance(a, int):
        raise TypeError
    if not isinstance(b, int):
        raise TypeError
    if not isinstance(c, int):
        raise TypeError
```

Passes:

```python
def f(a, b):
    if not isinstance(a, int):
        raise TypeError
    if not isinstance(b, int):
        raise TypeError
```

## `defensive-isinstance-return`

Fails:

```python
def f(x):
    if not isinstance(x, int):
        return "error"
    return x
```

Passes:

```python
def f(x):
    if isinstance(x, int):
        return x
    return "error"
```

## `defensive-none-return-heavy`

Fails:

```python
def f(a, b, c):
    if a is None:
        return None
    if b is None:
        return None
    if c is None:
        return None
    return a + b + c
```

Passes:

```python
def f(a, b):
    if a is None:
        return None
    if b is None:
        return None
    return a + b
```

## `defensive-validator-returnmix`

Fails:

```python
def f(x, y):
    if not isinstance(x, int):
        return 0
    if y is None:
        return 1
    return x
```

Passes:

```python
def f(x, y):
    if y is None:
        return 1
    return x
```

## `direct-attributes`

Fails:

```python
from std.record import record


@record
class Basket:
    _owner: str

    @property
    def owner(self) -> str:
        return self._owner
```

Passes:

```python
class Journal:
    def __init__(self) -> None:
        self._entries: tuple[str, ...] = ()

    def append(self, entry: str) -> None:
        self._entries += (entry,)

    @property
    def entries(self) -> tuple[str, ...]:
        return self._entries
```

## `dispatch-on-a-kind-field`

Fails:

```python
def members(symbol: Symbol) -> bool:
    return symbol.kind is SymbolKind.CLASS
```

Passes:

```python
def render(aspect: Aspect) -> str:
    match aspect:
        case Aspect.BODY:
            return "body"
        case _:
            return "head"
```

## `function-with-many-type-guards`

Fails:

```python
def f(a, b):
    if not isinstance(a, int):
        raise TypeError
    if not isinstance(b, int):
        raise TypeError
    return a + b
```

Passes:

```python
def f(a, b):
    if not isinstance(a, int):
        return 0
    return a + b
```

## `generic-with-any`

Fails:

```python
from typing import Any


def f(x: dict[str, Any]) -> int:
    return len(x)
```

Passes:

```python
def f(x: dict[str, int]) -> int:
    return len(x)
```

## `implicit-type-alias`

Fails:

```python
Items = list[int]
```

Passes:

```python
type Items = list[int]
```

## `isinstance-guard-raise`

Fails:

```python
def f(x):
    if not isinstance(x, int):
        raise TypeError
    return x
```

Passes:

```python
def f(x):
    return x
```

## `isinstance-return-constructor`

Fails:

```python
def f(x):
    if isinstance(x, Path):
        return Path(x)
    return None
```

Passes:

```python
def f(x):
    if isinstance(x, str):
        return Path(x)
    return None
```

## `isinstance-return-ladder`

Fails:

```python
def f(x):
    if isinstance(x, int):
        return "int"
    if isinstance(x, str):
        return "str"
    return "other"
```

Passes:

```python
def f(x):
    if isinstance(x, int):
        return "int"
    return "other"
```

## `isinstance-then-bound-check`

Fails:

```python
def f(x):
    if not isinstance(x, int):
        raise TypeError
    if x < 0:
        raise ValueError
    return x
```

Passes:

```python
def f(x):
    if not isinstance(x, int):
        raise TypeError
    return x
```

## `long-tuple-unpacking`

Fails:

```python
def f(row):
    a, b, c, d, e = row
    return a + b + c + d + e
```

Passes:

```python
def f(row):
    a, b, c, d = row
    return a + b + c + d
```

## `multi-none-or-chain`

Fails:

```python
def f(a, b):
    if a is None or b is None:
        return 0
    return a + b
```

Passes:

```python
def f(a, b):
    if a is None:
        return 0
    return a + b
```

## `mutual-isinstance-or-and`

Fails:

```python
def f(left, right):
    if isinstance(left, int) or isinstance(right, int):
        return (
            isinstance(left, int) and isinstance(right, int) and left == right
        )
    return False
```

Passes:

```python
def f(left, right):
    if isinstance(left, int):
        return left == right
    return False
```

## `name-the-fields`

Fails:

```python
def field_of(raw: str) -> tuple[str, str, str]:
    return raw
```

Passes:

```python
def split(raw: str) -> tuple[str, str]:
    return (raw, raw)
```

## `namespaces-are-declared`

Fails:

```python
def listed(target):
    return target.__dict__
```

Passes:

```python
class Frozen:
    def __setattr__(self, name, value):
        raise FrozenInstanceError
```

## `no-dataclass`

Fails:

```python
@dataclass
class Point:
    across: int
```

Passes:

```python
from std.record import record


@record
class Point:
    across: int
```

## `no-reflection`

Fails:

```python
def read(value):
    return value.__mro__
```

Passes:

```python
def read(value):
    return value.name
```

## `own-hook-base`

Fails:

```python
from typing import final, override

from app.exporters import Exporter


@final
class CsvExporter(Exporter):
    @override
    def render(self) -> bytes: ...
```

Passes:

```python
from typing import final, override

from app.shapes import Renderer


class CsvRenderer(Renderer):
    def render(self) -> bytes: ...
```

## `per-method-assert-not-none`

Fails:

```python
class A:
    def f(self):
        assert self.conn is not None
        return self.conn
```

Passes:

```python
class A:
    def f(self):
        return self.conn
```

## `record-tagged-union-discriminator`

Fails:

```python
from std.record import record


@record
class Shape:
    kind: str
    radius: float | None = None
    side: None | float = None
```

Passes:

```python
from std.record import record


@record
class Circle:
    radius: float
```

## `redundant-coerce-to-str`

Fails:

```python
def f(x):
    return str(x) if x is not None else ""
```

Passes:

```python
def f(x):
    return str(x)
```

## `repeated-isinstance-validation`

Fails:

```python
def f(a, b):
    if not isinstance(a, int):
        raise TypeError
    if not isinstance(b, int):
        raise TypeError
    return a + b
```

Passes:

```python
def f(a, b):
    if not isinstance(a, int):
        raise TypeError
    return a + b
```

## `return-none-guard-ladder`

Fails:

```python
def f(a, b):
    if a:
        return None
    if b:
        return None
    return 1
```

Passes:

```python
def f(a, b):
    if a:
        return None
    if b:
        return 0
    return 1
```

## `returncode-int-cast`

Fails:

```python
code = int(proc.returncode)
```

Passes:

```python
code = proc.returncode
```

## `rewrap-the-domain-type`

Fails:

```python
from typing import NewType

Money = NewType("Money", Decimal)
Rate = NewType("Rate", Decimal)


def discounted(total: Money, *, rate: Rate) -> Decimal:
    return total * (1 - rate)
```

Passes:

```python
from typing import NewType

Money = NewType("Money", Decimal)
Rate = NewType("Rate", Decimal)


def discounted(total: Money, *, rate: Rate) -> Money:
    return Money(total * (1 - rate))
```

## `specialise-the-call`

Fails:

```python
def searched() -> object:
    nothing: Jump[range] = Jump(found=(), resume=0)
    return nothing
```

Passes:

```python
def searched() -> object:
    nothing = Jump[range](found=(), resume=0)
    return nothing
```

## `stream-is-an-iterator`

Fails:

```python
def lines_of(source: Path) -> Iterable[str]:
    with source.open(encoding="utf-8") as handle:
        for line in handle:
            yield line.rstrip("\n")
```

Passes:

```python
def lines_of(source: Path) -> Iterator[str]:
    with source.open(encoding="utf-8") as handle:
        for line in handle:
            yield line.rstrip("\n")
```

## `structural-inheritance`

Fails:

```python
import ast
from typing import final, override


@final
class CallCounter(ast.NodeVisitor):
    @override
    def __init__(self) -> None:
        super().__init__()

    @override
    def visit_Call(self, node: ast.Call) -> None:
        self.generic_visit(node)
```

Passes:

```python
from typing import Protocol


class Renderer(Protocol):
    root: str

    def render(self) -> bytes: ...


class CsvRenderer(Renderer):
    def render(self) -> bytes: ...
```

## `type-probe-ladder`

Fails:

```python
def f(x):
    if isinstance(x, int):
        g(x)
    if isinstance(x, str):
        h(x)
```

Passes:

```python
def f(x, y):
    if isinstance(x, int):
        g(x)
    if isinstance(y, str):
        h(y)
```

## `type-tests-are-variants`

Fails:

```python
def named(node):
    if isinstance(node, Name):
        return node.value
    elif isinstance(node, Attribute):
        return node.attr
    return None
```

Passes:

```python
def named(node):
    if isinstance(node, Name):
        return node.value
    return None
```

## `typeis-predicate`

Fails:

```python
class Row: ...


class UnpaidRow(Row): ...


def is_unpaid(row: Row) -> bool:
    return isinstance(row, UnpaidRow)
```

Passes:

```python
from typing import TypeIs


class Row: ...


class UnpaidRow(Row): ...


def is_unpaid(row: Row) -> TypeIs[UnpaidRow]:
    return isinstance(row, UnpaidRow)
```

## `cancellation-propagates`

Fails:

```python
async def operation(ready):
    try:
        await checkpoint()
    except CancelledError as error:
        return 1
```

Passes:

```python
async def operation(ready):
    try:
        await checkpoint()
    except CancelledError as error:
        raise
```

## `defensive-except-exception-heavy`

Fails:

```python
def f(a, b):
    try:
        a()
    except Exception as error:
        raise RuntimeError from error
    try:
        b()
    except Exception as error:
        raise RuntimeError from error
```

Passes:

```python
def f(a, b):
    try:
        a()
    except Exception as error:
        raise RuntimeError from error
    try:
        b()
    except ValueError as error:
        raise RuntimeError from error
```

## `defensive-fstring-raise-heavy`

Fails:

```python
def f(a, b, c):
    if a:
        raise ValueError(f"bad a {a}")
    if b:
        raise ValueError(f"bad b {b}")
    if c:
        raise ValueError(f"bad c {c}")
```

Passes:

```python
def f(a, b):
    if a:
        raise ValueError(f"bad a {a}")
    if b:
        raise ValueError(f"bad b {b}")
```

## `defensive-try-soup-function`

Fails:

```python
def f(a, b, c):
    try:
        a()
    except ValueError:
        log()
    try:
        b()
    except ValueError:
        log()
    try:
        c()
    except ValueError:
        log()
```

Passes:

```python
def f(a, b):
    try:
        a()
    except ValueError:
        log()
    try:
        b()
    except ValueError:
        log()
```

## `defensive-validator-function`

Fails:

```python
def f(x):
    if not isinstance(x, int):
        raise TypeError(f"not an int: {x}")
    return x
```

Passes:

```python
def f(x):
    if not isinstance(x, int):
        raise TypeError
    return x
```

## `dict-get-default-inside-keyerror-try`

Fails:

```python
try:
    v = d.get(k, 0)
except KeyError:
    v = 1
```

Passes:

```python
try:
    v = d.get(k, 0)
except ValueError:
    v = 1
```

## `double-guard-same-value`

Fails:

```python
def f(x):
    if not isinstance(x, str):
        raise TypeError
    if not x:
        raise ValueError
    return x
```

Passes:

```python
def f(x, y):
    if not isinstance(x, str):
        raise TypeError
    if not y:
        raise ValueError
    return x
```

## `empty-exception-subclass`

Fails:

```python
class ParseError(Exception):
    pass
```

Passes:

```python
class ParseError(Exception):
    def __init__(self, line: int) -> None:
        super().__init__(line)
```

## `except-return-static-sentinel`

Fails:

```python
try:
    value = load()
except Exception:
    return None
```

Passes:

```python
try:
    value = load()
except KeyError:
    return None
```

## `go-style-err-tuple-return`

Fails:

```python
def f(x):
    if not x:
        return None, "empty"
    return x, None
```

Passes:

```python
def f(x):
    return x, None
```

## `lbyl-isfile-before-open`

Fails:

```python
if os.path.isfile(path):
    with open(path) as f:
        read(f)
```

Passes:

```python
with open(path) as f:
    read(f)
```

## `parse-and-fallback-exception`

Fails:

```python
try:
    return int(text)
except ValueError:
    return 0
```

Passes:

```python
try:
    return int(text)
except OverflowError:
    return 0
```

## `raise-guard-ladder`

Fails:

```python
def f(a, b):
    if a:
        raise ValueError
    if b:
        raise TypeError
    return a
```

Passes:

```python
def f(a):
    if a:
        raise ValueError
    return a
```

## `repeated-if-return-error`

Fails:

```python
def f(a, b):
    if a:
        return "error: a"
    if b:
        return "error: b"
    return ""
```

Passes:

```python
def f(a, b):
    if a:
        return "error: a"
    if b:
        return "ok"
    return ""
```

## `sentinel-fallback-function`

Fails:

```python
def load(path):
    try:
        return read(path)
    except Exception:
        return None
```

Passes:

```python
def load(path):
    try:
        return read(path)
    except OSError:
        return None
```

## `the-handler-concludes`

Fails:

```python
def parsed(raw):
    try:
        return int(raw)
    except ValueError:
        pass
    return None
```

Passes:

```python
def parsed(raw):
    try:
        return int(raw)
    except ValueError as err:
        raise RowUnreadableError(raw=raw) from err
```

## `tuple-value-err-caller-unpack`

Fails:

```python
def f(x):
    value, error = parse(x)
    if error:
        return error
    return value
```

Passes:

```python
def f(x):
    value, rest = parse(x)
    return value + rest
```

## `imports-keep-their-names`

Fails:

```python
import numpy as np
```

Passes:

```python
import re
```

## `static-imports`

Fails:

```python
if fast:
    import math
```

Passes:

```python
import math
```

## `static-modules`

Fails:

```python
from importlib import import_module
```

Passes:

```python
import vulture
```

## `comprehension-past-a-guard`

Fails:

```python
def amounts(rows):
    found: list[int] = []
    for line in rows:
        value = try_parse(line)
        if value is None:
            continue
        found.append(value)
    return tuple(found)
```

Passes:

```python
def amounts(rows):
    found: list[int] = []
    for row in rows:
        found.append(row.value)
    return tuple(found)
```

## `consume-iterator-once`

Fails:

```python
def consume(rows):
    values = iter(rows)
    first = tuple(values)
    return tuple(values)
```

Passes:

```python
def work(rows):
    for row in rows:
        values = (item for item in row)
        consume(tuple(values))
```

## `dict-get-empty-string-default`

Fails:

```python
def f(data, key):
    value = data.get(key, "")
    if value:
        return value
    return "none"
```

Passes:

```python
def f(data, key):
    value = data.get(key)
    if value is not None:
        return value
    return "none"
```

## `fold-the-accumulator`

Fails:

```python
def total_of(rows):
    total = 0
    for row in rows:
        total += row
    return total
```

Passes:

```python
def last_of(rows):
    found = ""
    for row in rows:
        found = row.strip()
    return found
```

## `for-range-len`

Fails:

```python
for i in range(len(xs)):
    f(i, xs[i])
```

Passes:

```python
for i, x in enumerate(xs):
    f(i, x)
```

## `get-then-none-check`

Fails:

```python
def f(d):
    v = d.get("k")
    if v is None:
        return 0
    return v
```

Passes:

```python
def f(d):
    if "k" not in d:
        return 0
    return d["k"]
```

## `len-as-condition`

Fails:

```python
ok = len(xs) == 0
```

Passes:

```python
ok = len(xs) == 3
```

## `len-comparison`

Fails:

```python
ok = len(xs) > 0
```

Passes:

```python
ok = len(xs) > 3
```

## `list-dict-keys`

Fails:

```python
ks = list(d.keys())
```

Passes:

```python
ks = list(d)
```

## `list-map-filter`

Fails:

```python
def f(xs):
    return list(map(str, xs))
```

Passes:

```python
def f(xs):
    return [str(x) for x in xs]
```

## `manual-dict-counter-if-else`

Fails:

```python
def f(words):
    counts = {}
    for word in words:
        if word in counts:
            counts[word] += 1
        else:
            counts[word] = 1
    return counts
```

Passes:

```python
def f(words):
    return FrozenOrderedDict(Counter(words))
```

## `manual-find-return-none`

Fails:

```python
def f(items):
    for item in items:
        if item.ok:
            return item
    return None
```

Passes:

```python
def f(items):
    for item in items:
        if item.ok:
            return item
    raise LookupError
```

## `materialize-then-sort-return`

Fails:

```python
def f(items):
    names = [item.name for item in items]
    return sorted(names)
```

Passes:

```python
def f(items):
    return sorted(item.name for item in items)
```

## `none-continue-in-loop`

Fails:

```python
def f(items):
    for item in items:
        if item is None:
            continue
        g(item)
```

Passes:

```python
def f(items):
    for item in items:
        g(item)
```

## `operator-item-access`

Fails:

```python
from operator import getitem

value = getitem(items, key)
```

Passes:

```python
value = box.first
```

## `readability-budget`

Fails:

```python
cells = [
    c
    for row in grid
    for c in row
    if c.visible and c.owner == player and not c.frozen
]
```

Passes:

```python
def is_selectable(cell, *, player):
    return cell.visible and cell.owner == player and not cell.frozen


cells = [c for row in grid for c in row if is_selectable(c, player=player)]
```

## `repetitive-list-append-elif`

Fails:

```python
def f(codes):
    labels = []
    for code in codes:
        if code == 1:
            labels.append("one")
        elif code == 2:
            labels.append("two")
        elif code == 3:
            labels.append("three")
    return labels
```

Passes:

```python
LABELS = FrozenOrderedDict({1: "one", 2: "two", 3: "three"})


def f(codes):
    return FrozenList(
        label for code in codes if (label := LABELS.get(code)) is not None
    )
```

## `sorted-dict-keys-wrap`

Fails:

```python
ks = sorted(d.keys())
```

Passes:

```python
ks = sorted(d)
```

## `sorted-key-indexed-dict-comprehension`

Fails:

```python
d2 = {k: d[k] for k in sorted(d.keys())}
```

Passes:

```python
d2 = dict(sorted(d.items()))
```

## `sorted-list-comprehension-wrap`

Fails:

```python
ys = sorted([f(x) for x in xs])
```

Passes:

```python
ys = sorted(f(x) for x in xs)
```

## `stateless-fields`

Fails:

```python
@dataclass(frozen=True, slots=True, kw_only=True)
class Record:
    values: tuple[Iterator[int], ...]
```

Passes:

```python
@dataclass(frozen=True, slots=True, kw_only=True)
class Record:
    values: FrozenList[int]
```

## `tokenizer-char-append-branch`

Fails:

```python
class Lexer:
    def step(self, token):
        self.tokens.append(token)
        self.pos += 1
```

Passes:

```python
class Lexer:
    def step(self, token):
        self.tokens.append(token)
```

## `triple-attr-none-default-chain`

Fails:

```python
def f(data):
    name = data.get("name", "") or "anonymous"
    g(name)
```

Passes:

```python
def f(data):
    name = data.get("name", "anonymous")
    g(name)
```

## `unnecessary-list-call`

Fails:

```python
for x in list(xs):
    f(x)
```

Passes:

```python
for x in xs:
    f(x)
```

## `verbose-dict-key-access`

Fails:

```python
def f(d):
    v = None
    if "name" in d:
        v = d["name"]
    return v
```

Passes:

```python
def f(d):
    return d.get("name")
```

## `verbose-missing-remove-loop`

Fails:

```python
def f(required, target):
    missing = list(required)
    for item in required:
        if item in target:
            missing.remove(item)
    return missing
```

Passes:

```python
def f(required, target):
    present = FrozenOrderedSet(target)
    return FrozenList(item for item in required if item not in present)
```

## `zip-pairs-by-position`

Fails:

```python
for x, y in zip(xs, ys):
    f(x, y)
```

Passes:

```python
for point in points:
    f(point.x, point.y)
```

## `double-conversion-int-float`

Fails:

```python
n = int(float(x))
```

Passes:

```python
n = int(x)
```

## `duplicate-regex-return`

Fails:

```python
def kind(text):
    if re.search("a", text):
        return 1
    if re.search("b", text):
        return 1
    return 0
```

Passes:

```python
def kind(text):
    if re.search("a", text):
        return 1
    if re.search("b", text):
        return 2
    return 0
```

## `join-list-comprehension`

Fails:

```python
s = "".join([str(x) for x in xs])
```

Passes:

```python
s = "".join(str(x) for x in xs)
```

## `manual-bool-str-parse`

Fails:

```python
def f(val):
    out = None
    if val == "true":
        out = True
    elif val == "false":
        out = False
    return out
```

Passes:

```python
def f(val):
    return {"true": True, "false": False}.get(val)
```

## `manual-float-dot-check`

Fails:

```python
def f(val):
    out = 0.0
    if "." in val:
        out = float(val)
    return out
```

Passes:

```python
def f(val):
    return float(val)
```

## `manual-line-continuation-join`

Fails:

```python
def f(parts):
    line = ""
    for part in parts:
        line += " " + part
    return line
```

Passes:

```python
def f(parts):
    return " ".join(parts)
```

## `manual-quote-strip`

Fails:

```python
def f(val):
    out = val
    if val.startswith('"') and val.endswith('"'):
        out = val[1:-1]
    return out
```

Passes:

```python
def f(val):
    return val
```

## `manual-removeprefix-replace`

Fails:

```python
t = s.replace(p, "") if s.startswith(p) else s
```

Passes:

```python
t = s.removeprefix(p)
```

## `oswalk-relpath-sep-replace`

Fails:

```python
import os


def f(root):
    for base, _dirs, files in os.walk(root):
        for name in files:
            g(
                os.path.relpath(os.path.join(base, name), root).replace(
                    os.sep, "/"
                )
            )
```

Passes:

```python
from pathlib import Path


def f(root):
    for path in Path(root).rglob("*"):
        g(path.relative_to(root).as_posix())
```

## `redundant-blank-check`

Fails:

```python
def f(lines):
    for line in lines:
        if line.isspace() or not line:
            continue
        text = line.strip()
        if not text:
            continue
        g(text)
```

Passes:

```python
def f(lines):
    for line in lines:
        text = line.strip()
        if not text:
            continue
        g(text)
```

## `suffix-slice-removesuffix`

Fails:

```python
stem = name[: -len(".py")]
```

Passes:

```python
stem = name.removesuffix(".py")
```

## `verbose-string-concat-str`

Fails:

```python
s = str(x) + str(y)
```

Passes:

```python
s = f"{x}{y}"
```

## `verbose-string-literal-plus-str`

Fails:

```python
s = "n=" + str(x)
```

Passes:

```python
s = f"n={x}"
```

## `verbose-type-conversion-chain`

Fails:

```python
s = str(int(x))
```

Passes:

```python
s = str(x)
```

## `assert-meaningful`

Fails:

```python
def test_compute(value: int) -> None:
    assert True, "constant"
```

Passes:

```python
def test_compute(value: int) -> None:
    assert value == value, "integer subclass equality"
```

## `no-monkeypatch`

Fails:

```python
def test_reads(monkeypatch):
    monkeypatch.setenv("PATH", "/bin")
```

Passes:

```python
def test_reads(tmp_path):
    assert ran(context(tmp_path, faked(printed("ok")), PATH="/bin"))
```

## `setup-from-helpers`

Fails:

```python
@pytest.fixture(autouse=True)
def reset():
    clear()
```

Passes:

```python
def test_counts_words():
    assert counts(sample()) == {"a": 1}
```

## `starts-own-program`

Fails:

```python
def ran(case: Case, example: Path, project: Path, gate: Gate) -> Ran:
    lay(example, case, project)
    done = gate(project, "commit", f"--checks={case.unit}")
    return Ran(done.outcome(case.unit))
```

Passes:

```python
def ran(
    case: Case,
    *,
    project: Mapping[str, str],
    judge: Callable[[Case, Mapping[str, str]], Outcome],
) -> Ran:
    return reported(judge(case, project))
```

## `pure-import-time`

Fails:

```python
def register():
    pass


register()
```

Passes:

```python
def register():
    pass


if __name__ == "__main__":
    register()
```

## `static-builtins`

Fails:

```python
from builtins import compile as build

build("1", "input", "eval")
```

Passes:

```python
def build(compile):
    return compile()
```

## `clock-read`

Fails:

```python
def due() -> bool:
    return datetime.now() > DEADLINE
```

Passes:

```python
def due(now: datetime) -> bool:
    return now > DEADLINE
```

## `core-no-raise`

Fails:

```python
def compute():
    raise ValueError("input")
```

Passes:

```python
from std.result import Err, Ok, Result


def compute(text: str) -> Result[int, str]:
    if not text.isdecimal():
        return Err("input")
    return Ok(int(text))
```

## `core-no-while`

Fails:

```python
def compute():
    while True:
        break
```

Passes:

```python
def compute(values: tuple[int, ...]) -> int:
    total = 0
    for value in values:
        total += value
    return total
```

## `handle-results`

Fails:

```python
def compute():
    _ = compute()
```

Passes:

```python
def compute():
    return compute()
```

## `the-core-touches-nothing`

Fails:

```python
x = open
```

Passes:

```python
from datetime import datetime


def is_expired(expires_at: datetime, *, now: datetime) -> bool:
    return expires_at < now
```

## `typeddict-in-shell`

Fails:

```python
class Payload(TypedDict):
    word: str
    count: int
```

Passes:

```python
@record
class Tally:
    word: str
    count: int
```
