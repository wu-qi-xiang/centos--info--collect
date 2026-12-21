import time


def read_result(channel, limit, deadline):
    """Drain both windows even after truncation; -1 means no exit status."""
    buffers = [bytearray(), bytearray()]
    while True:
        if time.monotonic() >= deadline:
            try:
                channel.close()
            except Exception:
                pass
            raise TimeoutError
        progress = False
        for buf, ready, recv in zip(buffers, (channel.recv_ready, channel.recv_stderr_ready),
                                    (channel.recv, channel.recv_stderr)):
            if ready():
                buf.extend(recv(32768)[:max(0, limit + 1 - len(buf))])
                progress = True
        if not progress:
            if channel.exit_status_ready():
                if channel.recv_ready() or channel.recv_stderr_ready():
                    continue
                code = channel.recv_exit_status()
                break
            time.sleep(.01)

    def text(buf):
        suffix = '\n[输出已截断，最多保留 %s 字节]' % limit if len(buf) > limit else ''
        return buf[:limit].decode(errors='replace') + suffix

    return code if type(code) is int and code >= 0 else None, text(buffers[0]), text(buffers[1])
