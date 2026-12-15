from asyncio import AbstractEventLoop, get_running_loop
from concurrent.futures import ThreadPoolExecutor
from typing import Never, overload

from std import runtime
from std.effect import Clock, Effect, Environment, Random, Scope
from std.result import Ok, Result, catching

type _RuntimeServices = Clock | Environment | Random | Scope


@catching(RuntimeError)
def _running_loop() -> AbstractEventLoop:
    return get_running_loop()


@overload
def run[T](found: Effect[T, Never, _RuntimeServices], /) -> Ok[T]: ...


@overload
def run[T, E](found: Effect[T, E, _RuntimeServices], /) -> Result[T, E]: ...


def run[T, E](found: Effect[T, E, _RuntimeServices], /) -> Result[T, E]:
    if isinstance(_running_loop(), Ok):
        with ThreadPoolExecutor(max_workers=1) as worker:
            return worker.submit(runtime.run, found, core_limit=1).result()
    return runtime.run(found, core_limit=1)
