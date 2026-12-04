import subprocess
from pathlib import Path

import pytest


class Repo:
    """A throwaway git repo: write files, commit, and ask for the diff against the first commit."""

    def __init__(self, root: Path):
        self.root = root
        self.git("init", "-q", "-b", "main")
        self.git("config", "user.email", "t@example.com")
        self.git("config", "user.name", "Test")

    def git(self, *args: str) -> str:
        return subprocess.run(
            ["git", *args], cwd=self.root, check=True, capture_output=True, text=True
        ).stdout

    def write(self, path: str, text: str) -> None:
        p = self.root / path
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)

    def delete(self, path: str) -> None:
        (self.root / path).unlink()

    def commit(self, message: str = "change") -> str:
        self.git("add", "-A")
        self.git("commit", "-q", "-m", message)
        return self.git("rev-parse", "HEAD").strip()


@pytest.fixture
def repo(tmp_path: Path) -> Repo:
    r = Repo(tmp_path)
    r.write("apps/notes-api/src/notes_api/app.py", "def a():\n    return 1\n")
    r.write("apps/notes-api/tests/test_app.py", "def test_a():\n    assert 1\n    assert 2\n")
    r.write(
        "apps/notes-api/pyproject.toml",
        '[project]\nname = "notes-api"\ndependencies = [\n    "fastapi>=0.115",\n]\n',
    )
    r.write("uv.lock", "version = 1\n")
    r.write("README.md", "# sample\n")
    r.commit("base")
    return r
