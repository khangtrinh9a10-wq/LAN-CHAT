"""Kiểm thử file và chat qua TCP localhost, với registry được nạp sẵn."""

from collections import Counter
from importlib.util import find_spec
from pathlib import Path
import queue
import tempfile
import threading
import unittest
from unittest.mock import patch

from app import ChatApp, _consume_ui_events, _run_console
from file_transfer import FILE_CHUNK_SIZE, FileDownloader
from protocol import (TYPE_CHAT, TYPE_FILE_ANNOUNCE, TYPE_GROUP_CHAT,
                      TYPE_GROUP_FILE_ANNOUNCE, build_file_announcement,
                      send_frame, validate_tcp_message)
from tcp_transport import create_tcp_listener
from test_private_chat import wait_until


def metadata(sender_id, port=5001, group_id=None):
    return {"transfer_id": "sample", "sender_id": sender_id, "group_id": group_id,
            "file_name": "tài liệu.txt", "file_size": 10, "sender_ip": "127.0.0.1",
            "sender_port": port, "sha256": "a" * 64}


class FileProtocolTests(unittest.TestCase):
    def test_validates_scope_types_and_destination(self):
        for group_id, expected in ((None, TYPE_FILE_ANNOUNCE), ("room", TYPE_GROUP_FILE_ANNOUNCE)):
            message = build_file_announcement(metadata("peer", group_id=group_id))
            self.assertEqual(validate_tcp_message(message)["type"], expected)
            self.assertNotIn("content", message)
            for key, value in (("file_name", "../unsafe.txt"), ("file_name", "C:unsafe.txt"),
                               ("file_name", "NUL.txt"), ("sender_port", True),
                               ("file_size", -1), ("sender_ip", "0.0.0.0"),
                               ("sha256", "short"), ("transfer_id", "bad/id"),
                               ("sender_id", "other"), ("group_id", "other")):
                with self.subTest(group=group_id, field=key, value=value), self.assertRaises(ValueError):
                    validate_tcp_message(dict(message, file_metadata=dict(message["file_metadata"], **{key: value})))

    def test_text_frames_reject_file_metadata(self):
        message = {"sender_id": "peer", "content": "chat", "file_metadata": metadata("peer")}
        for candidate in (dict(message, type=TYPE_CHAT),
                          dict(message, type=TYPE_GROUP_CHAT, group_id="room", msg_id="text")):
            with self.assertRaises(ValueError):
                validate_tcp_message(candidate)

    def test_cli_routes_paths_with_spaces_and_windows_separators(self):
        with patch("app.ChatApp") as chat_app:
            app = chat_app.return_value
            lines = iter(['/sendfile "C:\\My Files\\a.txt"',
                          '/group sendfile C:\\My Files\\b.txt', "/quit"])
            _run_console(app, lambda _: next(lines))
            calls = app.share_file.call_args_list
            self.assertEqual(calls[0].args, ("C:\\My Files\\a.txt",))
            self.assertEqual(calls[1].args, ("C:\\My Files\\b.txt",))
            self.assertTrue(calls[1].kwargs["group"])

    @unittest.skipUnless(find_spec("prompt_toolkit"), "Cài requirements.txt để kiểm thử prompt")
    def test_file_progress_keeps_unsent_prompt_text(self):
        from prompt_toolkit import PromptSession
        from prompt_toolkit.application import create_app_session
        from prompt_toolkit.input import create_pipe_input
        from prompt_toolkit.output import DummyOutput
        from prompt_toolkit.patch_stdout import patch_stdout

        printed = threading.Event()
        typed = threading.Event()
        events = queue.Queue()

        class Output(DummyOutput):
            def write(self, data):
                if "[FILE] 50%" in data:
                    printed.set()

        with create_pipe_input() as pipe, create_app_session(input=pipe, output=Output()), patch_stdout():
            session = PromptSession()
            session.default_buffer.on_text_changed += (
                lambda buffer: typed.set() if buffer.text == "dang " else None
            )
            consumer = threading.Thread(target=_consume_ui_events, args=(events,), daemon=True)
            consumer.start()

            def type_and_notify():
                pipe.send_text("dang ")
                if typed.wait(3):
                    events.put({"event": "FILE_PROGRESS", "text": "[FILE] 50%"})
                    printed.wait(3)
                pipe.send_text("go\r")

            sender = threading.Thread(target=type_and_notify, daemon=True)
            sender.start()
            try:
                self.assertEqual(session.prompt("> "), "dang go")
                self.assertTrue(printed.is_set())
            finally:
                sender.join(4)
                events.put(None)
                consumer.join(4)


class FileChatIntegrationTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.nodes = [ChatApp(name, downloads_dir=str(self.root / name))
                      for name in ("an", "binh", "chi")]
        self.a, self.b, self.c = self.nodes
        for node in self.nodes:
            self.addCleanup(node.stop)
            with patch.object(node.discovery, "start"), patch(
                "app.create_tcp_listener", side_effect=lambda _: create_tcp_listener(0, "127.0.0.1")
            ):
                node.start()
        for node in self.nodes:
            for other in self.nodes:
                if node is not other:
                    node.registry.upsert_peer(other.peer_id, other.name, "127.0.0.1",
                                              other._listener.getsockname()[1])

    @staticmethod
    def events(node):
        with node.ui_queue.mutex:
            return list(node.ui_queue.queue)

    def wait_event(self, node, kind, count=1):
        wait_until(lambda: sum(item["event"] == kind for item in self.events(node)) >= count,
                   timeout=6)

    def write_source(self, directory, content):
        folder = self.root / directory
        folder.mkdir()
        path = folder / "tài liệu.txt"
        path.write_bytes(content)
        return str(path)

    def test_private_and_group_keep_chatting_during_two_downloads(self):
        private = b"private" * (FILE_CHUNK_SIZE // 2)
        group = b"group" * (FILE_CHUNK_SIZE // 2)
        private_path = self.write_source("private", private)
        group_path = self.write_source("group", group)
        self.b.select_peer(self.c.peer_id)
        group_id = self.a.create_group("Đồ án", [self.b.peer_id, self.c.peer_id])
        wait_until(lambda: all(room and len(room.snapshot()["members"]) == 3
                               for room in (node.group_manager.get_room(group_id) for node in self.nodes)))

        waiting = threading.Barrier(3, timeout=6)
        release = threading.Event()
        original_download = FileDownloader.download_sync

        def download_with_pause(meta, *, target_dir, on_progress, cancel_event, resume=False):
            def progress(current, total):
                if current == total:
                    on_progress(current, total)
                    if target_dir == self.c.file_manager.downloads_dir:
                        waiting.wait()
                        if not release.wait(6):
                            raise TimeoutError("Hết thời gian chờ kiểm thử chat")
                else:
                    on_progress(current, total)
            return original_download(meta, target_dir, progress, cancel_event, resume=resume)

        with patch.object(FileDownloader, "download_sync", side_effect=download_with_pause):
            first = self.b.share_file(private_path)
            self.b.open_group(group_id)
            second = self.b.share_file(group_path, group=True)
            try:
                waiting.wait()
                self.a.send_group_chat("Tin nhóm trong lúc tải")
                self.b.select_peer(self.c.peer_id)
                self.b.send_chat("Tin riêng trong lúc tải")
                wait_until(lambda: any(m["content"] == "Tin riêng trong lúc tải"
                                       for m in self.c.chat_manager.get_history(self.b.peer_id)))
                wait_until(lambda: any(m["content"] == "Tin nhóm trong lúc tải"
                                       for m in self.c.get_group_history(group_id)[1]))
                self.assertFalse(any(item["event"] == "FILE_COMPLETE" for item in self.events(self.c)))
            finally:
                release.set()
            first.join(5)
            second.join(5)
            self.wait_event(self.c, "FILE_COMPLETE", 2)
            self.wait_event(self.a, "FILE_COMPLETE")

        files = Path(self.c.file_manager.downloads_dir).glob("*")
        self.assertEqual(Counter(path.read_bytes() for path in files), Counter((private, group)))
        self.assertEqual(Path(self.a.file_manager.downloads_dir, "tài liệu.txt").read_bytes(), group)
        self.assertEqual(self.a.file_manager.server.actual_port, 0)
        self.assertEqual(self.c.get_group_unread_count(group_id), 2)
        self.assertEqual(self.c.chat_manager.get_unread_count(self.b.peer_id), 2)
        for history in (self.c.get_group_history(group_id)[1],
                        self.c.chat_manager.get_history(self.b.peer_id)):
            records = [record for record in history if "transfer_id" in record]
            self.assertEqual(len(records), 1)
            self.assertIn("Đã tải", self.c.chat_manager.history_content(records[0]))
        self.wait_event(self.c, "FILE_PROGRESS", 2)
        self.wait_event(self.b, "FILE_SHARED", 2)
        self.assertFalse(any(item["event"] == "FILE_ERROR" for item in self.events(self.c)))

    def test_failed_announcement_send_closes_session_and_releases_registration(self):
        self.a.select_peer(self.b.peer_id)
        session = self.a._sessions[self.b.peer_id]
        source = self.write_source("source", b"TCP write")
        with patch.object(session, "send", side_effect=OSError("TCP reset")):
            self.a.share_file(source).join(5)
            self.wait_event(self.a, "FILE_ERROR")
        self.assertTrue(session.closed.is_set())
        self.assertEqual(self.a.file_manager.server._shared_files, {})
        self.assertFalse(any(m.get("kind") == "file"
                             for m in self.a.chat_manager.get_history(self.b.peer_id)))

    def test_private_receiver_rejects_group_file_frame(self):
        self.a.select_peer(self.b.peer_id)
        session = self.a._sessions[self.b.peer_id]
        message = build_file_announcement(metadata(self.a.peer_id, group_id="other"))
        send_frame(session.conn, message)
        wait_until(session.closed.is_set)
        self.assertFalse(any(item["event"] == "FILE_RECEIVED" for item in self.events(self.b)))

    def test_missing_transfer_reports_error_and_chat_survives(self):
        self.a.select_peer(self.b.peer_id)
        port = self.a.file_manager.ensure_server_running()
        message = build_file_announcement(metadata(self.a.peer_id, port))
        session = self.a._sessions[self.b.peer_id]
        session.send(message)
        session.send(message)
        self.wait_event(self.b, "FILE_ERROR")
        self.a.send_chat("Chat còn hoạt động")
        wait_until(lambda: any(record["content"] == "Chat còn hoạt động"
                               for record in self.b.chat_manager.get_history(self.a.peer_id)))
        self.assertEqual(sum(event["event"] == "FILE_RECEIVED" for event in self.events(self.b)), 1)
        self.assertIn("Tải lỗi", self.b.chat_manager.history_content(
            self.b.chat_manager.get_history(self.a.peer_id)[0]))
        self.assertEqual(list(Path(self.b.file_manager.downloads_dir).glob("*")), [])
        self.assertFalse(session.closed.is_set())

    def test_stop_interrupts_an_active_download_socket(self):
        self.a.select_peer(self.b.peer_id)
        server = self.a.file_manager.server
        started = threading.Event()
        release = threading.Event()

        def stall(conn, _address):
            with conn:
                conn.settimeout(4)
                conn.recv(4096)
                server._send_json(conn, {"status": "OK"})
                conn.sendall(b"first")
                started.set()
                release.wait(5)

        try:
            with patch.object(server, "_handle_client", side_effect=stall):
                source = self.write_source("stalled", b"x" * 10)
                self.a.share_file(source).join(5)
                self.assertTrue(started.wait(5))
                self.wait_event(self.b, "FILE_PROGRESS")
                self.b.stop()
                self.assertEqual(self.b.file_manager._active_downloads, {})
                self.assertEqual(list(Path(self.b.file_manager.downloads_dir).glob("*")), [])
        finally:
            release.set()


if __name__ == "__main__":
    unittest.main()
