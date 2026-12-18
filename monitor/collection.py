import threading
import time
from queue import Queue, Empty
from itertools import islice


slots = threading.BoundedSemaphore(8)


def collect_hosts(hosts, collect, timeout=20):
    def run(host, queue):
        try:
            usage = collect(host)
        except Exception:
            usage = None
        finally:
            slots.release()
        queue.put((host.pk, time.monotonic(), usage))

    hosts = iter(hosts)
    while batch := list(islice(hosts, 8)):
        pending, queue = {}, Queue()
        for host in batch:
            if not slots.acquire(False):
                yield host, None, 'capacity', 0
                continue
            pending[host.pk] = host, time.monotonic()
            threading.Thread(target=run, args=(host, queue), daemon=True).start()
        while pending:
            key = next(iter(pending))
            deadline = pending[key][1] + timeout
            try:
                key, end, usage = queue.get(timeout=max(0, deadline - time.monotonic()))
            except Empty:
                end, usage = deadline, None
            if key not in pending:
                continue
            host, start = pending.pop(key)
            if end >= start + timeout:
                yield host, None, 'timeout', end - start
            else:
                yield host, usage, '' if usage else 'failed', end - start
