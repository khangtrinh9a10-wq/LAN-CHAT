"""Kiểm thử framing, xác minh peer và truyền lịch sử dài qua TCP thật."""

import json
import socket
import time
import unittest
from unittest.mock import patch

from lan_chat.config import MAX_FRAME_SIZE
from lan_chat.chat.group_chat import GroupChatManager, GroupLink, GroupRoom
from lan_chat.network.peer_registry import PeerRegistry
from lan_chat.protocol import (TYPE_GROUP_CHAT, TYPE_GROUP_HISTORY, build_group_history_chunks,
                      build_group_message, validate_group_history, validate_tcp_message)
from tests.test_private_chat import wait_until


class GroupHistoryTests(unittest.TestCase):
    def history(self, count=1, length=20):
        start = time.time()
        return [{"type": TYPE_GROUP_CHAT, "group_id": "room", "sender_id": "host",
                 "msg_id": f"message-{i}", "content": "x" * length, "timestamp": start + i}
                for i in range(count)]

    def test_chunks_fit_frames_and_reassemble_unicode_and_long_messages(self):
        history = self.history(2, MAX_FRAME_SIZE // 2)
        history[0]["content"] = 'Tiếng Việt: "Chào bạn"\n' * 50000
        frames = list(build_group_history_chunks("room", "host", history))
        self.assertGreater(len(frames), 64)
        for sequence, frame in enumerate(frames):
            self.assertEqual(validate_tcp_message(frame)["sequence"], sequence)
            self.assertLessEqual(len(json.dumps(frame, ensure_ascii=False).encode()), MAX_FRAME_SIZE)
            self.assertEqual(frame["final"], sequence == len(frames) - 1)
        self.assertEqual(json.loads("".join(frame["data"] for frame in frames)), history)

    def test_history_validation_rejects_bad_records_and_control_fields(self):
        for field, value in (("timestamp", float("nan")), ("timestamp", True), ("timestamp", 10 ** 400),
                             ("sender_id", ""), ("group_id", "other"), ("msg_id", None)):
            history = self.history()
            history[0][field] = value
            with self.subTest(field=field), self.assertRaises(ValueError):
                validate_group_history(history, "room")
        for fields in ({"sequence": True}, {"final": 1}, {"data": ""}):
            frame = next(build_group_history_chunks("room", "host", []))
            frame.update(fields)
            with self.assertRaises(ValueError):
                validate_tcp_message(frame)

    def test_file_metadata_validation_and_legacy_history(self):
        from lan_chat.protocol import TYPE_GROUP_FILE_ANNOUNCE
        from tests.test_file_chat_integration import metadata
        meta = metadata("host", group_id="room")
        record = {"type": TYPE_GROUP_FILE_ANNOUNCE, "group_id": "room", "sender_id": "host",
                  "transfer_id": meta["transfer_id"], "timestamp": 1, "content": "File",
                  "file_metadata": meta}
        self.assertEqual(validate_group_history([record], "room"), [record])
        legacy = dict(record)
        legacy.pop("file_metadata")
        self.assertEqual(validate_group_history([legacy], "room"), [legacy])
        for field, value in (("transfer_id", "other"), ("sender_id", "other"),
                             ("group_id", "other"), ("file_name", "../unsafe.txt")):
            with self.subTest(field=field), self.assertRaises(ValueError):
                validate_group_history([dict(record, file_metadata=dict(meta, **{field: value}))], "room")

    def test_history_merge_enriches_legacy_without_replacing_live_endpoint(self):
        from lan_chat.protocol import TYPE_GROUP_FILE_ANNOUNCE
        from tests.test_file_chat_integration import metadata
        manager = GroupChatManager("member", PeerRegistry(), lambda *args: None)
        room = GroupRoom("room", "Group", "host", "member")
        record = {"type": TYPE_GROUP_FILE_ANNOUNCE, "group_id": "room", "sender_id": "host",
                  "transfer_id": "sample", "timestamp": 1, "content": "File"}
        room.history = [record]
        old = dict(record, file_metadata=metadata("host", port=1111, group_id="room"))
        manager._merge_history(room, [old])
        self.assertEqual(len(room.history), 1)
        live = dict(old, file_metadata=metadata("host", port=2222, group_id="room"))
        manager._record(room, live)
        manager._merge_history(room, [old])
        self.assertEqual(room.history[0]["file_metadata"]["sender_port"], 2222)

    def test_history_identity_and_commits_after_a_valid_final_chunk(self):
        manager = GroupChatManager("member", PeerRegistry(), lambda *args: None)
        room = GroupRoom("room", "Nhóm", "host", "member")
        room.history = self.history()
        original = [dict(item) for item in room.history]
        frame = build_group_message(TYPE_GROUP_HISTORY, "room", "host", sequence=0,
                                    data="[", final=False)
        with self.assertRaises(ValueError):
            manager._receive_history(room, GroupLink("other", None), frame)
        link = GroupLink("host", None)
        room.links["host"] = link
        manager._receive_history(room, link, frame)
        self.assertEqual(room.history, original)
        with self.assertRaises(ValueError):
            manager._receive_history(room, link, frame)
        invalid = dict(frame, sequence=1, data="bad-json]", final=True)
        with self.assertRaises(ValueError):
            manager._receive_history(room, link, invalid)
        self.assertEqual(room.history, original)
        self.assertFalse(room.history_synced)

    def test_large_snapshot_does_not_overflow_small_transmit_queue(self):
        host = GroupChatManager("host", PeerRegistry(), lambda *args: None)
        member = GroupChatManager("member", PeerRegistry(), lambda *args: None)
        self.addCleanup(member.stop)
        self.addCleanup(host.stop)
        left, right = socket.socketpair()
        sending, receiving = GroupLink("member", left), GroupLink("host", right)
        host_room = GroupRoom("room", "Nhóm", "host", "host")
        member_room = GroupRoom("room", "Nhóm", "host", "member")
        host._rooms["room"], member._rooms["room"] = host_room, member_room
        host_room.links["member"], member_room.links["host"] = sending, receiving
        history = self.history(100, 25000)
        with patch("lan_chat.network.tcp_transport.TX_QUEUE_LIMIT", 2):
            host._attach_io(host_room, sending)
            member._attach_io(member_room, receiving)
            host._start_receiver(host_room, sending)
            member._start_receiver(member_room, receiving)
            host._send_history(host_room, sending, history)
            wait_until(lambda: member_room.history_synced)
        self.assertEqual(member_room.snapshot()["history"], history)
        self.assertFalse(sending.closed.is_set())


if __name__ == "__main__":
    unittest.main()
