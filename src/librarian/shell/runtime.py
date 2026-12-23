from asyncio import AbstractEventLoop, get_running_loop
from concurrent.futures import ThreadPoolExecutor
from contextvars import Context
from typing import Final, Never, final, overload

from std import runtime
from std.effect import Clock, Effect, Environment, Random, Scope
from std.result import Ok, Result, catching

type _RuntimeServices = Clock | Environment | Random | Scope


@catching(RuntimeError)
def _running_loop() -> AbstractEventLoop:
    return get_running_loop()


_terminal: Final = runtime.run(core_limit=1)


def _execute[T, E](found: Effect[T, E, _RuntimeServices], /) -> Result[T, E]:
    return found > _terminal


@final
class _Run:
    @overload
    @staticmethod
    def _run[T](found: Effect[T, Never, _RuntimeServices], /) -> Ok[T]: ...

    @overload
    @staticmethod
    def _run[T, E](
        found: Effect[T, E, _RuntimeServices],
        /,
    ) -> Result[T, E]: ...

    @staticmethod
    def _run[T, E](found: Effect[T, E, _RuntimeServices], /) -> Result[T, E]:
        match _running_loop():
            case Ok():
                with ThreadPoolExecutor(max_workers=1) as worker:
                    return worker.submit(_execute, found).result()
            case _:
                return Context().run(_execute, found)

    __lt__ = _run


run: Final = _Run()
