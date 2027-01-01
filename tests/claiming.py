lazy from collections.abc import Iterable

from librarian.core.agents import AgentName, Named
from librarian.core.claims import ClaimResult
from librarian.core.holds import Aspect, Stated
from tests.claim_requests import claim_request
lazy from librarian.core.agents import Identity
lazy from librarian.core.symbols import SymbolId
lazy from librarian.shell.application import Librarian


def claim(
    found: Librarian,
    agent: Identity | str,
    aspect: Aspect,
    *symbol_ids: SymbolId,
    reads: Iterable[SymbolId] = (),
    read_as: Aspect = Aspect.SIGNATURE,
) -> ClaimResult:
    request = claim_request(
        aspect,
        *symbol_ids,
        reads=reads,
        read_as=read_as,
        intent=Stated(text=""),
    )
    who = Named(name=AgentName(agent)) if isinstance(agent, str) else agent
    return found.claim(who, request=request)
