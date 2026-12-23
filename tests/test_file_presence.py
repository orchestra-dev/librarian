from pathlib import Path

from librarian.shell.file_reads import paths_absent


def test_an_inaccessible_lookup_is_not_evidence_of_absence(
    tmp_path: Path,
) -> None:
    candidate = "pkg/config.py"
    assert paths_absent(tmp_path, (candidate,))
    pkg = tmp_path / "pkg"
    pkg.symlink_to("pkg")
    assert not paths_absent(tmp_path, (candidate,))
