import json
from unittest import mock

from django.test import RequestFactory, TestCase
from RemoteLinux.models import NewLinux, User
from devops.models import AlertEvent, ApprovalRequest, CommandExecution, DevOpsRole, RunbookTemplate
from .models import AiopsIntegration, KnowledgeDocument, KnowledgeRepository
from .knowledge_service import recommend, submit_recommendation, visible_documents


class KnowledgeWorkflowTests(TestCase):
    def setUp(self):
        self.user = User.objects.create(user='kb-admin', email='kb@example.com', password='pwd', confirm_pwd='pwd')
        DevOpsRole.objects.create(user=self.user, role=DevOpsRole.ROLE_ADMIN)
        self.request = RequestFactory().post('/aiops/knowledge/')
        self.request.session = {'is_login': True, 'user_id': self.user.id, 'user_name': self.user.user}
        self.host = NewLinux.objects.create(linux_name='kb-host', linux_ip='127.0.0.29', linux_hostname='kb-host')
        self.alert = AlertEvent.objects.create(host=self.host, metric='nginx', message='nginx timeout')
        self.runbook = RunbookTemplate.objects.create(name='nginx recovery', command_template='systemctl restart nginx', requires_approval=True)
        self.runbook.allowed_hosts.add(self.host)
        self.repo = KnowledgeRepository.objects.create(name='Runbooks', url='https://example.com/ops.git', branch='main')
        self.doc = KnowledgeDocument.objects.create(repository=self.repo, path='nginx.md', title='nginx timeout', content='Restart nginx when nginx timeout occurs.', revision='a' * 40, runbook=self.runbook)

    @mock.patch('devops.services.notify_approval')
    def test_recommend_and_submit_only_creates_one_pending_approval(self, notify):
        result = recommend(self.request, self.alert.id)
        self.assertEqual(result['method'], 'keyword')
        self.assertEqual(CommandExecution.objects.count(), 0)
        first = submit_recommendation(self.request, result['selection'])
        second = submit_recommendation(self.request, result['selection'])
        self.assertEqual(first, second)
        self.assertEqual(ApprovalRequest.objects.count(), 1)
        self.assertEqual(CommandExecution.objects.get().status, 'pending')
        self.assertEqual(ApprovalRequest.objects.get().status, 'pending')

    def test_stale_content_and_disabled_repository_rejected(self):
        token = recommend(self.request, self.alert.id)['selection']
        self.doc.content = 'new procedure'
        self.doc.save()
        with self.assertRaises(ValueError):
            submit_recommendation(self.request, token)
        self.repo.enabled = False
        self.repo.save()
        with self.assertRaises(ValueError):
            submit_recommendation(self.request, token)
        self.assertFalse(ApprovalRequest.objects.exists())

    def test_binding_or_user_change_invalidates_selection(self):
        token = recommend(self.request, self.alert.id)['selection']
        self.request.session['user_id'] = 999
        with self.assertRaises(PermissionError):
            submit_recommendation(self.request, token)
        self.request.session['user_id'] = self.user.id
        self.doc.runbook = None
        self.doc.save()
        with self.assertRaises(ValueError):
            submit_recommendation(self.request, token)

    def test_scope_restricts_bound_docs_and_alerts(self):
        DevOpsRole.objects.filter(user=self.user).update(role=DevOpsRole.ROLE_OPERATOR)
        self.assertFalse(visible_documents(self.request).exists())
        with self.assertRaises(ValueError):
            recommend(self.request, self.alert.id)

    def test_unrelated_document_not_recommended(self):
        self.alert.metric, self.alert.message = 'certificate', 'certificate expired'
        self.alert.save()
        with self.assertRaises(ValueError):
            recommend(self.request, self.alert.id)

    @mock.patch('aiops.views.requests.post')
    def test_llm_candidate_validation_and_secret_line_omission(self, post):
        AiopsIntegration.objects.create(llm_url='https://llm.example.com', llm_api_key='api-secret')
        self.doc.content += '\npassword=never-send-this\nhttps://secret.example.com/path'
        self.doc.save()
        post.return_value.status_code = 200
        post.return_value.json.return_value = {'choices': [{'message': {'content': json.dumps({'document_id': self.doc.id})}}]}
        result = recommend(self.request, self.alert.id)
        self.assertEqual(result['method'], 'ai')
        prompt = json.dumps(post.call_args.kwargs['json'])
        self.assertNotIn('never-send-this', prompt)
        self.assertNotIn('secret.example.com', prompt)
        post.return_value.json.return_value = {'choices': [{'message': {'content': '{"document_id":999999}'}}]}
        self.assertEqual(recommend(self.request, self.alert.id)['method'], 'keyword')

    def test_viewer_cannot_manage_or_submit(self):
        DevOpsRole.objects.filter(user=self.user).update(role=DevOpsRole.ROLE_VIEWER)
        session = self.client.session
        session.update(self.request.session)
        session.save()
        response = self.client.post('/aiops/knowledge/', {'action': 'toggle_repository', 'repository_id': self.repo.id})
        self.assertEqual(response.status_code, 403)
        self.repo.refresh_from_db()
        self.assertTrue(self.repo.enabled)

    @mock.patch('aiops.knowledge_views.validate_repository_url', return_value='https://example.com/new.git')
    def test_source_change_clears_index_and_rejects_prior_preview(self, validate):
        selection = recommend(self.request, self.alert.id)['selection']
        session = self.client.session
        session.update(self.request.session)
        session.save()
        response = self.client.post('/aiops/knowledge/', {'action': 'save_repository', 'repository_id': self.repo.id, 'name': 'New source', 'url': 'https://example.com/new.git', 'branch': 'main', 'enabled': 'on'})
        self.assertEqual(response.status_code, 200)
        self.assertFalse(self.repo.documents.exists())
        with self.assertRaises(ValueError):
            submit_recommendation(self.request, selection)

    @mock.patch('aiops.views.requests.post')
    def test_llm_explicit_no_match_does_not_select_keyword_candidate(self, post):
        AiopsIntegration.objects.create(llm_url='https://llm.example.com')
        post.return_value.status_code = 200
        post.return_value.json.return_value = {'choices': [{'message': {'content': '{"document_id":null}'}}]}
        with self.assertRaises(ValueError):
            recommend(self.request, self.alert.id)
        self.assertFalse(ApprovalRequest.objects.exists())

    def test_document_pending_review_cannot_recommend_or_submit(self):
        token = recommend(self.request, self.alert.id)['selection']
        self.doc.requires_review = True
        self.doc.save()
        with self.assertRaises(ValueError):
            recommend(self.request, self.alert.id)
        with self.assertRaises(ValueError):
            submit_recommendation(self.request, token)
        self.assertFalse(ApprovalRequest.objects.exists())
