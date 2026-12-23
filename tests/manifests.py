from librarian.shell.manifests import read_config, read_manifest
from tests.support import repo_path
lazy from librarian.core.packages import Manifest


def manifest_of(file_name: str, *, text: str) -> Manifest | None:
    found = repo_path(file_name)
    return read_manifest(found, value=read_config(found, text=text))
