from unittest import mock
from django.test import TestCase
from django.utils import timezone
from devops.models import AlertEvent
from .outbox import enqueue, deliver


class DeliveryTests(TestCase):
    def test_channels_do_not_share_attempts(self):
        event = AlertEvent.objects.create(metric='cpu', message='test')
        success = mock.Mock(return_value={'ok': True})
        fail = mock.Mock(side_effect=TimeoutError)
        for _ in range(5):
            deliver(enqueue(event, 'monitor', 1), success)
            row = enqueue(event, 'monitor', 2)
            deliver(row, fail)
            row.refresh_from_db()
            deliver(row, fail)
            row.due = timezone.now()
            row.save(update_fields=['due'])
        self.assertEqual(row.state, 'exhausted')
        self.assertEqual(fail.call_count, 4)
        success.assert_called_once()
