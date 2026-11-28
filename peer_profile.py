"""Danh tính ổn định và khóa sử dụng độc quyền cho một profile LAN Chat."""

import os
from pathlib import Path
import re
import uuid


def profile_path(name: str) -> Path:
    if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,47}", name):
        raise ValueError("Profile cần 1–48 ký tự a-z, 0-9, dấu gạch hoặc gạch dưới")
    root = os.environ.get("LOCALAPPDATA") or os.environ.get("XDG_DATA_HOME")
    return (Path(root) if root else Path.home() / ".local" / "share") / "LAN-CHAT" / "profiles" / name


class PeerProfile:
    def __init__(self, directory: Path):
        directory.mkdir(parents=True, exist_ok=True)
        self._lock = (directory / "instance.lock").open("a+b")
        try:
            if os.name == "nt":
                import msvcrt
                self._lock.seek(0)
                msvcrt.locking(self._lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(self._lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            self.close()
            raise OSError("Profile đang được sử dụng. Hãy chọn --profile khác.") from exc
        try:
            identity = directory / "peer_id"
            if identity.exists():
                self.peer_id = identity.read_text(encoding="ascii").strip()
                if not re.fullmatch(r"[0-9a-f]{32}", self.peer_id):
                    raise ValueError("peer_id trong profile bị hỏng")
            else:
                self.peer_id = uuid.uuid4().hex
                temporary = directory / "peer_id.tmp"
                temporary.write_text(self.peer_id + "\n", encoding="ascii")
                temporary.replace(identity)
        except (OSError, ValueError):
            self.close()
            raise

    def close(self):
        self._lock.close()
