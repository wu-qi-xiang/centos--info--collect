from django.test import SimpleTestCase

from aiops import analysis
from aiops.alert_groups import build_alert_groups
from aiops.reliability_score import build_service_reliability


class AiopsPackageBoundaryTests(SimpleTestCase):
    def test_analysis_exports_reuse_existing_implementations(self):
        self.assertIs(analysis.build_alert_groups, build_alert_groups)
        self.assertIs(analysis.build_service_reliability, build_service_reliability)
        self.assertIn('build_service_impacts', analysis.__all__)
        self.assertIn('build_signal_freshness', analysis.__all__)
