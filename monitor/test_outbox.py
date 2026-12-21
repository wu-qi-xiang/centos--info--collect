from unittest import mock
from django.test import TestCase
from django.utils import timezone
from devops.models import AlertEvent
from .outbox import enqueue, deliver, retry_due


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

    def test_retry_due_includes_external_alertmanager_delivery(self):
        event = AlertEvent.objects.create(metric='cpu', message='unreachable')
        row = enqueue(event, 'external', 7)
        row.due = timezone.now()
        row.save(update_fields=['due'])
        with mock.patch('monitor.outbox.deliver', return_value={'ok': False}) as send:
            retry_due()
        send.assert_called_once_with(mock.ANY)

    def test_resolved_phase_is_not_retried_as_open_phase(self):
        event = AlertEvent.objects.create(metric='cpu', message='recovered', status='resolved')
        open_row = enqueue(event, 'external', 7, phase='open')
        resolved_row = enqueue(event, 'external', 7, phase='resolved')
        for row in (open_row, resolved_row):
            row.due = timezone.now()
            row.save(update_fields=['due'])
        with mock.patch('monitor.outbox.deliver', return_value={'ok': True}) as send:
            retry_due()
        send.assert_called_once_with(mock.ANY)
        self.assertEqual(send.call_args.args[0].phase, 'resolved')
