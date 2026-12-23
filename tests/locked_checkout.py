from typing import Final

COMMIT: Final = "1" * 40


def lock(commit: str) -> str:
    return f"""\
version = 1

[[package]]
name = "app"
version = "0.1.0"
source = {{ virtual = "." }}

[[package]]
name = "pydantic"
version = "0.1.0"
source = {{ registry = "https://pypi.org/simple" }}

[[package]]
name = "std"
version = "0.1.0"
source = {{ git = "https://example.com/std.git?rev=main#{commit}" }}

[[package]]
name = "tools"
version = "0.1.0"
source = {{ editable = "tools" }}
"""
