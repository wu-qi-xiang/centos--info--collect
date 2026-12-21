"""Read-only aggregation for the incident response closure view.

This module deliberately reuses existing lifecycle models.  It only builds a
safe summary and never changes alert, incident, approval, or notification
state.
"""

from datetime import timedelta

from django.db.models import Q
from django.utils import timezone

from devops.models import AlertEvent, ApprovalRequest, NotificationLog


def _iso(value):
    return value.isoformat() if value else None


def _alert_summary(alert):
    return {
        'id': alert.id,
        'level': alert.level,
        'metric': alert.metric,
        'status': alert.status,
        'repeat_count': alert.repeat_count,
        'host_id': alert.host_id,
        'created_at': _iso(alert.created_at),
        'updated_at': _iso(alert.updated_at),
    }


def _approval_summary(item):
    return {
        'id': item.id,
        'request_type': item.request_type,
        'status': item.status,
        'title': item.title,
        'requester': item.requester,
        'approver': item.approver,
        'created_at': _iso(item.created_at),
        'decided_at': _iso(item.decided_at),
        'executed_at': _iso(item.executed_at),
        'host_id': item.host_id,
        'deployment_release_id': item.deployment_release_id,
        'command_execution_id': item.command_execution_id,
    }


def _notification_summary(item):
    return {
        'id': item.id,
        'event_type': item.event_type,
        'title': item.title,
        'status': item.status,
        'failure_category': item.failure_category,
        'attempt_count': item.attempt_count,
        'created_at': _iso(item.created_at),
    }


def build_incident_closure(incident, visible_hosts, limit=20):
    """Return safe, host-scoped links for an incident response workflow.

    Notification records have no direct foreign key to an incident in the
    legacy schema. They are correlated by exact incident title and a bounded
    time window; the response labels this as a correlation.
    """
    host_ids = set(visible_hosts.values_list('id', flat=True))
    reference_hosts = set()
    if incident.host_id:
        reference_hosts.add(incident.host_id)
    if incident.alert_id and incident.alert.host_id:
        reference_hosts.add(incident.alert.host_id)
    if incident.command_execution_id and incident.command_execution.host_id:
        reference_hosts.add(incident.command_execution.host_id)
    if incident.deployment_release_id:
        reference_hosts.update(incident.deployment_release.hosts.values_list('id', flat=True))
    reference_hosts &= host_ids

    start = incident.created_at - timedelta(hours=24)
    end = timezone.now() + timedelta(hours=1)
    approval_filter = Q(host_id__in=reference_hosts)
    if incident.deployment_release_id:
        approval_filter |= Q(deployment_release_id=incident.deployment_release_id)
    if incident.command_execution_id:
        approval_filter |= Q(command_execution_id=incident.command_execution_id)
    approvals = ApprovalRequest.objects.filter(
        approval_filter, created_at__gte=start, created_at__lte=end,
    ).order_by('-created_at')[:limit]

    # NotificationLog has no incident foreign key. Restrict to the incident
    # window and operational event types; content/response are never exposed.
    # NotificationLog has no host/incident FK.  Only expose an exact incident
    # title match; a broad time-window query could leak another host's title.
    notifications = NotificationLog.objects.filter(
        event_type__in=(NotificationLog.EVENT_ALERT, NotificationLog.EVENT_APPROVAL,
                        NotificationLog.EVENT_DEPLOYMENT),
        title=incident.title,
        created_at__gte=start,
        created_at__lte=end,
    ).order_by('-created_at')[:limit]

    return {
        'incident': {
            'id': incident.id,
            'status': incident.status,
            'severity': incident.severity,
            'created_at': _iso(incident.created_at),
            'updated_at': _iso(incident.updated_at),
        },
        'alerts': [_alert_summary(incident.alert)] if incident.alert_id and incident.alert.host_id in host_ids else [],
        'approvals': [_approval_summary(item) for item in approvals],
        'notifications': [_notification_summary(item) for item in notifications],
        'correlation': {
            'notifications': 'time_window_and_event_type',
        },
    }
