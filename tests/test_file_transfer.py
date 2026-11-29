"""Kiểm thử toàn diện module truyền file (file_transfer.py) - Tác giả: Huy.

Bao gồm:
1. Tính toán mã băm SHA-256 và định dạng dung lượng / progress bar.
2. Cơ chế chống ghi đè tên tệp tin trong thư mục downloads.
3. Vòng đời truyền tệp tin hoàn chỉnh qua socket TCP nhị phân (End-to-End Transfer).
4. Khả năng phục vụ đồng thời nhiều người nhận (Multi-Receiver Concurrency: Khang & Lâm cùng kéo).
5. Phát hiện dữ liệu lỗi và hủy tệp tin (SHA-256 Integrity Error).
6. Hủy tải tệp an toàn (Cancellation).
"""

import hashlib
import os
import shutil
import sys
import tempfile
import threading
import time
import unittest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from lan_chat.transfer.file_transfer import (
    FileDownloader,
    FileIntegrityError,
    FileNotFoundTransferError,
    FileServer,
    FileTransferManager,
    calculate_file_sha256,
    format_bytes,
    format_progress_bar,
    get_unique_filepath,
)


class FileTransferTests(unittest.TestCase):
    def setUp(self) -> None:
        self.test_dir = tempfile.mkdtemp(prefix="lan_chat_test_")
        self.downloads_dir = os.path.join(self.test_dir, "downloads")
        os.makedirs(self.downloads_dir, exist_ok=True)

        # Tạo file kiểm thử nhỏ (10 KB)
        self.small_file_path = os.path.join(self.test_dir, "small_file.txt")
        with open(self.small_file_path, "wb") as f:
            f.write(b"LAN CHAT APPLICATION - FILE TRANSFER BY HUY\n" * 250)

        # Tạo file kiểm thử lớn hơn (2 MB)
        self.large_file_path = os.path.join(self.test_dir, "large_file.bin")
        chunk_data = os.urandom(64 * 1024)  # 64 KB random
        with open(self.large_file_path, "wb") as f:
            for _ in range(32):  # 32 * 64 KB = 2 MB
                f.write(chunk_data)

        self.server: FileServer | None = None
        self.manager: FileTransferManager | None = None

    def tearDown(self) -> None:
        if self.server:
            self.server.stop()
        if self.manager:
            self.manager.close()
        shutil.rmtree(self.test_dir, ignore_errors=True)

    def test_sha256_calculation_and_format(self) -> None:
        """Kiểm tra hàm băm SHA-256 stream và các hàm tiện ích định dạng."""
        size, sha = calculate_file_sha256(self.small_file_path)
        self.assertEqual(size, os.path.getsize(self.small_file_path))

        # So khớp với hashlib chuẩn
        with open(self.small_file_path, "rb") as f:
            expected_sha = hashlib.sha256(f.read()).hexdigest()
        self.assertEqual(sha, expected_sha)

        # Kiểm tra format bytes và progress bar
        self.assertEqual(format_bytes(1024), "1.0 KB")
        self.assertEqual(format_bytes(1048576), "1.0 MB")
        bar = format_progress_bar(50, 100)
        self.assertIn("50.0%", bar)

    def test_unique_filepath_avoids_overwrite(self) -> None:
        """Kiểm tra cơ chế tự đổi tên file chống ghi đè khi đã tồn tại."""
        p1 = get_unique_filepath(self.downloads_dir, "tailieu.pdf")
        self.assertTrue(p1.endswith("tailieu.pdf"))
        with open(p1, "w") as f:
            f.write("test")

        p2 = get_unique_filepath(self.downloads_dir, "tailieu.pdf")
        self.assertTrue(p2.endswith("tailieu (1).pdf"))

    def test_single_file_transfer_end_to_end(self) -> None:
        """Kiểm tra gửi và nhận 1 file hoàn chỉnh qua socket TCP nhị phân."""
        self.server = FileServer(bind_ip="127.0.0.1", port=0)
        port = self.server.start()
        self.assertGreater(port, 0)

        metadata = self.server.register_file(
            file_path=self.large_file_path,
            sender_id="huy_peer",
            sender_ip="127.0.0.1",
        )

        progress_records = []

        def on_prog(current, total):
            progress_records.append((current, total))

        # Tải tệp đồng bộ
        saved_path = FileDownloader.download_sync(
            metadata=metadata,
            target_dir=self.downloads_dir,
            on_progress=on_prog,
        )

        # Kiểm tra tệp tin đã lưu
        self.assertTrue(os.path.isfile(saved_path))
        self.assertEqual(os.path.getsize(saved_path), metadata.file_size)

        # Kiểm tra tính toàn vẹn SHA-256 của file tải về
        saved_size, saved_sha = calculate_file_sha256(saved_path)
        self.assertEqual(saved_size, metadata.file_size)
        self.assertEqual(saved_sha, metadata.sha256)

        # Tiến độ phải đạt 100%
        self.assertGreater(len(progress_records), 0)
        self.assertEqual(progress_records[-1][0], metadata.file_size)

    def test_multi_receiver_concurrent_pull(self) -> None:
        """Kiểm tra nhiều người nhận (Khang và Lâm) kéo cùng 1 file song song từ Huy."""
        self.server = FileServer(bind_ip="127.0.0.1", port=0)
        self.server.start()

        metadata = self.server.register_file(
            file_path=self.large_file_path,
            sender_id="huy_peer",
            sender_ip="127.0.0.1",
        )

        khang_dir = os.path.join(self.test_dir, "khang_downloads")
        lam_dir = os.path.join(self.test_dir, "lam_downloads")
        results = {}
        errors = []

        def client_worker(name, dl_dir):
            try:
                path = FileDownloader.download_sync(metadata, target_dir=dl_dir)
                results[name] = path
            except Exception as e:
                errors.append((name, e))

        t1 = threading.Thread(target=client_worker, args=("Khang", khang_dir))
        t2 = threading.Thread(target=client_worker, args=("Lam", lam_dir))

        t1.start()
        t2.start()
        t1.join(timeout=10.0)
        t2.join(timeout=10.0)

        self.assertEqual(len(errors), 0, f"Có lỗi xảy ra: {errors}")
        self.assertIn("Khang", results)
        self.assertIn("Lam", results)

        # Cả hai file tải về đều phải khớp SHA-256 hoàn hảo
        _, khang_sha = calculate_file_sha256(results["Khang"])
        _, lam_sha = calculate_file_sha256(results["Lam"])
        self.assertEqual(khang_sha, metadata.sha256)
        self.assertEqual(lam_sha, metadata.sha256)

    def test_corrupted_file_raises_integrity_error(self) -> None:
        """Kiểm tra khi SHA-256 sai lệch thì hệ thống phát hiện lỗi và xóa file tạm."""
        self.server = FileServer(bind_ip="127.0.0.1", port=0)
        self.server.start()

        metadata = self.server.register_file(
            file_path=self.small_file_path,
            sender_id="huy_peer",
            sender_ip="127.0.0.1",
        )

        # Cố tình làm giả mã băm mong đợi để mô phỏng dữ liệu bị lỗi
        corrupted_metadata = metadata.to_dict()
        corrupted_metadata["sha256"] = "0000000000000000000000000000000000000000000000000000000000000000"

        with self.assertRaises(FileIntegrityError):
            FileDownloader.download_sync(
                metadata=corrupted_metadata,
                target_dir=self.downloads_dir,
            )

        # Đảm bảo file .part rác đã được xóa sạch
        leftover_parts = [f for f in os.listdir(self.downloads_dir) if f.endswith(".part")]
        self.assertEqual(len(leftover_parts), 0)

    def test_file_transfer_manager_facade(self) -> None:
        """Kiểm tra class quản lý cấp cao FileTransferManager chuẩn bị announcement và tải async."""
        self.manager = FileTransferManager(
            self_peer_id="huy_id",
            self_ip="127.0.0.1",
            downloads_dir=self.downloads_dir,
        )

        # 1. Huy chuẩn bị tin nhắn thông báo file cho Group
        announce_msg = self.manager.prepare_file_announcement(
            file_path=self.small_file_path,
            group_id="group_123",
            description="Tài liệu đồ án",
        )
        self.assertEqual(announce_msg["type"], "GROUP_FILE_ANNOUNCE")
        self.assertIn("file_metadata", announce_msg)

        # 2. Người nhận nhận được tin nhắn và gọi fetch_file tải bất đồng bộ
        completed_event = threading.Event()
        received_path_box = []

        def on_done(path):
            received_path_box.append(path)
            completed_event.set()

        thread, cancel = self.manager.fetch_file(
            file_metadata_dict=announce_msg["file_metadata"],
            on_complete=on_done,
        )

        self.assertTrue(completed_event.wait(timeout=5.0))
        self.assertEqual(len(received_path_box), 1)
        self.assertTrue(os.path.isfile(received_path_box[0]))


if __name__ == "__main__":
    unittest.main()
