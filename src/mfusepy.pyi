from typing import final

@final
class FUSE:
    def __init__(
        self, operations: object, mountpoint: str, **options: bool
    ) -> None: ...
