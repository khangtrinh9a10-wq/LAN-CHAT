"""Gửi các xác nhận đã xem có chống lặp trên từng link TCP."""

from lan_chat.protocol import build_activity_message


def announce_read(link, enqueue, self_id, msg_ids, *, group_id=None):
    """Cả hai: xếp ACK đã xem và cho phép thử lại nếu TCPWriter gửi lỗi."""
    if not link.ux_enabled or link.closed.is_set():
        return
    with link.activity_lock:
        pending = [key for key in dict.fromkeys(msg_ids) if key not in link.read_announced][:100]
        if not pending:
            return
        link.read_announced.update(pending)

    def finished(reason):
        if reason is not None:
            with link.activity_lock:
                link.read_announced.difference_update(pending)

    try:
        enqueue(build_activity_message(self_id, msg_ids=pending, group_id=group_id), result=finished)
    except OSError as exc:
        finished(str(exc))
