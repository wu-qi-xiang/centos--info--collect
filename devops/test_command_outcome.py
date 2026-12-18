from unittest import mock
from django.test import TestCase, override_settings
from RemoteLinux.models import NewLinux
from RemoteLinux.test_command_result import stream
from .models import BatchTask, BackgroundJob
from .services import process_background_job


@override_settings(DEVOPS_TASK_RETRY_COUNT=2)
class OutcomeTests(TestCase):
    @mock.patch('devops.services.create_host_ssh_client')
    def test_post_dispatch_failures_are_not_replayed(self, connect):
        host = NewLinux.objects.create(linux_ip='192.0.2.1')
        for outcome, kind in [(TimeoutError(), 'timeout'), (EOFError(), 'unknown'),
                              ((None, stream(code=3), None), 'nonzero_exit')]:
            task = BatchTask.objects.create(command='uptime')
            task.hosts.add(host)
            job = BackgroundJob.objects.create(job_type='batch_task', target_id=task.pk, status='running')
            client = connect.return_value
            client.exec_command.reset_mock()
            client.exec_command.side_effect = [outcome]
            self.assertFalse(process_background_job(job))
            self.assertEqual(task.results.get().command_execution.failure_kind, kind)
            client.exec_command.assert_called_once()
