from django.test import TestCase
from django.utils import timezone

from RemoteLinux.models import NewLinux, User
from .models import (
    AlertEvent, AuditLog, BatchTask, DevOpsHostScope, DevOpsModulePermission,
    DevOpsRole, HostGroup, MetricSample,
)


class HostDetailApiTests(TestCase):
    def setUp(self):
        self.user = User.objects.create(
            user='host-detail-user', email='host-detail@example.com', password='x', confirm_pwd='x',
        )
        self.host = NewLinux.objects.create(
            linux_name='detail-visible', linux_ip='192.0.2.10', linux_hostname='detail-visible-host',
            linux_port='22', linux_user='ops', linux_passwd='credential-value',
            linux_private_key='credential-private-value', linux_app='gateway',
        )
        self.hidden = NewLinux.objects.create(linux_name='detail-hidden', linux_ip='192.0.2.11')
        group = HostGroup.objects.create(name='detail-visible-group')
        group.hosts.add(self.host)
        scope = DevOpsHostScope.objects.create(user=self.user)
        scope.groups.add(group)
        DevOpsRole.objects.create(user=self.user, role=DevOpsRole.ROLE_VIEWER)
        for module in (DevOpsModulePermission.MODULE_METRIC, DevOpsModulePermission.MODULE_ALERT,
                       DevOpsModulePermission.MODULE_TASK, DevOpsModulePermission.MODULE_AUDIT):
            DevOpsModulePermission.objects.create(user=self.user, module=module, role=DevOpsRole.ROLE_VIEWER)
        session = self.client.session
        session['is_login'] = True
        session['user_id'] = self.user.id
        session['user_name'] = self.user.user
        session.save()

    def test_overview_omits_credentials_and_returns_safe_fields(self):
        response = self.client.get('/devops/api/hosts/%s/detail/?block=overview' % self.host.id)
        self.assertEqual(response.status_code, 200)
        payload = response.json()['data']
        self.assertEqual(payload['name'], self.host.linux_name)
        self.assertNotIn('linux_passwd', payload)
        self.assertNotIn('linux_private_key', payload)
        self.assertNotIn('credential-value', repr(payload).lower())
        self.assertNotIn('credential-private-value', repr(payload).lower())

    def test_blocks_use_real_scoped_data_and_support_empty(self):
        MetricSample.objects.create(
            host=self.host, metric=MetricSample.METRIC_CPU, value=42, collected_at=timezone.now(),
        )
        AlertEvent.objects.create(host=self.host, metric='cpu', message='real alert')
        task = BatchTask.objects.create(name='real task', command='uptime')
        task.hosts.add(self.host)
        AuditLog.objects.create(target_type='NewLinux', target_id=str(self.host.id), action='查看主机')
        self.assertEqual(self.client.get('/devops/api/hosts/%s/detail/?block=metrics' % self.host.id).status_code, 200)
        self.assertEqual(len(self.client.get('/devops/api/hosts/%s/detail/?block=alerts' % self.host.id).json()['results']), 1)
        self.assertEqual(len(self.client.get('/devops/api/hosts/%s/detail/?block=tasks' % self.host.id).json()['results']), 1)
        self.assertEqual(len(self.client.get('/devops/api/hosts/%s/detail/?block=audit' % self.host.id).json()['results']), 1)

    def test_missing_and_hidden_hosts_share_safe_response(self):
        hidden = self.client.get('/devops/api/hosts/%s/detail/?block=overview' % self.hidden.id)
        missing = self.client.get('/devops/api/hosts/999999/detail/?block=overview')
        self.assertEqual(hidden.status_code, 404)
        self.assertEqual(missing.status_code, 404)
        self.assertEqual(hidden.json()['code'], missing.json()['code'])
        self.assertEqual(hidden.json()['message'], missing.json()['message'])

    def test_detail_page_and_search_use_detail_route(self):
        page = self.client.get('/devops/hosts/%s/' % self.host.id)
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, 'host-detail-vue.js')
        search = self.client.get('/devops/api/search/?q=detail-visible')
        self.assertEqual(search.status_code, 200)
        self.assertEqual(search.json()['results']['hosts'][0]['href'], '/devops/hosts/%s/' % self.host.id)
