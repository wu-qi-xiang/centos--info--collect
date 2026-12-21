from datetime import timedelta

from django.utils import timezone
from django.db.models import Q

from .models import AlertDelivery, AlertNotificationConfig, Monitor


def enqueue(event, route, channel_id, phase='open'):
    return AlertDelivery.objects.get_or_create(event=event, route=route, channel_id=channel_id,
                                               phase=phase, defaults={'due': timezone.now()})[0]


def deliver(row, sender=None):
    from devops.services import is_alert_silenced
    from .services import _alertmanager_is_silenced_for_maintenance
    now = timezone.now()
    attempt = row.attempts + 1
    claim = AlertDelivery.objects.filter(pk=row.pk, state__in=['pending', 'sending'],
                                         attempts=row.attempts, due__lte=now)
    event = row.event
    event.refresh_from_db()
    if event.status != row.phase:
        claim.update(state='cancelled')
        return None
    if is_alert_silenced(event.host, event.metric) or _alertmanager_is_silenced_for_maintenance(event.host):
        return None
    if attempt > 4:
        claim.update(state='exhausted')
        return None
    if not claim.update(state='sending', attempts=attempt, due=now + timedelta(minutes=5)):
        return None
    try:
        result = sender() if sender else transport(row)
        ok = bool(result.get('ok'))
    except Exception:
        result, ok = {'ok': False, 'message': '通知发送失败'}, False
    state = 'sent' if ok else ('exhausted' if attempt == 4 else 'pending')
    AlertDelivery.objects.filter(pk=row.pk, attempts=attempt, state='sending').update(
        state=state, due=timezone.now() + timedelta(seconds=60 * 2 ** (attempt - 1)))
    return result


def transport(row):
    from . import services, crontab
    from devops import services as ops
    event = row.event
    if row.route == 'email':
        config = Monitor.objects.get(pk=row.channel_id)
        return {'ok': bool(config.monitor_email and crontab.EMAIL_HOST_USER and crontab.send_mail(
            'LINUX服务器告警信息', event.message, crontab.EMAIL_HOST_USER, [config.monitor_email], fail_silently=False))}
    if row.route == 'devops':
        channel = ops.NotificationChannel.objects.get(pk=row.channel_id, enabled=True)
        if not channel.notify_alert:
            rule = ops.AlertNotificationEscalation.objects.filter(enabled=True).first()
            if (not rule or rule.channel_id != channel.pk or
                    ops.alert_level_rank(event.level) < ops.alert_level_rank(rule.minimum_level)):
                return {'ok': False}
        title, content = ops._alert_notification_message(event)
        log = ops.send_notification_channel(channel, 'alert', title, content, managed=True)
        return {'ok': log.status == 'success', 'log': log}
    config = AlertNotificationConfig.objects.select_related('alertmanager').get(pk=row.channel_id, enabled=True)
    if row.route == 'external':
        if not config.alertmanager or not config.alertmanager.enabled or not event.fingerprint.startswith(
                'alertmanager:%s:' % config.alertmanager_id):
            return {'ok': False}
        title, content = services._alertmanager_notification_content(config.alertmanager, config, {
            'metric': event.metric, 'message': event.message, 'host_name': str(event.host or ''),
            'timestamp': event.first_seen_at,
        })
    else:
        title, content = services._format_alert_notification_message(config, event, row.phase)
    return services.send_alert_notification(config, title, content)


def retry_due():
    rows = AlertDelivery.objects.filter(
        state__in=['pending', 'sending'], due__lte=timezone.now(),
    ).filter(
        Q(event__status='open', phase='open') | Q(event__status='resolved', phase='resolved')
    )
    for row in rows.order_by('due', 'id')[:100]:
        deliver(row)
