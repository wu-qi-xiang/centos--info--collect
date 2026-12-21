from django.db import models

from PyLinux.crypto import decrypt_text, encrypt_text
from devops.models import AlertEvent, ApprovalRequest, RunbookTemplate


class AiopsIntegration(models.Model):
	alertmanager_url = models.URLField(blank=True)
	llm_url = models.URLField(blank=True)
	llm_api_key = models.TextField(blank=True)
	llm_model = models.CharField(max_length=100, default='gpt-4o-mini', blank=True)
	enabled = models.BooleanField(default=True)
	updated_by = models.CharField(max_length=100, blank=True)
	updated_at = models.DateTimeField(auto_now=True)

	class Meta:
		db_table = 'aiops_integration'

	@classmethod
	def current(cls):
		config = cls.objects.first()
		if config:
			return config
		return cls.objects.create()

	@property
	def decrypted_llm_api_key(self):
		return decrypt_text(self.llm_api_key)

	def save(self, *args, **kwargs):
		self.llm_api_key = encrypt_text(self.llm_api_key)
		super(AiopsIntegration, self).save(*args, **kwargs)


class AiopsAlertAnalysis(models.Model):
	STATUS_RECEIVED = 'received'
	STATUS_ANALYZED = 'analyzed'
	STATUS_FAILED = 'failed'

	STATUS_CHOICES = (
		(STATUS_RECEIVED, '已接收'),
		(STATUS_ANALYZED, '已分析'),
		(STATUS_FAILED, '分析失败'),
	)

	alert_name = models.CharField(max_length=200, blank=True)
	severity = models.CharField(max_length=50, blank=True)
	instance = models.CharField(max_length=200, blank=True)
	source = models.CharField(max_length=100, default='alertmanager')
	raw_payload = models.TextField(blank=True, default='')
	summary = models.TextField(blank=True)
	suggestion = models.TextField(blank=True)
	llm_response = models.TextField(blank=True, default='')
	status = models.CharField(max_length=20, choices=STATUS_CHOICES, default=STATUS_RECEIVED)
	error = models.TextField(blank=True)
	created_at = models.DateTimeField(auto_now_add=True)
	updated_at = models.DateTimeField(auto_now=True)

	class Meta:
		db_table = 'aiops_alert_analysis'
		ordering = ['-created_at']


class AiopsRunbookRecommendation(models.Model):
	"""A host-scoped AIOps suggestion that can only enter the approval flow."""
	STATUS_RECOMMENDED = 'recommended'
	STATUS_INITIATED = 'initiated'
	STATUS_CHOICES = (
		(STATUS_RECOMMENDED, '已建议'),
		(STATUS_INITIATED, '已提交审批'),
	)

	alert = models.ForeignKey(AlertEvent, on_delete=models.CASCADE, related_name='aiops_runbook_recommendations')
	host = models.ForeignKey('RemoteLinux.NewLinux', on_delete=models.CASCADE, related_name='aiops_runbook_recommendations')
	runbook = models.ForeignKey(RunbookTemplate, on_delete=models.PROTECT, related_name='aiops_runbook_recommendations')
	summary = models.CharField(max_length=300, blank=True)
	status = models.CharField(max_length=20, choices=STATUS_CHOICES, default=STATUS_RECOMMENDED)
	initiated_approval = models.ForeignKey(ApprovalRequest, null=True, blank=True, on_delete=models.SET_NULL)
	created_by = models.CharField(max_length=100, blank=True)
	created_at = models.DateTimeField(auto_now_add=True)
	updated_at = models.DateTimeField(auto_now=True)

	class Meta:
		db_table = 'aiops_runbook_recommendation'
		ordering = ['-created_at', '-id']
		unique_together = ('alert', 'runbook')


class KnowledgeRepository(models.Model):
	name = models.CharField(max_length=120)
	url = models.URLField(max_length=500)
	branch = models.CharField(max_length=200, default='main')
	token = models.TextField(blank=True)
	enabled = models.BooleanField(default=True)
	last_revision = models.CharField(max_length=64, blank=True)
	last_sync_at = models.DateTimeField(null=True, blank=True)
	last_error = models.CharField(max_length=300, blank=True)
	created_at = models.DateTimeField(auto_now_add=True)
	updated_at = models.DateTimeField(auto_now=True)

	class Meta:
		db_table = 'aiops_knowledge_repository'
		ordering = ['name', 'id']

	@property
	def decrypted_token(self):
		return decrypt_text(self.token)

	def save(self, *args, **kwargs):
		self.token = encrypt_text(self.token)
		super(KnowledgeRepository, self).save(*args, **kwargs)


class KnowledgeDocument(models.Model):
	repository = models.ForeignKey(KnowledgeRepository, on_delete=models.CASCADE, related_name='documents')
	path = models.CharField(max_length=500)
	title = models.CharField(max_length=200)
	content = models.TextField()
	revision = models.CharField(max_length=64)
	runbook = models.ForeignKey(RunbookTemplate, null=True, blank=True, on_delete=models.SET_NULL, related_name='knowledge_documents')
	metadata = models.JSONField(default=dict, blank=True)
	requires_review = models.BooleanField(default=False)
	created_at = models.DateTimeField(auto_now_add=True)
	updated_at = models.DateTimeField(auto_now=True)

	class Meta:
		db_table = 'aiops_knowledge_document'
		ordering = ['path', 'id']
		unique_together = ('repository', 'path')
