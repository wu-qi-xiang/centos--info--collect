from unittest.mock import patch

from django.test import TestCase, override_settings

from devops.models import RunbookTemplate
from .knowledge_sync import KnowledgeSyncError, _environment, _read_documents, sync_repository, validate_repository_url
from .models import KnowledgeDocument, KnowledgeRepository


class KnowledgeSyncTests(TestCase):
    def setUp(self):
        self.repo = KnowledgeRepository.objects.create(name='Ops', url='https://git.example.com/ops.git', token='test-secret')

    def test_token_encrypted_and_never_command_config(self):
        self.assertTrue(self.repo.token.startswith('enc:'))
        self.assertEqual(self.repo.decrypted_token, 'test-secret')
        env = _environment('/tmp/example', 'git.example.com', '8.8.8.8', 'test-secret')
        self.assertNotIn('test-secret', str(env))
        config = {env['GIT_CONFIG_KEY_%d' % i]: env['GIT_CONFIG_VALUE_%d' % i] for i in range(int(env['GIT_CONFIG_COUNT']))}
        self.assertEqual(config['http.followRedirects'], 'false')
        self.assertEqual(config['http.curloptResolve'], 'git.example.com:443:8.8.8.8')
        self.assertEqual(config['http.proxy'], '')

    @patch('aiops.knowledge_sync.socket.getaddrinfo', return_value=[(None, None, None, None, ('127.0.0.1', 443))])
    def test_reject_private_and_credential_urls(self, _dns):
        for url in ['https://git.example.com/a.git', 'file:///tmp/a', 'https://user:password@example.com/a', 'http://example.com/a', 'https://example.com:8443/a']:
            with self.assertRaises(KnowledgeSyncError):
                validate_repository_url(url)

    @override_settings(KNOWLEDGE_GIT_ALLOWED_HOSTS='git.example.com')
    @patch('aiops.knowledge_sync.socket.getaddrinfo', return_value=[(None, None, None, None, ('10.1.2.3', 443))])
    def test_explicit_internal_host(self, _dns):
        self.assertEqual(validate_repository_url(self.repo.url), self.repo.url)

    @patch('aiops.knowledge_sync._read_documents')
    def test_atomic_snapshot_changed_binding_and_deleted_document(self, read):
        runbook = RunbookTemplate.objects.create(name='Check', command_template='uptime')
        doc = KnowledgeDocument.objects.create(repository=self.repo, path='run.md', title='Old', content='old', revision='a', runbook=runbook)
        KnowledgeDocument.objects.create(repository=self.repo, path='gone.md', title='Gone', content='gone', revision='a')
        read.return_value = ('b' * 40, [{'path': 'run.md', 'title': 'New', 'content': 'new', 'metadata': {}}])
        self.assertEqual(sync_repository(self.repo), 1)
        doc.refresh_from_db()
        self.assertEqual(doc.runbook_id, runbook.pk)
        self.assertTrue(doc.requires_review)
        self.assertEqual(doc.content, 'new')
        self.assertFalse(self.repo.documents.filter(path='gone.md').exists())
        doc.runbook = runbook
        doc.save()
        sync_repository(self.repo)
        doc.refresh_from_db()
        self.assertEqual(doc.runbook_id, runbook.pk)
        self.assertTrue(doc.requires_review)

    @patch('aiops.knowledge_sync._read_documents', side_effect=RuntimeError('secret-token'))
    def test_failure_preserves_snapshot_sanitizes_errors(self, read):
        KnowledgeDocument.objects.create(repository=self.repo, path='run.md', title='Old', content='old', revision='a')
        with self.assertRaises(KnowledgeSyncError) as error:
            sync_repository(self.repo)
        self.repo.refresh_from_db()
        self.assertNotIn('secret-token', str(error.exception))
        self.assertNotIn('secret-token', self.repo.last_error)
        self.assertEqual(self.repo.documents.get().content, 'old')

    @patch('aiops.knowledge_sync._read_documents')
    def test_disabled_repository_never_fetches(self, read):
        self.repo.enabled = False
        self.repo.save()
        with self.assertRaises(KnowledgeSyncError):
            sync_repository(self.repo)
        read.assert_not_called()

    @patch('aiops.knowledge_sync._read_documents')
    def test_concurrent_config_edit_does_not_publish_snapshot(self, read):
        def changed(repo):
            KnowledgeRepository.objects.filter(pk=repo.pk).update(branch='other')
            return 'b' * 40, []
        read.side_effect = changed
        with self.assertRaises(KnowledgeSyncError):
            sync_repository(self.repo)
        self.repo.refresh_from_db()
        self.assertEqual(self.repo.last_revision, '')

    @patch('aiops.knowledge_sync._repository_target', return_value=('https://git.example.com/ops.git', 'git.example.com', '8.8.8.8'))
    @patch('aiops.knowledge_sync._git')
    def test_object_import_no_checkout_and_json_contract(self, git, target):
        body = b'{"title":"Disk","keywords":["disk"],"steps":["Review usage"]}'
        git.side_effect = [b'git version 2.53.0', b'', b'', b'a' * 40, b'100644 blob ' + b'b' * 40 + b' 64\trun.json\0', body]
        revision, documents = _read_documents(self.repo)
        self.assertEqual(documents[0]['metadata']['steps'], ['Review usage'])
        calls = [call.args[0] for call in git.call_args_list]
        self.assertFalse(any('checkout' in call for call in calls))
        self.assertNotIn('test-secret', str(calls))

    @patch('aiops.knowledge_sync._repository_target', return_value=('https://git.example.com/ops.git', 'git.example.com', '8.8.8.8'))
    @patch('aiops.knowledge_sync._git')
    def test_symlink_document_rejected(self, git, target):
        git.side_effect = [b'git version 2.53.0', b'', b'', b'a' * 40, b'120000 blob ' + b'b' * 40 + b' 64\trun.md\0']
        with self.assertRaises(KnowledgeSyncError):
            _read_documents(self.repo)

    @patch('aiops.knowledge_sync._repository_target', return_value=('https://git.example.com/ops.git', 'git.example.com', '8.8.8.8'))
    @patch('aiops.knowledge_sync._git')
    def test_unrelated_json_ignored_and_executable_steps_rejected(self, git, target):
        prefix = [b'git version 2.53.0', b'', b'', b'a' * 40, b'100644 blob ' + b'b' * 40 + b' 64\trun.json\0']
        git.side_effect = prefix + [b'{"name":"package"}']
        self.assertEqual(_read_documents(self.repo)[1], [])
        git.side_effect = prefix + [b'{"title":"Disk","steps":[{"command":"rm -rf /"}]}']
        with self.assertRaises(KnowledgeSyncError):
            _read_documents(self.repo)

    @patch('aiops.knowledge_sync._repository_target', return_value=('https://git.example.com/ops.git', 'git.example.com', '8.8.8.8'))
    @patch('aiops.knowledge_sync._git')
    def test_large_document_rejected_before_read(self, git, target):
        git.side_effect = [b'git version 2.53.0', b'', b'', b'a' * 40, b'100644 blob ' + b'b' * 40 + b' 999999999\trun.md\0']
        with self.assertRaises(KnowledgeSyncError):
            _read_documents(self.repo)
        self.assertEqual(git.call_count, 5)
