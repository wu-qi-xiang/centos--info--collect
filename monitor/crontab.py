import time
import math
import threading
from django.core.cache import cache
from .collection import collect_hosts

from PyLinux.settings import EMAIL_HOST_USER
from .models import Monitor
from devops.models import AlertEvent, AuditLog
from devops.services import cleanup_metric_samples, cleanup_service_slo_evaluations, evaluate_enabled_service_slos, record_alert, record_metric_sample, resolve_alert
from devops.services import scan_compliance_baselines
from RemoteLinux.models import NewLinux
from RemoteLinux.collectors import collect_remote_usage
from RemoteLinux.ssh_utils import create_host_ssh_client, describe_ssh_error
from django.core.mail import send_mail    # 导入django发送邮件模块
from .services import poll_alertmanager_firing_alerts


def parse_percent(value, default=None):
    if value in (None, ''):
        return default
    try:
        number = float(str(value).strip().strip('%'))
    except (TypeError, ValueError):
        return default
    if number > 1:
        number = number / 100.0
    if not math.isfinite(number) or number < 0 or number > 1:
        return default
    return number


def create_alert(host, metric, message, level=AlertEvent.LEVEL_WARNING):
    return record_alert(host, metric, message, level)


def send_threshold_alert(host, metric, value, threshold, monitor_email, subject):
    if value is None:
        print("%s 未获取到 %s 使用率" % (host.linux_name, metric))
        return
    record_metric_sample(host, metric, value)
    if threshold is None:
        return
    if value < threshold:
        resolve_alert(host, metric, '%s 使用率恢复正常：%s' % (metric, value))
        print("%s %s 显示正常" % (host.linux_name, metric))
        return
    localtime = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime())
    metric_names = {
        'cpu': 'CPU',
        'memory': '内存',
        'disk': '磁盘',
    }
    metric_label = metric_names.get(metric, metric)
    message = "告警时间：%s \n主机%s的%s使用率高达%s,已经超过设定的告警阈值，请重点关注" % (
        localtime,
        host.linux_name,
        metric_label,
        value,
    )
    alert, created = create_alert(host, metric, message)
    if EMAIL_HOST_USER and monitor_email and alert.status != AlertEvent.STATUS_SILENCED and created:
        from .outbox import deliver, enqueue
        config = Monitor.objects.filter(monitor_email=monitor_email).first()
        if config:
            deliver(enqueue(alert, 'email', config.pk))


def record_collection_failure(host, exc):
    message = '监控采集失败'
    return record_alert(host, 'collector', message, AlertEvent.LEVEL_CRITICAL)


_collection_clients = {}
_collection_clients_lock = threading.Lock()


def _close_collection_client(host):
    with _collection_clients_lock:
        ssh = _collection_clients.pop(host.pk, None)
    if ssh:
        try:
            transport = ssh.get_transport()
            if transport:
                transport.close()
        except Exception:
            pass
        try:
            ssh.close()
        except Exception:
            pass


def _collect(host):
    ssh = create_host_ssh_client(host)
    with _collection_clients_lock:
        _collection_clients[host.pk] = ssh
    try:
        ssh.collection_timeout = 5
        return collect_remote_usage(ssh)
    finally:
        with _collection_clients_lock:
            _collection_clients.pop(host.pk, None)
        ssh.close()


_collect.cancel = _close_collection_client


def monitor_send_email():
    # 测试
    # localtime = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime())
    # linux_info = NewLinux.objects.all()
    # for linux in linux_info:
    #     monitor_data = Monitor.objects.all()
    #     for monitor in monitor_data:
    #         monitor_email = monitor.monitor_email
    #         subject = "服务器告警信息"
    #         message = "告警时间：%s ,主机%s,请重点关注"%(localtime, linux.linux_name)
    #         print("%s, %s, %s"%(localtime, linux.linux_name, monitor_email))
    #         # send_mail(subject, message, EMAIL_HOST_USER, [monitor_email], fail_silently=False,)

    # 获取告警设定值，当前系统只使用第一条配置。
    stats = dict(success=0, failed=0, timeout=0, skipped=0, max_latency_ms=0, alert_errors=0)
    lock = 'monitor:collection:active'
    token = time.monotonic_ns()
    if not cache.add(lock, token, 600):
        stats['skipped'] = 1
        return stats
    try:
        config = Monitor.objects.first() or Monitor()
        thresholds = dict(cpu=parse_percent(config.monitor_cpu), memory=parse_percent(config.monitor_men),
                          disk=parse_percent(config.monitor_disk))
        for host, usage, error, elapsed in collect_hosts(NewLinux.objects.order_by('pk'), _collect):
            stats['max_latency_ms'] = max(stats['max_latency_ms'], int(elapsed * 1000))
            stats['timeout'] += int(error == 'timeout')
            if error == 'capacity':
                stats['skipped'] += 1
                continue
            valid = {k: v for k, v in (usage or {}).items() if k in thresholds and
                     isinstance(v, (int, float)) and 0 <= v <= 1}
            failed = len(valid) != len(thresholds)
            stats['failed' if failed else 'success'] += 1
            for metric, value in valid.items():
                try:
                    send_threshold_alert(host, metric, value, thresholds[metric], config.monitor_email, 'LINUX服务器告警信息')
                except Exception:
                    stats['alert_errors'] += 1
            try:
                if failed:
                    record_collection_failure(host, error)
                else:
                    resolve_alert(host, 'collector', '监控采集恢复正常')
            except Exception:
                stats['alert_errors'] += 1
        cleanup_metric_samples()
        AuditLog.objects.create(user='system', action='监控采集', target_type='MetricSample', detail=str(stats))
        return stats
    finally:
        if cache.get(lock) == token:
            cache.delete(lock)


def poll_alertmanager_notifications():
    from .outbox import retry_due
    retry_due()
    result = poll_alertmanager_firing_alerts()
    print(
        "Alertmanager轮询完成：对接%s个，收到%s条，firing%s条，尝试%s条，推送%s条，重复跳过%s条，错误%s个" % (
            result.get('alertmanagers', 0),
            result.get('received', 0),
            result.get('firing', 0),
            result.get('attempted', 0),
            result.get('pushed', 0),
            result.get('skipped', 0),
            len(result.get('errors') or []),
        )
    )
    return result


def scan_compliance_baselines_daily():
    scanned = scan_compliance_baselines()
    AuditLog.objects.create(
        user='system', action='定期扫描合规基线', target_type='ComplianceBaseline',
        detail='扫描主机数=%s' % scanned,
    )
    return scanned


def evaluate_service_slos_periodically():
    result = evaluate_enabled_service_slos()
    deleted = cleanup_service_slo_evaluations()
    AuditLog.objects.create(
        user='system', action='定期评估服务SLO', target_type='ServiceSlo',
        detail='评估=%s, 耗尽=%s, 不可用=%s, 错误=%s, 清理=%s' % (
            result.get('evaluated', 0), result.get('exhausted', 0),
            result.get('unavailable', 0), result.get('errors', 0), deleted,
        )[:200],
    )
    return result


def process_due_oncall_escalations_periodically():
    """Run due on-call escalation work without allowing one cron failure to stop later jobs."""
    try:
        from devops.services import process_due_oncall_escalations
        result = process_due_oncall_escalations()
    except Exception:
        print('值班升级扫描失败')
        return {'scanned': 0, 'escalated': 0, 'cancelled': 0, 'errors': 1}
    print(
        '值班升级扫描完成：扫描%s条，升级%s条，取消%s条，错误%s条' % (
            result.get('scanned', 0), result.get('escalated', 0),
            result.get('cancelled', 0), result.get('errors', 0),
        )
    )
    return result
