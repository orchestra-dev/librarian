from typing import Final, final, override

import pytest
from hypothesis import settings
from hypothesis.errors import InvalidArgument
from std.record import error
from std.result import Err, catching

HERMETIC: Final = "hermetic"


@final
@error
class HermeticProfileError(ValueError):
    reason: str

    @override
    def __str__(self) -> str:
        return f"the hermetic hypothesis profile is invalid: {self.reason}"


@catching(InvalidArgument)
def _hermetic(parent: settings) -> settings:
    return settings(parent, database=None, derandomize=True)


def hermetic(parent: settings) -> settings:
    built = _hermetic(parent)
    if isinstance(built, Err):
        raise HermeticProfileError(reason=str(built.error)) from built.error
    return built.value


@catching(InvalidArgument)
def _configure() -> None:
    settings.register_profile(HERMETIC, hermetic(settings()))
    settings.load_profile(HERMETIC)


@pytest.hookimpl(trylast=True)
def pytest_configure() -> None:
    match _configure():
        case Err(failure):
            raise HermeticProfileError(reason=str(failure)) from failure
        case _:
            return
