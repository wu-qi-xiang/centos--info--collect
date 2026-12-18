from django.db import models
from PyLinux.crypto import decrypt_text, encrypt_text
# Create your models here.


class Monitor(models.Model):
    monitor_email = models.EmailField(blank=True)
    monitor_cpu = models.CharField(max_length=100, blank=True)
    monitor_men = models.CharField(max_length=100, blank=True)
    monitor_disk = models.CharField(max_length=100, blank=True)

    class Meta:
        db_table = "monitor-info"


class PrometheusConfig(models.Model):
    name = models.CharField(max_length=100, default='Prometheus')
    prometheus_url = models.URLField(max_length=500, blank=True)
    enabled = models.BooleanField(default=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "monitor-prometheus-config"


class AlertmanagerConfig(models.Model):
    name = models.CharField(max_length=100)
    alertmanager_url = models.URLField(max_length=500, blank=True)
    enabled = models.BooleanField(default=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "monitor-alertmanager-config"


class AlertNotificationConfig(models.Model):
    PROVIDER_FEISHU = 'feishu'
    PROVIDER_WECOM = 'wecom'
    PROVIDER_CHOICES = (
        (PROVIDER_FEISHU, '飞书'),
        (PROVIDER_WECOM, '企业微信'),
    )

    provider = models.CharField(max_length=20, choices=PROVIDER_CHOICES)
    alertmanager = models.ForeignKey(
        AlertmanagerConfig,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name='notification_configs',
    )
    name = models.CharField(max_length=100, blank=True)
    alert_name = models.CharField(max_length=100, blank=True, default='')
    webhook_url = models.TextField(blank=True)
    enabled = models.BooleanField(default=False)
    created_at = models.DateTimeField(null=True, blank=True)
    created_by = models.CharField(max_length=100, blank=True, default='')
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "monitor-alert-notification"

    @property
    def decrypted_webhook_url(self):
        return decrypt_text(self.webhook_url)

    def save(self, *args, **kwargs):
        self.webhook_url = encrypt_text(self.webhook_url)
        super(AlertNotificationConfig, self).save(*args, **kwargs)


class AlertDelivery(models.Model):
    event = models.ForeignKey('devops.AlertEvent', on_delete=models.CASCADE)
    route = models.CharField(max_length=24)
    channel_id = models.PositiveIntegerField()
    phase = models.CharField(max_length=20)
    state = models.CharField(max_length=16, default='pending')
    attempts = models.PositiveIntegerField(default=0)
    due = models.DateTimeField(db_index=True)
    created = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = ('event', 'route', 'channel_id', 'phase')
