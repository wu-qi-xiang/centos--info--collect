import time
from types import SimpleNamespace
from unittest import TestCase
from .collection import collect_hosts


class IsolationTests(TestCase):
    def test_one_slow_one_failed_one_good(self):
        def read(host):
            if host.pk == 0:
                time.sleep(.2)
            if host.pk == 1:
                raise OSError
            return {'cpu': .1}
        hosts = [SimpleNamespace(pk=i) for i in range(3)]
        results = list(collect_hosts(hosts, read, .05))
        self.assertEqual({h.pk: error for h, _, error, _ in results}, {0: 'timeout', 1: 'failed', 2: ''})
