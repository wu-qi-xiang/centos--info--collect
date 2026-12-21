from django.db import DatabaseError, connection
from django.db.models import Count
from django.http import HttpResponse, JsonResponse
from django.utils import timezone
from django.views.decorators.http import require_GET
from pathlib import Path


def database_is_ready():
    try:
        cursor = connection.cursor()
        cursor.execute('SELECT 1')
        cursor.fetchone()
        return True
    except DatabaseError:
        return False


@require_GET
def liveness(request):
    return JsonResponse({'ok': True, 'status': 'alive'})


@require_GET
def readiness(request):
    if not database_is_ready():
        return JsonResponse({'ok': False, 'status': 'not_ready'}, status=503)
    return JsonResponse({'ok': True, 'status': 'ready'})


def runtime_counts():
    from RemoteLinux.models import NewLinux
    from devops.models import (
        AlertEvent,
        ApprovalRequest,
        BatchTask,
        CommandExecution,
        DeploymentRelease,
        FileDistribution,
    )

    active_alert_statuses = (AlertEvent.STATUS_OPEN, AlertEvent.STATUS_PROCESSING)
    queued_statuses = (CommandExecution.STATUS_PENDING, CommandExecution.STATUS_RUNNING)
    return {
        'hosts': NewLinux.objects.count(),
        'active_alerts': AlertEvent.objects.filter(status__in=active_alert_statuses).count(),
        'pending_approvals': ApprovalRequest.objects.filter(
            status=ApprovalRequest.STATUS_PENDING,
        ).count(),
        'queued_work': (
            CommandExecution.objects.filter(status__in=queued_statuses).count()
            + BatchTask.objects.filter(status__in=queued_statuses).count()
            + FileDistribution.objects.filter(status__in=queued_statuses).count()
            + DeploymentRelease.objects.filter(status__in=queued_statuses).count()
        ),
    }


def _status_counts(model, statuses):
    counts = dict.fromkeys(statuses, 0)
    for row in model.objects.values('status').annotate(total=Count('id')):
        status = row['status']
        if status in counts:
            counts[status] = int(row['total'])
    return counts


def prometheus_metric_values():
    """Return status-only aggregates suitable for authenticated Prometheus scrapes."""
    from devops import models as devops_models

    background_job = devops_models.BackgroundJob
    integration_health = devops_models.IntegrationHealthEvent
    scheduled_task_run = getattr(devops_models, 'ScheduledTaskRun', None)
    values = {
        'background_jobs': _status_counts(background_job, (
            background_job.STATUS_PENDING,
            background_job.STATUS_RUNNING,
            background_job.STATUS_SUCCESS,
            background_job.STATUS_FAILED,
        )),
        'integration_health': _status_counts(integration_health, (
            integration_health.STATUS_SUCCESS,
            integration_health.STATUS_FAILED,
        )),
        'scheduled_task_runs': None,
    }
    if scheduled_task_run is not None:
        statuses = tuple(
            status for status, _label in getattr(scheduled_task_run, 'STATUS_CHOICES', ())
        )
        if statuses:
            values['scheduled_task_runs'] = _status_counts(scheduled_task_run, statuses)
    return values


def _component_status(status, freshness=None):
    """Normalize persisted subsystem evidence without inventing health."""
    if status in ('failed', 'error'):
        return 'error'
    if freshness in ('stale', 'absent'):
        return freshness
    if status in ('success', 'healthy'):
        return 'healthy'
    if status in ('running', 'pending'):
        return status
    return 'unavailable'


def runtime_health_summary():
    """Return safe, database-backed health evidence for the runtime center."""
    from django.conf import settings
    from devops.governance.reliability_impl import platform_reliability_summary

    evidence = platform_reliability_summary()
    scheduler = evidence['scheduler']
    monitor = next((item for item in scheduler if item['task_name'] == 'monitor'), None)
    scheduler_states = [item['freshness'] for item in scheduler]
    scheduler_status = 'healthy' if scheduler and all(
        state in ('healthy', 'running', 'pending') for state in scheduler_states
    ) else ('stale' if 'stale' in scheduler_states else ('error' if 'failed' in scheduler_states else 'unavailable'))

    notifications = evidence['notifications']
    notification_states = [item['freshness'] for item in notifications]
    notification_status = (
        'healthy' if notifications and all(state == 'healthy' for state in notification_states)
        else 'error' if 'failed' in notification_states
        else 'stale' if 'stale' in notification_states
        else 'unavailable'
    )
    backup_configured = bool(getattr(settings, 'BACKUP_S3_CONFIG', None))
    return {
        'scheduler': {'status': scheduler_status, 'tasks': scheduler},
        'collection': {
            'status': _component_status(
                monitor['status'] if monitor else None,
                monitor['freshness'] if monitor else 'absent',
            ),
            'last_finished_at': monitor['last_finished_at'] if monitor else None,
            'next_run_at': monitor['next_run_at'] if monitor else None,
        },
        'notifications': {'status': notification_status, 'channels': notifications},
        'backup': {
            'status': 'unavailable',
            'configured': backup_configured,
            'message': '未记录最近备份结果，不能证明备份可恢复',
        },
    }


def worker_health_summary(worker):
    """Classify the existing safe worker aggregate for the runtime center."""
    if not worker:
        return {'status': 'unavailable'}
    if worker.get('failed', 0) or worker.get('timed_out', 0):
        status = 'error'
    elif worker.get('running', 0) or worker.get('pending', 0):
        status = 'running'
    else:
        status = 'healthy'
    return {
        'status': status,
        'pending': worker.get('pending', 0),
        'running': worker.get('running', 0),
        'failed': worker.get('failed', 0),
        'timed_out': worker.get('timed_out', 0),
    }


def prometheus_metrics_text(values):
    lines = [
        '# HELP pylinux_background_jobs Number of background jobs by status.',
        '# TYPE pylinux_background_jobs gauge',
    ]
    for status, total in values['background_jobs'].items():
        lines.append('pylinux_background_jobs{status="%s"} %d' % (status, total))
    lines.extend((
        '# HELP pylinux_integration_health_events Number of integration health events by status.',
        '# TYPE pylinux_integration_health_events gauge',
    ))
    for status, total in values['integration_health'].items():
        lines.append('pylinux_integration_health_events{status="%s"} %d' % (status, total))
    if values['scheduled_task_runs'] is not None:
        lines.extend((
            '# HELP pylinux_scheduled_task_runs Number of scheduled task runs by status.',
            '# TYPE pylinux_scheduled_task_runs gauge',
        ))
        for status, total in values['scheduled_task_runs'].items():
            lines.append('pylinux_scheduled_task_runs{status="%s"} %d' % (status, total))
    return '\n'.join(lines) + '\n'


@require_GET
def runtime_status(request):
    from django.conf import settings
    if not request.session.get('is_login') or not request.session.get('user_id'):
        return JsonResponse({'ok': False, 'code': 'unauthorized'}, status=401)

    from devops.services import has_explicit_admin_role, summarize_background_jobs

    try:
        if not has_explicit_admin_role(request):
            return JsonResponse({'ok': False, 'code': 'forbidden'}, status=403)
        if not database_is_ready():
            return JsonResponse({'ok': False, 'status': 'not_ready'}, status=503)
        counts = runtime_counts()
        worker = summarize_background_jobs()
        health = runtime_health_summary()
        health['worker'] = worker_health_summary(worker)
    except DatabaseError:
        return JsonResponse({'ok': False, 'status': 'not_ready'}, status=503)

    return JsonResponse({
        'ok': True,
        'status': 'ready',
        'updated_at': timezone.localtime(timezone.now()).strftime('%Y-%m-%d %H:%M:%S'),
        'database': 'ready',
        'special_directory': {
            'label': '095 专用目录',
            'available': (Path(settings.BASE_DIR) / 'p0095').is_dir(),
        },
        'counts': counts,
        'worker': worker,
        'health': health,
    })


@require_GET
def metrics(request):
    if not request.session.get('is_login') or not request.session.get('user_id'):
        return JsonResponse({'ok': False, 'code': 'unauthorized'}, status=401)

    from devops.services import has_explicit_admin_role

    try:
        if not has_explicit_admin_role(request):
            return JsonResponse({'ok': False, 'code': 'forbidden'}, status=403)
        if not database_is_ready():
            return JsonResponse({'ok': False, 'status': 'not_ready'}, status=503)
        values = prometheus_metric_values()
    except DatabaseError:
        return JsonResponse({'ok': False, 'status': 'not_ready'}, status=503)

    return HttpResponse(
        prometheus_metrics_text(values),
        content_type='text/plain; version=0.0.4; charset=utf-8',
    )
