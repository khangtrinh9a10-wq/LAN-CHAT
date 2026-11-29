"""Kiểm thử UX qua TCP thật, xác nhận đã xem và tải tiếp phần tệp còn thiếu."""

import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import tests.test_file_chat_integration as integration
from lan_chat.chat.chat_manager import ChatManager
from lan_chat.transfer.file_transfer import FileDownloader, FileIntegrityError, FileTransferError, FILE_CHUNK_SIZE
from lan_chat.protocol import (TYPE_GROUP_TYPING, TYPE_READ_RECEIPT,
                      build_activity_message, recv_frame, validate_tcp_message)
from tests.test_private_chat import wait_until


class UXProtocolTests(unittest.TestCase):
    def test_failed_read_ack_can_retry_and_successful_ack_is_not_queued_twice(self):
        from lan_chat.chat.chat_activity import announce_read
        from lan_chat.network.tcp_transport import ChatSession, SendQueueFull

        link = ChatSession("b", None, "outgoing")
        link.ux_enabled = True
        def full(*args, **kwargs):
            raise SendQueueFull("TX Queue đầy")
        announce_read(link, full, "a", ["message"])
        self.assertEqual(link.read_announced, set())
        queued = []
        def enqueue(message, *, result):
            queued.append(message)
            result(None)
        announce_read(link, enqueue, "a", ["message"])
        announce_read(link, enqueue, "a", ["message"])
        self.assertEqual(len(queued), 1)
        link.ux_enabled = False
        announce_read(link, enqueue, "a", ["another"])
        self.assertEqual(len(queued), 1)

    def test_activity_validation_rejects_bad_scope_and_values(self):
        typing = build_activity_message("a", active=True)
        receipt = build_activity_message("b", msg_ids=["message"])
        self.assertEqual(validate_tcp_message(receipt)["type"], TYPE_READ_RECEIPT)
        self.assertEqual(build_activity_message("a", active=True, group_id="room")["type"], TYPE_GROUP_TYPING)
        for message in (dict(typing, active=1), dict(typing, peer_id=""), dict(typing, group_id="other"),
                        dict(receipt, msg_ids=[]), dict(receipt, msg_ids=["same", "same"]),
                        dict(receipt, msg_ids=[str(i) for i in range(101)])):
            with self.assertRaises(ValueError):
                validate_tcp_message(message)

    def test_read_ack_is_persisted_only_for_own_known_message(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "history.db"
            manager = ChatManager("a", "An")
            manager.open_history(path)
            packet = manager.prepare_outgoing_message("b", "Bạn đã xem chưa?")
            self.assertEqual(manager.record_read_receipt("b", ["unknown"]), [])
            self.assertEqual(manager.record_read_receipt("c", [packet["msg_id"]]), [])
            self.assertEqual(manager.record_read_receipt("b", [packet["msg_id"]]), [packet["msg_id"]])
            self.assertEqual(manager.record_read_receipt("b", [packet["msg_id"]]), [])
            manager.close()
            restored = ChatManager("a", "An")
            try:
                restored.open_history(path)
                self.assertEqual(restored.get_history("b")[0]["read_by"], ["b"])
            finally:
                restored.close()


class UXNetworkTests(unittest.TestCase):
    setUp = integration.FileChatIntegrationTests.setUp
    events = staticmethod(integration.FileChatIntegrationTests.events)
    wait_event = integration.FileChatIntegrationTests.wait_event
    write_source = integration.FileChatIntegrationTests.write_source
    download_offers = integration.FileChatIntegrationTests.download_offers

    def test_private_typing_and_explicit_read_ack_do_not_change_unread(self):
        self.a.select_peer(self.b.peer_id)
        wait_until(lambda: self.a.peer_id in self.b.connected_peer_ids())
        self.assertTrue(self.a._sessions[self.b.peer_id].ux_enabled)
        self.a.send_chat("Chỉ đã gửi TCP")
        wait_until(lambda: bool(self.b.chat_manager.get_history(self.a.peer_id)))
        outgoing = next(row for row in self.a.chat_manager.get_history(self.b.peer_id) if row["kind"] == "text")
        self.assertNotIn("read_by", outgoing)
        self.b.publish_activity(("peer", self.a.peer_id), True, [])
        self.wait_event(self.a, "TYPING")
        self.assertEqual(self.b.chat_manager.get_unread_count(self.a.peer_id), 1)
        self.b.publish_activity(("peer", self.a.peer_id), False, [outgoing["msg_id"]])
        self.wait_event(self.a, "MESSAGE_READ")
        self.assertEqual(self.a.chat_manager.get_history(self.b.peer_id)[0]["read_by"], [self.b.peer_id])
        self.b.publish_activity(("peer", self.a.peer_id), False, [outgoing["msg_id"]])
        self.assertEqual(sum(e["event"] == "MESSAGE_READ" for e in self.events(self.a)), 1)

    def test_group_typing_and_receipts_remain_per_member_in_full_mesh(self):
        group = self.a.create_group("UX", [self.b.peer_id, self.c.peer_id])
        wait_until(lambda: all(len(node.group_manager.get_room(group).links) == 2 for node in self.nodes))
        self.a.send_group_chat("Cả nhóm xem tin này")
        room = self.a.group_manager.get_room(group)
        msg_id = next(row["msg_id"] for row in room.snapshot()["history"] if row.get("content") == "Cả nhóm xem tin này")
        wait_until(lambda: any(row.get("msg_id") == msg_id for row in self.b.get_group_history(group)[1]))
        self.b.publish_activity(("group", group), True, [msg_id])
        self.wait_event(self.a, "TYPING")
        self.wait_event(self.a, "MESSAGE_READ")
        record = next(row for row in room.snapshot()["history"] if row.get("msg_id") == msg_id)
        self.assertEqual(record["read_by"], [self.b.peer_id])
        self.assertNotIn(self.c.peer_id, record["read_by"])
        before = self.b.get_group_unread_count(group)
        self.b.publish_activity(("group", group), False, [msg_id])
        self.assertEqual(self.b.get_group_unread_count(group), before)

    def test_retry_resumes_received_bytes_and_checks_sha256(self):
        self.a.select_peer(self.b.peer_id)
        payload = b"resume-file" * (FILE_CHUNK_SIZE // 2)
        source = self.write_source("resume", payload)
        server = self.a.file_manager.server

        def interrupted(conn, _address):
            with conn:
                request = recv_frame(conn)
                entry = server._shared_files[request["transfer_id"]]
                meta = entry["metadata"]
                server._send_json(conn, {"status": "OK", "offset": 0, "file_size": len(payload), "sha256": meta.sha256})
                conn.sendall(payload[:FILE_CHUNK_SIZE])

        with patch.object(server, "_handle_client", side_effect=interrupted):
            self.a.share_file(source).join(5)
            self.download_offers(self.b)
            self.wait_event(self.b, "FILE_ERROR")
        partial = next(Path(self.b.file_manager.downloads_dir).glob("*.part"))
        received = partial.stat().st_size
        self.assertGreater(received, 0)
        meta = next(e["metadata"] for e in self.events(self.b) if e["event"] == "FILE_ERROR")
        offsets = []
        original = server._recv_exact
        def capture(conn, count):
            data = original(conn, count)
            if count > 4:
                offsets.append(json.loads(data)["offset"])
            return data
        with patch.object(server, "_recv_exact", side_effect=capture):
            self.b.download_file(meta, "An", retry=True)
            self.b.download_file(meta, "An", retry=True)
            self.wait_event(self.b, "FILE_COMPLETE")
        result = next(e for e in self.events(self.b) if e["event"] == "FILE_COMPLETE")
        self.assertEqual(Path(result["path"]).read_bytes(), payload)
        self.assertEqual(offsets, [received])
        self.assertFalse(partial.exists())
        self.assertEqual(sum(e["event"] == "FILE_RECEIVED" for e in self.events(self.b)), 2)

    def test_corrupt_partial_is_deleted_then_fresh_retry_succeeds(self):
        payload = b"correct" * 10000
        source = self.write_source("corrupt-resume", payload)
        message = self.a.file_manager.prepare_file_announcement(source, sender_ip="127.0.0.1")
        meta = message["file_metadata"]
        server = self.a.file_manager.server
        target = self.b.file_manager.downloads_dir
        def interrupted(conn, _address):
            with conn:
                recv_frame(conn)
                server._send_json(conn, {"status": "OK", "offset": 0})
                conn.sendall(b"incorrect-prefix")
        with patch.object(server, "_handle_client", side_effect=interrupted):
            with self.assertRaises(FileTransferError):
                FileDownloader.download_sync(meta, target, resume=True)
        with self.assertRaises(FileIntegrityError):
            FileDownloader.download_sync(meta, target, resume=True)
        self.assertEqual(list(Path(target).glob("*.part")), [])
        result = FileDownloader.download_sync(meta, target, resume=True)
        self.assertEqual(Path(result).read_bytes(), payload)

    def test_retry_falls_back_to_full_download_from_legacy_file_server(self):
        payload = b"legacy-server-data" * 5000
        source = self.write_source("legacy-resume", payload)
        meta = self.a.file_manager.prepare_file_announcement(source, sender_ip="127.0.0.1")["file_metadata"]
        server = self.a.file_manager.server
        target = self.b.file_manager.downloads_dir
        requests = []
        def legacy(conn, _address):
            with conn:
                requests.append(recv_frame(conn))
                server._send_json(conn, {"status": "OK"})
                conn.sendall(payload[:100] if len(requests) == 1 else payload)
        with patch.object(server, "_handle_client", side_effect=legacy):
            with self.assertRaises(FileTransferError):
                FileDownloader.download_sync(meta, target, resume=True)
            result = FileDownloader.download_sync(meta, target, resume=True)
        self.assertEqual(requests[1]["offset"], 100)
        self.assertEqual(Path(result).read_bytes(), payload)


if __name__ == "__main__":
    unittest.main()
