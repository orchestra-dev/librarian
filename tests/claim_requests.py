lazy from collections.abc import Iterable

from std.collections import (
    FrozenList,
)

from librarian.core.claims import ClaimRequest, SymbolAspect
from librarian.core.holds import Aspect
lazy from librarian.core.holds import Intent
lazy from librarian.core.symbols import SymbolId


def claim_request(
    aspect: Aspect,
    *symbol_ids: SymbolId,
    reads: Iterable[SymbolId],
    read_as: Aspect = Aspect.SIGNATURE,
    intent: Intent,
) -> ClaimRequest:
    return ClaimRequest(
        writes=FrozenList.of(
            SymbolAspect(symbol=symbol, aspect=aspect) for symbol in symbol_ids
        ),
        reads=FrozenList.of(
            SymbolAspect(symbol=symbol, aspect=read_as) for symbol in reads
        ),
        intent=intent,
    )
