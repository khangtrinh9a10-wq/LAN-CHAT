"""Lưu lịch sử cục bộ bằng SQLite trên một worker chuyên dụng."""

from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import sqlite3
import threading
from typing import Callable


class HistoryStore:
    def __init__(self, path: Path, on_error: Callable[[str], None]):
        """Cả hai: mở database và khôi phục dữ liệu trên worker SQLite."""
        self._worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="SQLite-history")
        self._lock = threading.Lock()
        self._closed = False
        self._connection = None
        self._on_error = on_error
        self._last_error = ""
        try:
            self.initial = self._worker.submit(self._open, path).result()
        except Exception as exc:
            self.close()
            raise OSError(f"Không mở được lịch sử SQLite: {exc}") from exc

    def _open(self, path):
        """Cả hai: tạo bảng và đánh dấu tin chờ của phiên trước là gián đoạn."""
        self._connection = conn = sqlite3.connect(path, timeout=5)
        conn.execute("PRAGMA journal_mode=WAL")
        conn.executescript("""
            CREATE TABLE IF NOT EXISTS messages (
                conversation_id TEXT NOT NULL,
                msg_id TEXT NOT NULL,
                record TEXT NOT NULL,
                PRIMARY KEY (conversation_id, msg_id)
            );
            CREATE TABLE IF NOT EXISTS conversations (
                peer_id TEXT PRIMARY KEY,
                unread INTEGER NOT NULL DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS peers (
                peer_id TEXT PRIMARY KEY,
                name TEXT NOT NULL
            );
        """)
        histories = {}
        with conn:
            for peer_id, msg_id, payload in conn.execute(
                    "SELECT conversation_id, msg_id, record FROM messages ORDER BY rowid").fetchall():
                record = json.loads(payload)
                if record.get("tx_state") == "queued":
                    record.update(tx_state="failed", tx_reason="Gửi bị gián đoạn khi ứng dụng đóng.")
                    conn.execute("UPDATE messages SET record=? WHERE conversation_id=? AND msg_id=?",
                                 (json.dumps(record, ensure_ascii=False), peer_id, msg_id))
                histories.setdefault(peer_id, []).append(record)
        return {"histories": histories,
                "unread": dict(conn.execute("SELECT peer_id, unread FROM conversations")),
                "peers": {peer_id: {"peer_id": peer_id, "name": name, "status": "offline"}
                          for peer_id, name in conn.execute("SELECT peer_id, name FROM peers")}}

    def _submit(self, operation):
        """Cả hai: xếp tác vụ theo thứ tự và báo lỗi qua Event Queue."""
        def run():
            try:
                with self._connection:
                    operation(self._connection)
                self._last_error = ""
            except Exception as exc:
                reason = f"Không lưu được lịch sử SQLite: {exc}"
                if reason != self._last_error:
                    self._on_error(reason)
                self._last_error = reason

        with self._lock:
            if not self._closed:
                self._worker.submit(run)

    def save_message(self, record: dict, unread: int):
        """Cả hai: lưu nguyên bản ghi và unread bằng một transaction."""
        payload = json.dumps(record, ensure_ascii=False)
        peer_id, msg_id = record["conversation_id"], record["msg_id"]

        def save(conn):
            conn.execute("INSERT INTO messages VALUES (?, ?, ?) ON CONFLICT(conversation_id, msg_id) "
                         "DO UPDATE SET record=excluded.record", (peer_id, msg_id, payload))
            conn.execute("INSERT OR REPLACE INTO conversations VALUES (?, ?)", (peer_id, unread))

        self._submit(save)

    def replace_history(self, peer_id: str, records: list[dict], unread: int):
        """Cả hai: lưu lịch sử vừa ghép theo đúng thứ tự trong một transaction."""
        rows = [(peer_id, row["msg_id"], json.dumps(row, ensure_ascii=False)) for row in records]

        def save(conn):
            conn.execute("DELETE FROM messages WHERE conversation_id=?", (peer_id,))
            conn.executemany("INSERT INTO messages VALUES (?, ?, ?)", rows)
            conn.execute("INSERT OR REPLACE INTO conversations VALUES (?, ?)", (peer_id, unread))

        self._submit(save)

    def save_peer(self, peer_id: str, name: str):
        """Cả hai: lưu tên theo danh tính, không lưu endpoint như peer online."""
        self._submit(lambda conn: conn.execute("INSERT OR REPLACE INTO peers VALUES (?, ?)",
                                              (peer_id, name)))

    def set_unread(self, peer_id: str, unread: int):
        """Cả hai: ghi trạng thái đã đọc sau khi mở hội thoại."""
        self._submit(lambda conn: conn.execute("INSERT OR REPLACE INTO conversations VALUES (?, ?)",
                                              (peer_id, unread)))

    def clear_conversation(self, peer_id: str):
        """Cả hai: xóa lịch sử và unread của một hội thoại trong transaction."""
        def clear(conn):
            conn.execute("DELETE FROM messages WHERE conversation_id=?", (peer_id,))
            conn.execute("DELETE FROM conversations WHERE peer_id=?", (peer_id,))
        self._submit(clear)

    def close(self):
        """Cả hai: ghi hết hàng đợi rồi đóng SQLite trên worker sở hữu nó."""
        with self._lock:
            if self._closed:
                return
            self._closed = True
            closing = self._worker.submit(self._close_connection)
        try:
            closing.result()
        finally:
            self._worker.shutdown(wait=True)

    def _close_connection(self):
        """Cả hai: giải phóng connection trong đúng thread SQLite."""
        if self._connection is not None:
            self._connection.close()
