from unittest import mock
from django.test import TestCase
from devops.models import AlertEvent, MetricSample
from RemoteLinux.models import NewLinux
from .crontab import monitor_send_email
from .models import AlertmanagerConfig, AlertNotificationConfig, Monitor
from .services import push_alertmanager_firing_alerts


class ReliabilityTests(TestCase):
    @mock.patch('monitor.services.ALERTMANAGER_POLL_MAX_ALERTS', 1)
    @mock.patch('monitor.services.send_alert_notification', return_value={'ok': True})
    def test_priority_duplicate_and_resolution_before_budget(self, send):
        source = AlertmanagerConfig.objects.create(name='test')
        AlertNotificationConfig.objects.create(alertmanager=source, enabled=True, provider='feishu',
                                               webhook_url='https://example.invalid')
        low = dict(status='firing', fingerprint='low', labels={'severity': 'info', 'alertname': 'low'})
        high = dict(status='firing', fingerprint='high', labels={'severity': 'critical', 'alertname': 'high'})
        first = push_alertmanager_firing_alerts(source, [low, low, high], True)
        self.assertEqual(first['backlog'], 1)
        self.assertIn('high', send.call_args.args[1])
        second = push_alertmanager_firing_alerts(source, [high, low], True)
        self.assertEqual(second['pushed'], 1)
        push_alertmanager_firing_alerts(source, [dict(high, status='resolved'), low], True)
        self.assertEqual(AlertEvent.objects.get(metric='high').status, 'resolved')
        self.assertEqual(send.call_count, 2)

    @mock.patch('monitor.crontab._collect', return_value=dict(cpu=.3, memory=.5, disk=.2))
    def test_samples_without_valid_settings(self, collect):
        NewLinux.objects.create(linux_ip='192.0.2.1')
        monitor_send_email()
        Monitor.objects.create(monitor_cpu='nan', monitor_disk='80%')
        monitor_send_email()
        self.assertEqual(MetricSample.objects.count(), 6)
