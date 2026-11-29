"""Kiểm thử nhóm ba peer, fan-out và lock trên các kết nối giả lập."""

import threading
import unittest
from unittest.mock import patch

from lan_chat.app import ChatApp
from tests.test_private_chat import socket_pair, wait_until


class GroupChatTests(unittest.TestCase):
    def setUp(self) -> None:
        self.an = ChatApp("An", 6101)
        self.binh = ChatApp("Bình", 6102)
        self.chi = ChatApp("Chi", 6103)
        for owner in (self.an, self.binh, self.chi):
            for peer in (self.an, self.binh, self.chi):
                if owner is not peer:
                    owner.registry.upsert_peer(peer.peer_id, peer.name,
                                               "127.0.0.1", peer.port)

    def tearDown(self) -> None:
        for app in (self.an, self.binh, self.chi):
            app.stop()

    def _connect_group(self, _ip, port):
        left, right = socket_pair()
        left.getpeername = right.getpeername = lambda: ("127.0.0.1", 0)
        target = next(node for node in (self.an, self.binh, self.chi) if node.port == port)
        target._on_connection(right, ("127.0.0.1", 0))
        return left

    def _wait_full_mesh(self, group_id, participants):
        expected = {node.peer_id for node in participants}
        def connected():
            rooms = [node.group_manager.get_room(group_id) for node in participants]
            return all(room and set(room.snapshot()["members"]) == expected
                       for room in rooms)
        wait_until(connected, timeout=4)

    def _create_group(self) -> str:
        with patch("lan_chat.chat.group_chat.connect_to_peer", side_effect=self._connect_group):
            group_id = self.an.create_group("Đồ án", [self.binh.peer_id, self.chi.peer_id])
            self._wait_full_mesh(group_id, (self.an, self.binh, self.chi))
        return group_id

    def test_three_peers_chat_and_leave(self) -> None:
        group_id = self._create_group()
        self.binh.open_group("ĐỒ ÁN")
        self.chi.open_group(group_id)
        self.an.send_group_chat("Chào cả nhóm!")
        wait_until(lambda: len(self.binh.group_manager.get_room(group_id).snapshot()["history"]) == 1
                   and len(self.chi.group_manager.get_room(group_id).snapshot()["history"]) == 1)

        errors = []
        def send(app, text):
            try:
                app.send_group_chat(text)
            except Exception as exc:
                errors.append(exc)
        first = threading.Thread(target=send, args=(self.binh, "Mình làm UDP"))
        second = threading.Thread(target=send, args=(self.chi, "Mình làm giao diện"))
        first.start(); second.start(); first.join(2); second.join(2)
        self.assertEqual(errors, [])
        wait_until(lambda: all(len(app.group_manager.get_room(group_id).snapshot()["history"]) == 3
                               for app in (self.an, self.binh, self.chi)))
        for app in (self.an, self.binh, self.chi):
            history = app.group_manager.get_room(group_id).snapshot()["history"]
            self.assertEqual({item["content"] for item in history},
                             {"Chào cả nhóm!", "Mình làm UDP", "Mình làm giao diện"})

        self.binh.leave_group("đồ án")
        wait_until(lambda: len(self.an.group_manager.get_room(group_id).snapshot()["members"]) == 2
                   and len(self.chi.group_manager.get_room(group_id).snapshot()["members"]) == 2)
        self.an.group_manager.close_group(group_id)
        wait_until(lambda: self.chi.group_manager.get_room(group_id) is None)

    def test_group_name_must_be_unique(self) -> None:
        rooms = [{"group_id": "id-1", "name": "Socket"},
                 {"group_id": "id-2", "name": "Socket"}]
        with patch.object(self.an.group_manager, "list_rooms", return_value=rooms):
            with self.assertRaisesRegex(ValueError, "nhiều phòng cùng tên"):
                self.an.resolve_group_id("Socket")

    def test_group_name_not_found_suggests_list(self) -> None:
        with self.assertRaisesRegex(ValueError, "/group list"):
            self.an.resolve_group_id("Socket")

    def test_group_unread_and_history(self) -> None:
        group_id = self._create_group()
        self.an.send_group_chat("Tin thứ nhất")
        self.an.send_group_chat("Tin thứ hai")
        wait_until(lambda: self.binh.get_group_unread_count(group_id) == 2
                   and self.chi.get_group_unread_count(group_id) == 2)
        self.assertEqual(self.chi.get_group_unread_count(group_id), 2)
        name, history = self.binh.get_group_history("Đồ án")
        self.assertEqual(name, "Đồ án")
        self.assertEqual([message["content"] for message in history],
                         ["Tin thứ nhất", "Tin thứ hai"])
        self.assertEqual(self.binh.get_group_unread_count(group_id), 2)
        self.binh.open_group(group_id)
        self.assertEqual(self.binh.get_group_unread_count(group_id), 0)
        self.assertEqual(self.chi.get_group_unread_count(group_id), 2)
        self.an.send_group_chat("Tin khi Bình đang mở nhóm")
        wait_until(lambda: len(self.binh.get_group_history()[1]) == 3)
        self.assertEqual(self.binh.get_group_unread_count(group_id), 0)
        self.binh.back_group()
        self.an.send_group_chat("Tin sau khi Bình về sảnh")
        wait_until(lambda: self.binh.get_group_unread_count(group_id) == 1)
        self.binh.leave_group(group_id)
        archived_name, archived_history = self.binh.get_group_history(group_id)
        self.assertEqual(archived_name, "Đồ án")
        self.assertEqual(len(archived_history), 4)

    def test_private_chat_survives_group_chat(self) -> None:
        left, right = socket_pair()
        def connect_private(ip, port):
            self.binh._on_connection(right, ("127.0.0.1", self.an.port))
            return left
        with patch("lan_chat.app.connect_to_peer", side_effect=connect_private):
            self.an.select_peer(self.binh.peer_id)
        private_session = self.an._sessions[self.binh.peer_id]
        group_id = self._create_group()
        self.an.send_group_chat("Tin nhóm")
        self.assertIs(self.an._sessions[self.binh.peer_id], private_session)
        self.assertFalse(private_session.closed.is_set())
        self.binh.send_chat("Tin riêng khi An đang xem nhóm")
        wait_until(lambda: self.an.chat_manager.get_unread_count(self.binh.peer_id) == 1)
        self.an.back_group()
        self.assertEqual(self.an.chat_manager.get_unread_count(self.binh.peer_id), 0)
        self.an.send_chat("Tin riêng")
        wait_until(lambda: len(self.binh.chat_manager.get_history(self.an.peer_id)) == 2)
        self.assertEqual(self.binh.chat_manager.get_history(self.an.peer_id)[-1]["content"],
                         "Tin riêng")

    def _invite_chi(self, group_id):
        with patch("lan_chat.chat.group_chat.connect_to_peer", side_effect=self._connect_group):
            self.an.group_manager.invite_peers(group_id, [self.chi.peer_id])
            self._wait_full_mesh(group_id, (self.an, self.binh, self.chi))
            wait_until(lambda: self.chi.group_manager.get_room(group_id).history_synced)
            wait_until(lambda: self.chi.peer_id not in self.an.group_manager.get_room(group_id).pending_invites)

    @staticmethod
    def _events(app):
        with app.ui_queue.mutex:
            return list(app.ui_queue.queue)

    def test_late_join_receives_old_text_and_file_history_without_unread_or_download(self):
        from lan_chat.protocol import build_file_announcement
        self.chi.group_manager.invite_decision = lambda _: "declined"
        group_id = self._create_partial_group()
        self.chi.group_manager.invite_decision = None
        self.an.send_group_chat("Mình bàn bài trước nhé")
        message = build_file_announcement({"transfer_id": "old-file", "sender_id": self.an.peer_id,
                    "group_id": group_id, "file_name": "de-bai.txt", "file_size": 12,
                    "sender_ip": "127.0.0.1", "sender_port": 5001, "sha256": "a" * 64})
        self.an.group_manager.send_file_announcement(message)
        self._invite_chi(group_id)
        self.assertEqual(self.chi.get_group_history(group_id)[1], self.an.get_group_history(group_id)[1])
        self.assertEqual(self.chi.get_group_unread_count(group_id), 0)
        offers = [event for event in self._events(self.chi) if event["event"] == "FILE_OFFER"]
        self.assertEqual(len(offers), 1)
        self.assertTrue(offers[0]["silent"])
        self.assertNotIn("text", offers[0])
        self.assertFalse(any(event["event"] == "FILE_RECEIVED" for event in self._events(self.chi)))
        self.assertEqual(len(self.chi.get_group_history(group_id)[1]), 2)

    def _create_partial_group(self):
        with patch("lan_chat.chat.group_chat.connect_to_peer", side_effect=self._connect_group):
            return self.an.create_group("Học nhóm", [self.binh.peer_id, self.chi.peer_id])

    def test_rejoin_keeps_history_and_catches_up_without_duplicates(self):
        group_id = self._create_group()
        self.an.send_group_chat("Tin trước khi Chi rời")
        wait_until(lambda: len(self.chi.get_group_history(group_id)[1]) == 1)
        self.chi.open_group(group_id)
        self.chi.send_group_chat("Mình ra một lát")
        wait_until(lambda: len(self.an.get_group_history(group_id)[1]) == 2)
        self.chi.leave_group(group_id)
        wait_until(lambda: self.chi.peer_id not in self.an.group_manager.get_room(group_id).members
                   and self.chi.peer_id not in self.binh.group_manager.get_room(group_id).members)
        before = self.chi.get_group_history(group_id)[1]
        self.assertEqual(len(before), 2)
        self.an.send_group_chat("Tin trong lúc Chi vắng mặt")
        self._invite_chi(group_id)
        history = self.chi.get_group_history(group_id)[1]
        self.assertEqual(history, self.an.get_group_history(group_id)[1])
        self.assertEqual(len(history), 3)
        self.assertEqual(len({item["msg_id"] for item in history}), 3)
        self.assertEqual(self.chi.get_group_unread_count(group_id), 0)

    def test_live_messages_during_history_sync_are_kept_once_and_counted_unread(self):
        self.chi.group_manager.invite_decision = lambda _: "declined"
        group_id = self._create_partial_group()
        self.chi.group_manager.invite_decision = None
        self.an.send_group_chat("Tin lịch sử")
        paused, release = threading.Event(), threading.Event()
        original = self.an.group_manager._send_history

        def sync(room, link, history):
            paused.set()
            if not release.wait(2):
                raise TimeoutError("Chờ tin mới trong lúc đồng bộ")
            original(room, link, history)

        with patch("lan_chat.chat.group_chat.connect_to_peer", side_effect=self._connect_group), patch.object(
            self.an.group_manager, "_send_history", side_effect=sync
        ):
            self.an.group_manager.invite_peers(group_id, [self.chi.peer_id])
            try:
                self.assertTrue(paused.wait(2))
                self.an.send_group_chat("Tin trực tiếp 1")
                self.an.send_group_chat("Tin trực tiếp 2")
                wait_until(lambda: self.chi.get_group_unread_count(group_id) == 2)
            finally:
                release.set()
            wait_until(lambda: any(item["content"] == "Tin lịch sử"
                                   for item in self.chi.get_group_history(group_id)[1]))
        history = self.chi.get_group_history(group_id)[1]
        self.assertEqual([item["content"] for item in history],
                         ["Tin lịch sử", "Tin trực tiếp 1", "Tin trực tiếp 2"])
        self.assertEqual(self.chi.get_group_unread_count(group_id), 2)

    def test_join_and_leave_notifications_reach_host_and_other_member_once(self):
        group_id = self._create_group()
        self.chi.leave_group(group_id)
        for app in (self.an, self.binh):
            wait_until(lambda app=app: any(event["event"] == "GROUP_EVENT" and event["action"] == "left"
                       and event["detail"]["peer_id"] == self.chi.peer_id for event in self._events(app)))
            matching = [event for event in self._events(app) if event["event"] == "GROUP_EVENT"
                        and event["action"] == "left" and event["detail"]["peer_id"] == self.chi.peer_id]
            self.assertEqual(len(matching), 1)
        self._invite_chi(group_id)
        wait_until(lambda: any(event["event"] == "GROUP_EVENT" and event["action"] == "joined"
                   and event["detail"]["peer_id"] == self.chi.peer_id for event in self._events(self.binh)))

    def test_creator_leaves_and_survivor_can_invite_and_sync_history(self):
        group_id = self._create_group()
        self.binh.open_group(group_id)
        self.chi.open_group(group_id)
        self.an.leave_group(group_id)
        self._wait_full_mesh(group_id, (self.binh, self.chi))
        self.binh.send_group_chat("Tin sau khi người tạo rời")
        wait_until(lambda: any(row["content"] == "Tin sau khi người tạo rời"
                               for row in self.chi.get_group_history(group_id)[1]))
        with patch("lan_chat.chat.group_chat.connect_to_peer", side_effect=self._connect_group):
            self.binh.group_manager.invite_peers(group_id, [self.an.peer_id])
            self._wait_full_mesh(group_id, (self.an, self.binh, self.chi))
            wait_until(lambda: any(row["content"] == "Tin sau khi người tạo rời"
                                   for row in self.an.get_group_history(group_id)[1]))

    def test_creator_disconnect_keeps_other_links_and_room(self):
        group_id = self._create_group()
        self.binh.open_group(group_id)
        direct = self.binh.group_manager.get_room(group_id).links[self.chi.peer_id]
        self.an.stop()
        self._wait_full_mesh(group_id, (self.binh, self.chi))
        self.assertIs(self.binh.group_manager.get_room(group_id).links[self.chi.peer_id], direct)
        self.binh.send_group_chat("Tin sau khi người tạo tắt")
        wait_until(lambda: any(row["content"] == "Tin sau khi người tạo tắt"
                               for row in self.chi.get_group_history(group_id)[1]))

    def test_reconnects_direct_link_after_temporary_loss(self):
        group_id = self._create_group()
        room = self.binh.group_manager.get_room(group_id)
        old = room.links[self.chi.peer_id]
        with patch("lan_chat.chat.group_chat.connect_to_peer", side_effect=self._connect_group):
            old.close()
            wait_until(lambda: self.chi.peer_id in room.links
                       and room.links[self.chi.peer_id] is not old, timeout=4)
            self._wait_full_mesh(group_id, (self.an, self.binh, self.chi))


if __name__ == "__main__":
    unittest.main()
