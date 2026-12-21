"""Removed investigation entry points must not recreate the retired workflow."""
from django.apps import apps
from django.db import connection
from django.test import TestCase

from .models import AiopsRunbookRecommendation, KnowledgeDocument, KnowledgeRepository


class InvestigationRemovalTests(TestCase):
    def test_retired_endpoints_return_404_for_get_and_post(self):
        paths = (
            '/aiops/api/investigations/',
            '/aiops/api/investigations/1/',
            '/aiops/api/investigations/1/feedback/',
            '/aiops/api/diagnostic-evidence/',
            '/aiops/api/operator-scan/',
            '/aiops/api/k8s-analyzer/1/',
        )
        for path in paths:
            for method in ('get', 'post'):
                with self.subTest(path=path, method=method):
                    self.assertEqual(getattr(self.client, method)(path).status_code, 404)

    def test_retired_models_and_tables_removed_but_knowledge_preserved(self):
        for name in ('AiopsInvestigation', 'AiopsInvestigationFeedback'):
            with self.assertRaises(LookupError):
                apps.get_model('aiops', name)
        tables = connection.introspection.table_names()
        for table in ('aiops_investigation', 'aiops_investigation_feedback',
                      'aiops_investigation_hosts', 'aiops_investigation_services'):
            self.assertNotIn(table, tables)
        for model in (AiopsRunbookRecommendation, KnowledgeDocument, KnowledgeRepository):
            self.assertIn(model._meta.db_table, tables)
