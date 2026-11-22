import threading
import time
from config import PEER_TIMEOUT


class PeerRegistry:
    def __init__(self) -> None:
        self._peers: dict[str, dict] = {}
        self._lock = threading.Lock()

    def upsert_peer(
        self,
        peer_id: str,
        name: str,
        ip: str,
        tcp_port: int,
        status: str = "online",
    ) -> tuple[bool, bool]:
        with self._lock:
            is_new = peer_id not in self._peers
            status_changed = not is_new and self._peers[peer_id]["status"] != status
            self._peers[peer_id] = {
                "peer_id": peer_id,
                "name": name,
                "ip": ip,
                "tcp_port": tcp_port,
                "status": status,
                "last_seen": time.monotonic(),
            }
            return is_new, status_changed

    def remove_expired_peers(self, timeout: float = PEER_TIMEOUT) -> list[dict]:
        now = time.monotonic()
        with self._lock:
            expired_ids = [
                pid
                for pid, info in self._peers.items()
                if (now - info["last_seen"]) > timeout
            ]
            expired_peers = [self._peers.pop(pid) for pid in expired_ids]
            return expired_peers

    def get_online_peers(self) -> list[dict]:
        with self._lock:
            peers = [dict(info) for info in self._peers.values()]
        peers.sort(key=lambda p: (p["name"].lower(), p["peer_id"]))
        return peers

    def get_peer(self, peer_id: str) -> dict | None:
        with self._lock:
            info = self._peers.get(peer_id)
            return dict(info) if info is not None else None

    def remove_peer(self, peer_id: str) -> dict | None:
        with self._lock:
            removed = self._peers.pop(peer_id, None)
            return dict(removed) if removed is not None else None


if __name__ == "__main__":
    # Kịch bản tự kiểm thử (Unit Test nhanh)
    registry = PeerRegistry()

    # 1. Test thêm mới & trùng lặp
    assert registry.upsert_peer("khang-5002", "Khang", "192.168.1.11", 5002, "online") == (True, False)
    assert registry.upsert_peer("khang-5002", "Khang", "192.168.1.11", 5002, "online") == (False, False)

    # 2. Test đổi trạng thái
    assert registry.upsert_peer("khang-5002", "Khang", "192.168.1.11", 5002, "away") == (False, True)

    # 3. Test timeout (dùng timeout=1.5s để test nhanh thay vì đợi 10s)
    registry.upsert_peer("lam-5003", "Lâm", "192.168.1.12", 5003, "online")
    time.sleep(1.0)
    # Gia hạn chỉ cho Lâm, bỏ mặc Khang
    registry.upsert_peer("lam-5003", "Lâm", "192.168.1.12", 5003, "online")
    time.sleep(0.7)  # Khang đã im lặng 1.7s (> 1.5s), Lâm mới 0.7s (< 1.5s)

    expired = registry.remove_expired_peers(timeout=1.5)
    assert len(expired) == 1 and expired[0]["peer_id"] == "khang-5002"
    assert registry.get_peer("khang-5002") is None
    assert registry.get_peer("lam-5003") is not None

    # 4. Test an toàn bản sao (Copy safety)
    lam_copy = registry.get_peer("lam-5003")
    lam_copy["name"] = "FakeName"
    assert registry.get_peer("lam-5003")["name"] == "Lâm"

    print("PASS: Tất cả test case của PeerRegistry hoạt động chính xác!")