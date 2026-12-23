import asyncio
from pathlib import Path

import pytest
from std import blocking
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

    on_loop = _on_loop(counted())
    assert asyncio.run(on_loop) == Err("failed")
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
        input_settled = settled(Ok(42))
        result = value(await _on_loop(input_settled))
        return Ok(result)

    on_loop = _on_loop(nested())
    assert asyncio.run(on_loop) == Ok(42)


def test_a_blocking_caller_can_enter_a_synchronous_librarian_operation() -> (
    None
):
    def operation() -> int:
        answer = settled(Ok(42))
        return value(answer > run)

    assert (blocking.call(operation) > run) == Ok(42)
