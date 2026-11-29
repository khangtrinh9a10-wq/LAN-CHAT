"""Danh sách peer được phát hiện trong LAN."""

import threading
import time

from lan_chat.config import PEER_TIMEOUT


class PeerRegistry:
    """Cả hai: giữ danh sách peer dùng chung an toàn giữa các thread."""

    def __init__(self) -> None:
        """Cả hai: tạo registry rỗng và lock bảo vệ dữ liệu."""
        self._peers: dict[str, dict] = {}
        self._lock = threading.Lock()

    def upsert_peer(self, peer_id: str, name: str, ip: str, tcp_port: int,
                    status: str = "online") -> tuple[bool, bool]:
        """Server: lưu HELLO và trả về cờ peer mới, cờ đổi trạng thái."""
        with self._lock:
            previous = self._peers.get(peer_id)
            self._peers[peer_id] = {"peer_id": peer_id, "name": name, "ip": ip,
                                    "tcp_port": tcp_port, "status": status,
                                    "last_seen": time.monotonic()}
            return previous is None, previous is not None and previous["status"] != status

    def get_peer(self, peer_id: str) -> dict | None:
        """Client: lấy bản sao thông tin peer để mở kết nối TCP."""
        with self._lock:
            peer = self._peers.get(peer_id)
            return dict(peer) if peer and time.monotonic() - peer["last_seen"] <= PEER_TIMEOUT else None

    def get_online_peers(self) -> list[dict]:
        """Cả hai: lấy danh sách peer hiện diện để hiển thị."""
        with self._lock:
            now = time.monotonic()
            peers = [dict(peer) for peer in self._peers.values() if now - peer["last_seen"] <= PEER_TIMEOUT]
        return sorted(peers, key=lambda peer: (peer["name"].lower(), peer["peer_id"]))

    def remove_expired_peers(self, timeout: float = PEER_TIMEOUT) -> list[dict]:
        now = time.monotonic()
        with self._lock:
            expired_ids = [
                pid
                for pid, info in self._peers.items()
                if (now - info["last_seen"]) > timeout
            ]
            expired_peers = []
            for pid in expired_ids:
                peer = self._peers.pop(pid)
                peer["status"] = "offline"
                expired_peers.append(peer)
            return expired_peers