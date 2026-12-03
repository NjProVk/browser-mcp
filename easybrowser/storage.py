import shutil
import tempfile
import uuid
from pathlib import Path


class ProfileDirectory:
    """Own exactly one generated child; never remove a caller-supplied parent directory."""

    def __init__(self, parent: str | Path | None = None):
        self.root = Path(parent or tempfile.gettempdir()).expanduser().resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self.path = Path(tempfile.mkdtemp(prefix="easybrowser-", dir=self.root)).resolve()
        self.name = str(self.path)
        self._owner = uuid.uuid4().hex
        (self.path / ".easybrowser-owner").write_text(self._owner, encoding="ascii")

    def cleanup(self) -> None:
        if not self.path.exists():
            return
        resolved = self.path.resolve()
        if self.path.is_symlink() or resolved != self.path or resolved.parent != self.root:
            raise RuntimeError("Refusing to remove a changed browser profile path")
        marker = resolved / ".easybrowser-owner"
        if not marker.is_file() or marker.read_text(encoding="ascii") != self._owner:
            raise RuntimeError("Refusing to remove a profile with a changed ownership marker")
        shutil.rmtree(resolved)
