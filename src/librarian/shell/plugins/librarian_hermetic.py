from typing import Final, final, override

import pytest
from hypothesis import settings
from hypothesis.errors import InvalidArgument
from std.record import error

HERMETIC: Final = "hermetic"


@final
@error
class HermeticProfileError(ValueError):
    reason: str

    @override
    def __str__(self) -> str:
        return f"the hermetic hypothesis profile is invalid: {self.reason}"


def hermetic(parent: settings) -> settings:
    try:
        return settings(parent, database=None, derandomize=True)
    except InvalidArgument as failure:
        raise HermeticProfileError(reason=str(failure)) from failure


@pytest.hookimpl(trylast=True)
def pytest_configure() -> None:
    try:
        settings.register_profile(HERMETIC, hermetic(settings()))
        settings.load_profile(HERMETIC)
    except InvalidArgument as failure:
        raise HermeticProfileError(reason=str(failure)) from failure
