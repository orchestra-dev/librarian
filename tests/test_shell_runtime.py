import asyncio
from pathlib import Path

import pytest
from std.effect import Effect, effect, settled
from std.files import write
from std.result import Err, Ok, Result, raised, value
from std.runtime import NestedRunError

from librarian.shell.runtime import run


def _run_inside_loop[T, E](found: Effect[T, E], /) -> Ok[Result[T, E]]:
    return Ok(found > run)


async def _on_loop[T, E](found: Effect[T, E], /) -> Result[T, E]:
    return value(await (settled(Ok(found)) >> _run_inside_loop))


def test_sync_entry_point_inside_running_event_loop_runs_effect_once(
    tmp_path: Path,
) -> None:
    path = tmp_path / "calls"
    _ = path.write_bytes(b"")

    @effect
    async def counted() -> Err[str]:
        raised(await (b"1" >> write(bytes, mode="append") >> path))
        return Err("failed")

    assert asyncio.run(_on_loop(counted())) == Err("failed")
    assert path.read_bytes() == b"1"


def test_sync_entry_point_propagates_exception_from_worker() -> None:
    failure = NestedRunError()

    def crashed(_: None) -> Ok[int]:
        raise failure

    with pytest.raises(NestedRunError) as caught:
        _ = asyncio.run(_on_loop(settled(Ok(None)) >> crashed))
    assert caught.value is failure


def test_sync_entry_point_can_be_called_from_an_effect_on_worker() -> None:
    @effect
    async def nested() -> Ok[int]:
        return Ok(value(await _on_loop(settled(Ok(42)))))

    assert asyncio.run(_on_loop(nested())) == Ok(42)
