import base64
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation
import hashlib
import hmac
import json
import math
import os
import re
import subprocess
import tempfile
import time
import posixpath
import shlex
from zoneinfo import ZoneInfo
try:
    from urllib import parse as urlparse
except ImportError:
    import urllib.parse as urlparse
try:
    from urllib import request as urlrequest
except ImportError:
    import urllib.request as urlrequest

from django.conf import settings
from django.core.cache import cache
from django.db import IntegrityError, models, transaction
from django.core.signing import TimestampSigner
from django.utils import timezone
try:
    import requests
except ImportError:
    class _UrlLibResponse(object):
        def __init__(self, response):
            self.status_code = response.getcode()
            self.text = response.read().decode('utf-8', errors='ignore')

    class _UrlLibRequests(object):
        @staticmethod
        def post(url, json=None, timeout=5):
            data = None
            if json is not None:
                data = globals()['json_module'].dumps(json).encode('utf-8')
            req = urlrequest.Request(
                url,
                data=data,
                headers={'Content-Type': 'application/json'},
            )
            return _UrlLibResponse(urlrequest.urlopen(req, timeout=timeout))

    requests = _UrlLibRequests()
json_module = json

from RemoteLinux.ssh_utils import create_host_ssh_client, describe_ssh_error
from RemoteLinux.command_result import read_result
from .models import (
    AlertEvent,
    AlertHistory,
    Incident,
    IncidentTimeline,
    InspectionRecommendation,
    AlertSilence,
    ApprovalRequest,
    AuditLog,
    BatchTask,
    BatchTaskResult,
    BackgroundJob,
    CommandExecution,
    CommandPolicy,
    DeploymentRelease,
    DeploymentResult,
    DevOpsHostScope,
    DevOpsModulePermission,
    DevOpsRole,
    FileDistribution,
    FileDistributionResult,
    MetricSample,
    K8sCluster,
    K8sWorkloadServiceMapping,
    NotificationChannel,
    NotificationLog,
    NotificationTemplate,
    AlertNotificationEscalation,
    AlertOnCallEscalation,
    ComplianceBaseline,
    ComplianceResult,
    DevOpsProject,
    DeploymentApp,
    HostGroup,
    HostTag,
    IntegrationHealthEvent,
    IntegrationHealthEscalationPolicy,
    MaintenanceWindow,
    ServiceCatalog,
    ServiceDependency,
    ServiceOnCallPolicy,
    ServiceOnCallRotationMember,
    ServiceSlo,
    ServiceSloEvaluation,
    RunbookTemplate,
    RunbookHealthVerification,
    CloudResourceSummary,
    CloudDailyCostSummary,
    CIDelivery,
    DeploymentHealthEvaluation,
    GitOpsCollectionRun,
    InfrastructureBlueprint,
    InfrastructurePlan,
    IntegrationConnector,
    VulnerabilityImportRun,
)
from RemoteLinux.models import NewLinux, User
from . import prometheus_rules as _prometheus_rules


DANGEROUS_COMMANDS = (
    'mkfs',
    'dd if=',
    ':(){',
)

SYSTEM_POWER_COMMANDS = ('shutdown', 'reboot', 'halt', 'poweroff')

COMMAND_ALLOWED = 'allow'
COMMAND_BLOCKED = 'blocked'
COMMAND_ADMIN_REQUIRED = 'admin_required'

CLOUD_RESOURCE_IDENTIFIER_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._:/@+=-]{0,159}$')
CLOUD_RESOURCE_TYPE_RE = re.compile(r'^[A-Za-z][A-Za-z0-9._/-]{0,63}$')
CLOUD_REGION_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9-]{0,63}$')
CLOUD_TAG_KEY_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9_.:/=+-]{0,63}$')
CLOUD_SENSITIVE_TAG_RE = re.compile(r'(secret|token|password|credential|private|key)', re.IGNORECASE)


ROLE_RANKS = {
    DevOpsRole.ROLE_VIEWER: 1,
    DevOpsRole.ROLE_OPERATOR: 2,
    DevOpsRole.ROLE_ADMIN: 3,
}


K8S_PRIMARY_RESOURCE_KEYS = (
    'deployments', 'statefulsets', 'daemonsets', 'jobs', 'cronjobs',
)
K8S_RELATED_RESOURCE_KEYS = (
    'pods', 'services', 'configmaps', 'secrets', 'persistentvolumeclaims',
)
K8S_SAFE_RESOURCE_FIELDS = (
    'kind', 'name', 'status', 'replicas', 'namespace', 'created_at', 'detail',
    'labels', 'annotations', 'ip_address',
)
K8S_NAMESPACE_PATTERN = re.compile(r'^[a-z0-9]([-a-z0-9]*[a-z0-9])?$')
K8S_WORKLOAD_NAME_PATTERN = re.compile(r'^[a-z0-9]([a-z0-9.-]*[a-z0-9])?$')
K8S_DETAIL_CACHE_TIMEOUT_DEFAULT = 86400
K8S_DETAIL_CACHE_SCHEMA_VERSION = 'v4'
K8S_DISCOVERABLE_WORKLOAD_KINDS = (
    ('Deployment', 'list_namespaced_deployment'),
    ('StatefulSet', 'list_namespaced_stateful_set'),
    ('DaemonSet', 'list_namespaced_daemon_set'),
)
ONCALL_ROTATION_TIMEZONE = ZoneInfo('Asia/Shanghai')
ONCALL_ROTATION_EPOCH = datetime(2024, 1, 1, tzinfo=ONCALL_ROTATION_TIMEZONE)


def _k8s_detail_cache_timeout():
    try:
        timeout = int(getattr(
            settings,
            'K8S_DETAIL_CACHE_TIMEOUT_SECONDS',
            K8S_DETAIL_CACHE_TIMEOUT_DEFAULT,
        ))
    except (TypeError, ValueError):
        return K8S_DETAIL_CACHE_TIMEOUT_DEFAULT
    return timeout if timeout > 0 else K8S_DETAIL_CACHE_TIMEOUT_DEFAULT


def safe_k8s_namespace(value, fallback=''):
    namespace = (value or '').strip().lower()
    if namespace and len(namespace) <= 63 and K8S_NAMESPACE_PATTERN.match(namespace):
        return namespace
    return fallback


def _safe_k8s_error(exc, fallback='Kubernetes API 请求失败'):
    error_type = exc.__class__.__name__[:60]
    status = getattr(exc, 'status', None)
    reason = getattr(exc, 'reason', '')
    reason = re.sub(r'[\r\n\t]+', ' ', str(reason or '')).strip()
    if re.search(r'(?i)(token|certificate|authorization|kubeconfig|password|secret)', reason):
        reason = ''
    parts = [fallback]
    if status:
        parts.append('状态码 %s' % str(status)[:12])
    if reason:
        parts.append(reason[:120])
    elif error_type:
        parts.append(error_type)
    return '：'.join(parts)[:260]


def _k8s_temp_config(kubeconfig_text):
    descriptor, path = tempfile.mkstemp(prefix='devops-kube-', suffix='.yaml')
    os.chmod(path, 0o600)
    try:
        with os.fdopen(descriptor, 'w') as handle:
            handle.write(kubeconfig_text)
    except Exception:
        try:
            os.close(descriptor)
        except OSError:
            pass
        try:
            os.unlink(path)
        except OSError:
            pass
        raise
    return path


def _safe_k8s_workload_name(value):
    if not isinstance(value, str):
        return ''
    name = (value or '').strip()
    if name and len(name) <= 253 and K8S_WORKLOAD_NAME_PATTERN.match(name):
        return name
    return ''


def _workload_replica_summary(item, kind):
    spec = getattr(item, 'spec', None)
    status = getattr(item, 'status', None)
    if kind == K8sWorkloadServiceMapping.KIND_DAEMON_SET:
        desired = getattr(status, 'desired_number_scheduled', 0) or 0
        ready = getattr(status, 'number_ready', 0) or 0
    else:
        desired = getattr(spec, 'replicas', 0) or 0
        ready = getattr(status, 'ready_replicas', 0) or 0
    try:
        desired = max(0, int(desired))
    except (TypeError, ValueError):
        desired = 0
    try:
        ready = max(0, int(ready))
    except (TypeError, ValueError):
        ready = 0
    return ready, desired


def discover_k8s_service_candidates(cluster, namespace, timeout=8):
    """Read only the minimum workload identity needed for service association."""
    selected_namespace = safe_k8s_namespace(namespace) if isinstance(namespace, str) else ''
    result = {'ok': False, 'message': '', 'candidates': []}
    if not isinstance(cluster, K8sCluster):
        result['message'] = '集群参数无效'
        return result
    if not selected_namespace or selected_namespace != namespace:
        result['message'] = '命名空间无效'
        return result
    kubeconfig = cluster.decrypted_kubeconfig or ''
    if not kubeconfig:
        result['message'] = 'kubeconfig 无法解密或为空'
        return result
    try:
        from kubernetes import client, config
    except ImportError:
        result['message'] = '缺少 kubernetes Python 依赖，无法发现工作负载'
        return result

    path = ''
    api_client = None
    try:
        path = _k8s_temp_config(kubeconfig)
        api_client = config.new_client_from_config(config_file=path)
        apps_api = client.AppsV1Api(api_client)
        candidates = []
        for kind, method_name in K8S_DISCOVERABLE_WORKLOAD_KINDS:
            response = getattr(apps_api, method_name)(
                namespace=selected_namespace,
                _request_timeout=timeout,
            )
            for item in getattr(response, 'items', []) or []:
                name = _safe_k8s_workload_name(_k8s_name(item))
                if not name:
                    continue
                ready, desired = _workload_replica_summary(item, kind)
                candidates.append({
                    'cluster_id': cluster.id,
                    'cluster_name': cluster.name,
                    'namespace': selected_namespace,
                    'workload_kind': kind,
                    'workload_name': name,
                    'status': '运行中' if desired > 0 and ready == desired else '异常',
                    'replicas': '%s / %s' % (ready, desired),
                    'mapped_service_id': None,
                    'mapped_service_name': '',
                })
        mappings = K8sWorkloadServiceMapping.objects.filter(
            cluster=cluster,
            namespace=selected_namespace,
        ).select_related('service')
        mappings_by_identity = {
            (mapping.workload_kind, mapping.workload_name): mapping
            for mapping in mappings
        }
        for candidate in candidates:
            mapping = mappings_by_identity.get((
                candidate['workload_kind'], candidate['workload_name'],
            ))
            if mapping:
                candidate['mapped_service_id'] = mapping.service_id
                candidate['mapped_service_name'] = mapping.service.name
        candidates.sort(key=lambda item: (
            item['workload_kind'], item['workload_name'],
        ))
        result['ok'] = True
        result['message'] = '工作负载发现成功'
        result['candidates'] = candidates
    except Exception as exc:
        result['message'] = _safe_k8s_error(exc, '工作负载发现失败')
    finally:
        close = getattr(api_client, 'close', None)
        if callable(close):
            try:
                close()
            except Exception:
                pass
        if path:
            try:
                os.unlink(path)
            except OSError:
                pass
    return result


def associate_k8s_workload_service(service, cluster, namespace, workload_kind, workload_name):
    """Create one deliberate mapping without changing service hosts or policy."""
    if not isinstance(service, ServiceCatalog) or not isinstance(cluster, K8sCluster):
        return {'ok': False, 'code': 'invalid_target', 'message': '服务或集群参数无效'}
    selected_namespace = safe_k8s_namespace(namespace) if isinstance(namespace, str) else ''
    name = _safe_k8s_workload_name(workload_name)
    kinds = dict(K8S_DISCOVERABLE_WORKLOAD_KINDS)
    if not selected_namespace or selected_namespace != namespace:
        return {'ok': False, 'code': 'invalid_namespace', 'message': '命名空间无效'}
    if not isinstance(workload_kind, str) or workload_kind not in kinds or not name:
        return {'ok': False, 'code': 'invalid_workload', 'message': '工作负载类型或名称无效'}
    lookup = {
        'cluster': cluster,
        'namespace': selected_namespace,
        'workload_kind': workload_kind,
        'workload_name': name,
    }
    try:
        with transaction.atomic():
            mapping = K8sWorkloadServiceMapping.objects.select_for_update().filter(**lookup).first()
            if mapping:
                if mapping.service_id == service.id:
                    return {
                        'ok': True, 'code': 'already_associated',
                        'message': '工作负载已关联到该服务', 'mapping': mapping,
                    }
                return {
                    'ok': False, 'code': 'mapping_conflict',
                    'message': '工作负载已关联到其他服务',
                }
            mapping = K8sWorkloadServiceMapping.objects.create(service=service, **lookup)
    except IntegrityError:
        # A concurrent association may have won the unique mapping key.
        mapping = K8sWorkloadServiceMapping.objects.filter(**lookup).first()
        if mapping and mapping.service_id == service.id:
            return {
                'ok': True, 'code': 'already_associated',
                'message': '工作负载已关联到该服务', 'mapping': mapping,
            }
        return {'ok': False, 'code': 'mapping_conflict', 'message': '工作负载已关联到其他服务'}
    return {'ok': True, 'code': 'created', 'message': '工作负载已关联到服务', 'mapping': mapping}


def associate_k8s_service_candidate(service, candidate):
    """Map a candidate after the caller has verified it via fresh discovery.

    This low-level guard intentionally does not issue a Kubernetes request. UI
    callers should use ``discover_and_associate_k8s_service_candidate`` so a
    stale or fabricated candidate cannot be associated.
    """
    candidate = candidate if isinstance(candidate, dict) else {}
    try:
        cluster_id = int(candidate.get('cluster_id'))
    except (TypeError, ValueError):
        return {'ok': False, 'code': 'invalid_target', 'message': '服务或集群参数无效'}
    cluster = K8sCluster.objects.filter(id=cluster_id).first()
    return associate_k8s_workload_service(
        service,
        cluster,
        candidate.get('namespace'),
        candidate.get('workload_kind'),
        candidate.get('workload_name'),
    )


def discover_and_associate_k8s_service_candidate(
        service, cluster, namespace, workload_kind, workload_name, timeout=8):
    """Verify a selected workload still exists, then associate it to a service."""
    discovered = discover_k8s_service_candidates(cluster, namespace, timeout=timeout)
    if not discovered.get('ok'):
        return {
            'ok': False, 'code': 'discovery_failed',
            'message': discovered.get('message') or '工作负载发现失败',
        }
    candidate = next((item for item in discovered['candidates'] if (
        item.get('workload_kind') == workload_kind
        and item.get('workload_name') == workload_name
        and item.get('namespace') == namespace
        and item.get('cluster_id') == cluster.id
    )), None)
    if not candidate:
        return {
            'ok': False, 'code': 'candidate_not_found',
            'message': '所选工作负载不在当前发现结果中',
        }
    return associate_k8s_service_candidate(service, candidate)



# Keep the historical service import surface, including the patchable factory
# used by callers and regression tests, while the rule implementation lives in
# its focused module.
_prometheus_rule_custom_objects_api = _prometheus_rules._prometheus_rule_custom_objects_api
normalize_prometheus_rule_resource_version = _prometheus_rules.normalize_prometheus_rule_resource_version


def list_prometheus_rules(cluster, timeout=8):
    return _prometheus_rules.list_prometheus_rules(
        cluster, timeout=timeout, api_factory=_prometheus_rule_custom_objects_api,
    )


def get_prometheus_rule(cluster, namespace, name, timeout=8):
    return _prometheus_rules.get_prometheus_rule(
        cluster, namespace, name, timeout=timeout,
        api_factory=_prometheus_rule_custom_objects_api,
    )


def replace_prometheus_rule(cluster, namespace, name, yaml_text, timeout=8):
    return _prometheus_rules.replace_prometheus_rule(
        cluster, namespace, name, yaml_text, timeout=timeout,
        api_factory=_prometheus_rule_custom_objects_api,
    )


def create_prometheus_rule(cluster, yaml_text, timeout=8):
    return _prometheus_rules.create_prometheus_rule(
        cluster, yaml_text, timeout=timeout,
        api_factory=_prometheus_rule_custom_objects_api,
    )


def delete_prometheus_rule(cluster, namespace, name, resource_version, timeout=8):
    return _prometheus_rules.delete_prometheus_rule(
        cluster, namespace, name, resource_version, timeout=timeout,
        api_factory=_prometheus_rule_custom_objects_api,
    )


def _k8s_created_at(item):
    value = getattr(getattr(item, 'metadata', None), 'creation_timestamp', None)
    return value.strftime('%Y/%m/%d %H:%M:%S') if value else '-'


def _k8s_name(item):
    return getattr(getattr(item, 'metadata', None), 'name', None) or '-'


def _k8s_namespace(item, default='-'):
    return getattr(getattr(item, 'metadata', None), 'namespace', None) or default


def _k8s_labels(item):
    labels = getattr(getattr(item, 'metadata', None), 'labels', None) or {}
    parts = []
    for key, value in sorted(labels.items()):
        safe_key = re.sub(r'[\r\n\t]+', ' ', str(key or '')).strip()[:160]
        safe_value = re.sub(r'[\r\n\t]+', ' ', str(value or '')).strip()[:160]
        if safe_key:
            parts.append('%s=%s' % (safe_key, safe_value) if safe_value else safe_key)
    return ', '.join(parts) or '-'


def _k8s_annotations(item):
    annotations = getattr(getattr(item, 'metadata', None), 'annotations', None) or {}
    parts = []
    for key, value in sorted(annotations.items()):
        safe_key = re.sub(r'[\r\n\t]+', ' ', str(key or '')).strip()[:160]
        safe_value = re.sub(r'[\r\n\t]+', ' ', str(value or '')).strip()[:500]
        if safe_key:
            parts.append('%s=%s' % (safe_key, safe_value) if safe_value else safe_key)
    return ', '.join(parts) or '-'


def _k8s_node_ip(item):
    addresses = getattr(getattr(item, 'status', None), 'addresses', None) or []
    address_map = {
        getattr(address, 'type', ''): getattr(address, 'address', '')
        for address in addresses
        if getattr(address, 'address', '')
    }
    return address_map.get('InternalIP') or address_map.get('ExternalIP') or address_map.get('Hostname') or '-'


def _k8s_image(template):
    spec = getattr(template, 'spec', None)
    containers = getattr(spec, 'containers', None) or []
    return getattr(containers[0], 'image', None) or '-' if containers else '-'


def _k8s_cronjob_image(item):
    job_template = getattr(getattr(item, 'spec', None), 'job_template', None)
    job_spec = getattr(job_template, 'spec', None)
    return _k8s_image(getattr(job_spec, 'template', None))


def _k8s_cpu_millicores(value):
    text = str(value or '0').strip()
    multipliers = {'n': Decimal('0.000001'), 'u': Decimal('0.001'), 'm': Decimal('1')}
    suffix = text[-1:] if text else ''
    try:
        if suffix in multipliers:
            return Decimal(text[:-1] or '0') * multipliers[suffix]
        return Decimal(text) * Decimal('1000')
    except (InvalidOperation, ValueError):
        return Decimal('0')


def _k8s_memory_bytes(value):
    text = str(value or '0').strip()
    units = {
        'Ki': Decimal(1024), 'Mi': Decimal(1024 ** 2), 'Gi': Decimal(1024 ** 3),
        'Ti': Decimal(1024 ** 4), 'K': Decimal(1000), 'M': Decimal(1000 ** 2),
        'G': Decimal(1000 ** 3), 'T': Decimal(1000 ** 4),
    }
    try:
        for suffix, multiplier in units.items():
            if text.endswith(suffix):
                return Decimal(text[:-len(suffix)] or '0') * multiplier
        return Decimal(text)
    except (InvalidOperation, ValueError):
        return Decimal('0')


def _format_k8s_cpu(millicores):
    cores = Decimal(millicores or 0) / Decimal('1000')
    return ('%.2f' % cores).rstrip('0').rstrip('.') + ' 核'


def _format_k8s_memory(byte_count):
    gib = Decimal(byte_count or 0) / Decimal(1024 ** 3)
    return ('%.2f' % gib).rstrip('0').rstrip('.') + ' GiB'


def summarize_k8s_nodes(items):
    cpu_capacity = Decimal('0')
    cpu_allocatable = Decimal('0')
    memory_capacity = Decimal('0')
    memory_allocatable = Decimal('0')
    ready_nodes = 0
    nodes = list(items or [])
    for item in nodes:
        status = getattr(item, 'status', None)
        capacity = getattr(status, 'capacity', None) or {}
        allocatable = getattr(status, 'allocatable', None) or {}
        cpu_capacity += _k8s_cpu_millicores(capacity.get('cpu'))
        cpu_allocatable += _k8s_cpu_millicores(allocatable.get('cpu'))
        memory_capacity += _k8s_memory_bytes(capacity.get('memory'))
        memory_allocatable += _k8s_memory_bytes(allocatable.get('memory'))
        conditions = getattr(status, 'conditions', None) or []
        if any(getattr(condition, 'type', '') == 'Ready' and str(getattr(condition, 'status', '')).lower() == 'true' for condition in conditions):
            ready_nodes += 1
    return {
        'node_count': len(nodes),
        'ready_nodes': ready_nodes,
        'cpu_capacity': _format_k8s_cpu(cpu_capacity),
        'cpu_allocatable': _format_k8s_cpu(cpu_allocatable),
        'memory_capacity': _format_k8s_memory(memory_capacity),
        'memory_allocatable': _format_k8s_memory(memory_allocatable),
    }


def safe_k8s_resource(resource):
    return {key: resource.get(key) for key in K8S_SAFE_RESOURCE_FIELDS if key in resource}


def normalize_k8s_resource_name(name, strip_generated_suffixes=True):
    normalized = re.sub(r'[^a-z0-9]+', '-', (name or '').lower()).strip('-')
    if not strip_generated_suffixes:
        return normalized
    parts = [part for part in normalized.split('-') if part]
    while len(parts) > 1:
        suffix = parts[-1]
        if suffix.isdigit() or (len(suffix) == 5 and re.search(r'[a-z]', suffix) and re.search(r'\d', suffix)):
            parts.pop()
            continue
        if re.match(r'^[a-f0-9]{8,12}$', suffix):
            parts.pop()
            continue
        break
    return '-'.join(parts)


def _k8s_resources_match(primary, related, related_key):
    primary_namespace = (primary.get('namespace') or '-').strip()
    related_namespace = (related.get('namespace') or '-').strip()
    if related_namespace != '-' and primary_namespace != related_namespace:
        return False
    primary_name = normalize_k8s_resource_name(primary.get('name'), False)
    related_name = normalize_k8s_resource_name(related.get('name'), related_key == 'pods')
    if not primary_name or not related_name:
        return False
    if primary_name == related_name:
        return True
    if related_key == 'services':
        return related_name.startswith(primary_name + '-')
    return related_name.startswith(primary_name + '-') or primary_name.startswith(related_name + '-')


def build_k8s_resource_matches(resources):
    resources = resources or {}
    groups = []
    for primary_key in K8S_PRIMARY_RESOURCE_KEYS:
        for primary_resource in resources.get(primary_key, []) or []:
            primary = safe_k8s_resource(primary_resource)
            related_groups = {}
            for related_key in K8S_RELATED_RESOURCE_KEYS:
                related_groups[related_key] = [
                    safe_k8s_resource(item)
                    for item in resources.get(related_key, []) or []
                    if _k8s_resources_match(primary, item, related_key)
                ]
            search_parts = list(primary.values())
            for items in related_groups.values():
                for item in items:
                    search_parts.extend(item.values())
            groups.append({
                'name': primary.get('name') or '-',
                'namespace': primary.get('namespace') or '-',
                'status': primary.get('status') or '-',
                'primary': primary,
                'resources': related_groups,
                'resource_count': 1 + sum(len(items) for items in related_groups.values()),
                'search_text': ' '.join(str(value) for value in search_parts if value).lower(),
            })
    return groups


def load_k8s_namespaces(kubeconfig_text, timeout=5):
    result = {'ok': False, 'message': '', 'namespaces': []}
    if not kubeconfig_text:
        result['message'] = 'kubeconfig 无法解密或为空'
        return result
    try:
        from kubernetes import client, config
    except ImportError:
        result['message'] = '缺少 kubernetes Python 依赖，无法读取命名空间'
        return result
    path = ''
    try:
        path = _k8s_temp_config(kubeconfig_text)
        api_client = config.new_client_from_config(config_file=path)
        response = client.CoreV1Api(api_client).list_namespace(_request_timeout=timeout)
        for item in getattr(response, 'items', []) or []:
            name = safe_k8s_namespace(_k8s_name(item))
            if name:
                result['namespaces'].append({
                    'name': name,
                    'status': getattr(getattr(item, 'status', None), 'phase', None) or '-',
                    'labels': _k8s_labels(item),
                    'created_at': _k8s_created_at(item),
                })
        result['namespaces'].sort(key=lambda item: item['name'])
        result['ok'] = True
        result['message'] = '命名空间读取成功'
    except Exception as exc:
        result['message'] = _safe_k8s_error(exc, '命名空间读取失败')
    finally:
        if path:
            try:
                os.unlink(path)
            except OSError:
                pass
    return result


def load_k8s_cluster_overview(kubeconfig_text, namespace='default', timeout=5):
    namespace = safe_k8s_namespace(namespace, 'default')
    overview = {
        'ok': False, 'message': '', 'version': '', 'namespace': namespace,
        'resources': {}, 'resource_errors': {}, 'resource_matches': [],
        'cluster_capacity': summarize_k8s_nodes([]),
    }
    if not kubeconfig_text:
        overview['message'] = 'kubeconfig 无法解密或为空'
        return overview
    try:
        from kubernetes import client, config
    except ImportError:
        overview['message'] = '缺少 kubernetes Python 依赖，无法读取集群信息'
        return overview
    path = ''
    try:
        path = _k8s_temp_config(kubeconfig_text)
        api_client = config.new_client_from_config(config_file=path)
        version = client.VersionApi(api_client).get_code(_request_timeout=timeout)
        overview['version'] = getattr(version, 'git_version', '') or 'unknown'
        apps_api = client.AppsV1Api(api_client)
        batch_api = client.BatchV1Api(api_client)
        cron_api_class = getattr(client, 'BatchV1beta1Api', client.BatchV1Api)
        cron_api = cron_api_class(api_client)
        core_api = client.CoreV1Api(api_client)
        networking_api_class = getattr(client, 'NetworkingV1Api', None) or getattr(client, 'ExtensionsV1beta1Api', None)
        networking_api = networking_api_class(api_client) if networking_api_class else None
        storage_api_class = getattr(client, 'StorageV1Api', None)
        storage_api = storage_api_class(api_client) if storage_api_class else None

        def add_resource(key, loader, mapper):
            try:
                response = loader()
                overview['resources'][key] = [safe_k8s_resource(mapper(item)) for item in getattr(response, 'items', []) or []]
            except Exception as exc:
                overview['resources'][key] = []
                overview['resource_errors'][key] = _safe_k8s_error(exc, '%s 读取失败' % key)

        def replica_workload(item, kind):
            spec = getattr(item, 'spec', None)
            status = getattr(item, 'status', None)
            desired = getattr(spec, 'replicas', None) or 0
            ready = getattr(status, 'ready_replicas', None) or 0
            return with_workload_metadata({'kind': kind, 'name': _k8s_name(item), 'status': '运行中' if desired > 0 and ready == desired else '异常', 'replicas': '%s / %s' % (ready, desired), 'namespace': _k8s_namespace(item, namespace), 'created_at': _k8s_created_at(item), 'detail': _k8s_image(getattr(spec, 'template', None))}, item)

        def with_workload_metadata(resource, item):
            resource['labels'] = _k8s_labels(item)
            resource['annotations'] = _k8s_annotations(item)
            return resource

        add_resource('deployments', lambda: apps_api.list_namespaced_deployment(namespace=namespace, _request_timeout=timeout), lambda item: replica_workload(item, 'Deployment'))
        add_resource('statefulsets', lambda: apps_api.list_namespaced_stateful_set(namespace=namespace, _request_timeout=timeout), lambda item: replica_workload(item, 'StatefulSet'))
        add_resource('daemonsets', lambda: apps_api.list_namespaced_daemon_set(namespace=namespace, _request_timeout=timeout), lambda item: with_workload_metadata({'kind': 'DaemonSet', 'name': _k8s_name(item), 'status': '运行中' if (getattr(item.status, 'desired_number_scheduled', 0) or 0) > 0 and (getattr(item.status, 'number_ready', 0) or 0) == (getattr(item.status, 'desired_number_scheduled', 0) or 0) else '异常', 'replicas': '%s / %s' % (getattr(item.status, 'number_ready', 0) or 0, getattr(item.status, 'desired_number_scheduled', 0) or 0), 'namespace': _k8s_namespace(item, namespace), 'created_at': _k8s_created_at(item), 'detail': _k8s_image(getattr(item.spec, 'template', None))}, item))
        add_resource('jobs', lambda: batch_api.list_namespaced_job(namespace=namespace, _request_timeout=timeout), lambda item: with_workload_metadata({'kind': 'Job', 'name': _k8s_name(item), 'status': '完成' if getattr(item.status, 'succeeded', 0) else ('运行中' if getattr(item.status, 'active', 0) else '异常'), 'replicas': '%s / %s' % (getattr(item.status, 'succeeded', 0) or 0, getattr(item.spec, 'completions', 0) or 1), 'namespace': _k8s_namespace(item, namespace), 'created_at': _k8s_created_at(item), 'detail': _k8s_image(getattr(getattr(item, 'spec', None), 'template', None))}, item))
        add_resource('cronjobs', lambda: cron_api.list_namespaced_cron_job(namespace=namespace, _request_timeout=timeout), lambda item: with_workload_metadata({'kind': 'CronJob', 'name': _k8s_name(item), 'status': '暂停' if getattr(item.spec, 'suspend', False) else '启用', 'replicas': '-', 'namespace': _k8s_namespace(item, namespace), 'created_at': _k8s_created_at(item), 'detail': _k8s_cronjob_image(item)}, item))
        add_resource('pods', lambda: core_api.list_namespaced_pod(namespace=namespace, _request_timeout=timeout), lambda item: {'kind': 'Pod', 'name': _k8s_name(item), 'status': getattr(item.status, 'phase', None) or '-', 'replicas': '-', 'namespace': _k8s_namespace(item, namespace), 'created_at': _k8s_created_at(item), 'detail': getattr(item.spec, 'node_name', None) or '-'})
        try:
            node_response = core_api.list_node(_request_timeout=timeout)
            node_items = list(getattr(node_response, 'items', []) or [])
            overview['cluster_capacity'] = summarize_k8s_nodes(node_items)

            def node_resource(item):
                metadata = getattr(item, 'metadata', None)
                labels = getattr(metadata, 'labels', None) or {}
                roles = sorted(filter(None, [
                    key.split('node-role.kubernetes.io/', 1)[1] or 'worker'
                    for key in labels
                    if key.startswith('node-role.kubernetes.io/')
                ])) or ['worker']
                status = getattr(item, 'status', None)
                conditions = getattr(status, 'conditions', None) or []
                ready = any(getattr(condition, 'type', '') == 'Ready' and str(getattr(condition, 'status', '')).lower() == 'true' for condition in conditions)
                node_info = getattr(status, 'node_info', None)
                kubelet = getattr(node_info, 'kubelet_version', None) or '-'
                return {
                    'kind': 'Node', 'name': _k8s_name(item), 'status': 'Ready' if ready else 'NotReady',
                    'replicas': '-', 'namespace': '-', 'created_at': _k8s_created_at(item),
                    'ip_address': _k8s_node_ip(item),
                    'detail': '%s | Kubelet %s' % (', '.join(roles), kubelet),
                }

            overview['resources']['nodes'] = [safe_k8s_resource(node_resource(item)) for item in node_items]
        except Exception as exc:
            overview['resources']['nodes'] = []
            overview['resource_errors']['nodes'] = _safe_k8s_error(exc, 'nodes 读取失败')
        add_resource('services', lambda: core_api.list_namespaced_service(namespace=namespace, _request_timeout=timeout), lambda item: {'kind': 'Service', 'name': _k8s_name(item), 'status': getattr(item.spec, 'type', None) or '-', 'replicas': '-', 'namespace': _k8s_namespace(item, namespace), 'created_at': _k8s_created_at(item), 'detail': getattr(item.spec, 'cluster_ip', None) or '-'})
        add_resource('ingresses', lambda: networking_api.list_namespaced_ingress(namespace=namespace, _request_timeout=timeout), lambda item: {'kind': 'Ingress', 'name': _k8s_name(item), 'status': '可用' if getattr(item.spec, 'rules', None) else '-', 'replicas': '-', 'namespace': _k8s_namespace(item, namespace), 'created_at': _k8s_created_at(item), 'detail': ', '.join(filter(None, [getattr(rule, 'host', None) for rule in (getattr(item.spec, 'rules', None) or [])])) or '-'})
        add_resource('configmaps', lambda: core_api.list_namespaced_config_map(namespace=namespace, _request_timeout=timeout), lambda item: {'kind': 'ConfigMap', 'name': _k8s_name(item), 'status': '-', 'replicas': '-', 'namespace': _k8s_namespace(item, namespace), 'created_at': _k8s_created_at(item), 'detail': '%s keys' % len(getattr(item, 'data', None) or {})})
        add_resource('secrets', lambda: core_api.list_namespaced_secret(namespace=namespace, _request_timeout=timeout), lambda item: {'kind': 'Secret', 'name': _k8s_name(item), 'status': getattr(item, 'type', None) or '-', 'replicas': '-', 'namespace': _k8s_namespace(item, namespace), 'created_at': _k8s_created_at(item), 'detail': '受保护数据'})
        add_resource('persistentvolumeclaims', lambda: core_api.list_namespaced_persistent_volume_claim(namespace=namespace, _request_timeout=timeout), lambda item: {'kind': 'PVC', 'name': _k8s_name(item), 'status': getattr(item.status, 'phase', None) or '-', 'replicas': '-', 'namespace': _k8s_namespace(item, namespace), 'created_at': _k8s_created_at(item), 'detail': getattr(item.spec, 'storage_class_name', None) or '-'})
        add_resource('persistentvolumes', lambda: core_api.list_persistent_volume(_request_timeout=timeout), lambda item: {'kind': 'PV', 'name': _k8s_name(item), 'status': getattr(getattr(item, 'status', None), 'phase', None) or '-', 'replicas': '-', 'namespace': '-', 'created_at': _k8s_created_at(item), 'detail': getattr(getattr(item, 'spec', None), 'storage_class_name', None) or '-'})
        add_resource('storageclasses', lambda: storage_api.list_storage_class(_request_timeout=timeout), lambda item: {'kind': 'StorageClass', 'name': _k8s_name(item), 'status': '可用', 'replicas': '-', 'namespace': '-', 'created_at': _k8s_created_at(item), 'detail': getattr(item, 'provisioner', None) or '-'})
        overview['resource_matches'] = build_k8s_resource_matches(overview['resources'])
        overview['ok'] = True
        overview['message'] = '集群信息读取成功'
    except Exception as exc:
        overview['message'] = _safe_k8s_error(exc, '集群信息读取失败')
    finally:
        if path:
            try:
                os.unlink(path)
            except OSError:
                pass
    return overview


def k8s_detail_cache_key(cluster_id, kubeconfig_text, schema_version=None):
    fingerprint = hashlib.sha256((kubeconfig_text or '').encode('utf-8')).hexdigest()
    return 'devops:k8s-detail:%s:%s:%s' % (
        schema_version or K8S_DETAIL_CACHE_SCHEMA_VERSION,
        cluster_id,
        fingerprint,
    )


def clear_k8s_detail_cache(cluster_id, kubeconfig_text):
    cache.delete(k8s_detail_cache_key(cluster_id, kubeconfig_text))
    cache.delete(k8s_detail_cache_key(cluster_id, kubeconfig_text, 'v3'))


def load_cached_k8s_cluster_detail(cluster_id, kubeconfig_text, namespace='default', refresh=False, timeout=5):
    selected = safe_k8s_namespace(namespace, 'default')
    key = k8s_detail_cache_key(cluster_id, kubeconfig_text)
    cached = cache.get(key)
    if not isinstance(cached, dict):
        cached = None
    legacy_cached = cache.get(k8s_detail_cache_key(cluster_id, kubeconfig_text, 'v3'))
    if not isinstance(legacy_cached, dict):
        legacy_cached = None
    cached_namespace_result = (cached or {}).get('namespace_result') or {}
    legacy_namespace_result = (legacy_cached or {}).get('namespace_result') or {}
    if not cached_namespace_result.get('ok') and legacy_namespace_result.get('ok'):
        cached_namespace_result = legacy_namespace_result
    namespace_cache_valid = bool(
        isinstance(cached_namespace_result, dict)
        and cached_namespace_result.get('ok')
        and isinstance(cached_namespace_result.get('namespaces'), list)
    )
    current_overviews = dict((cached or {}).get('overviews') or {})
    overviews = dict((legacy_cached or {}).get('overviews') or {})
    overviews.update(current_overviews)
    cluster_scope_source = next((
        item for item in overviews.values()
        if 'cluster_capacity' in item and 'nodes' in (item.get('resources') or {})
    ), None)
    if cluster_scope_source:
        source_resources = cluster_scope_source.get('resources') or {}
        for overview_namespace, overview_item in list(overviews.items()):
            merged_overview = dict(overview_item)
            merged_resources = dict(merged_overview.get('resources') or {})
            for resource_key in ('nodes', 'persistentvolumes', 'storageclasses'):
                if resource_key not in merged_resources and resource_key in source_resources:
                    merged_resources[resource_key] = source_resources[resource_key]
            merged_overview['resources'] = merged_resources
            if 'cluster_capacity' not in merged_overview:
                merged_overview['cluster_capacity'] = cluster_scope_source['cluster_capacity']
            overviews[overview_namespace] = merged_overview
    cached_overview = overviews.get(selected) or {}
    cached_workload_rows = [
        row
        for resource_key in K8S_PRIMARY_RESOURCE_KEYS
        for row in (cached_overview.get('resources') or {}).get(resource_key, []) or []
    ]
    workload_metadata_valid = all(
        'labels' in row and 'annotations' in row
        for row in cached_workload_rows
    )
    overview_cache_valid = bool(
        cached_overview.get('ok')
        and workload_metadata_valid
        and (
            selected in current_overviews
            or (
                'cluster_capacity' in cached_overview
                and 'nodes' in (cached_overview.get('resources') or {})
            )
        )
    )
    if not refresh and namespace_cache_valid and overview_cache_valid:
        return {
            'overview': overviews[selected],
            'namespace_result': cached_namespace_result,
            'from_cache': True,
        }

    if refresh or not namespace_cache_valid:
        loaded_namespace_result = load_k8s_namespaces(kubeconfig_text, timeout=timeout)
        namespace_result = (
            loaded_namespace_result if loaded_namespace_result.get('ok')
            else cached_namespace_result or loaded_namespace_result
        )
    else:
        namespace_result = cached_namespace_result
    if refresh or not overview_cache_valid:
        loaded_overview = load_k8s_cluster_overview(kubeconfig_text, selected, timeout=timeout)
        if loaded_overview.get('ok') or not cached_overview.get('ok'):
            overviews[selected] = loaded_overview
        else:
            preserved_overview = dict(cached_overview)
            preserved_overview['ok'] = False
            preserved_overview['message'] = loaded_overview.get('message') or '集群信息刷新失败，继续显示已有缓存'
            overviews[selected] = preserved_overview
    cache.set(
        key,
        {'namespace_result': namespace_result, 'overviews': overviews},
        _k8s_detail_cache_timeout(),
    )
    return {
        'overview': overviews[selected],
        'namespace_result': namespace_result,
        'from_cache': False,
    }


def _k8s_pod_quantity(pod, field, resource_name, parser):
    spec = getattr(pod, 'spec', None)

    def container_value(container):
        resources = getattr(container, 'resources', None)
        values = getattr(resources, field, None) or {}
        return parser(values.get(resource_name))

    regular_total = sum(
        (container_value(container) for container in (getattr(spec, 'containers', None) or [])),
        Decimal('0'),
    )
    init_values = [
        container_value(container)
        for container in (getattr(spec, 'init_containers', None) or [])
    ]
    init_max = max(init_values) if init_values else Decimal('0')
    return max(regular_total, init_max)


def k8s_node_detail_cache_key(cluster_id, kubeconfig_text, node_name):
    fingerprint = hashlib.sha256((kubeconfig_text or '').encode('utf-8')).hexdigest()
    node_fingerprint = hashlib.sha256((node_name or '').encode('utf-8')).hexdigest()[:24]
    return 'devops:k8s-node-detail:v1:%s:%s:%s' % (cluster_id, fingerprint, node_fingerprint)


def load_k8s_node_detail(kubeconfig_text, node_name, timeout=8):
    result = {
        'ok': False,
        'message': '',
        'metrics_message': '',
        'node': {},
        'summary': {},
        'pods': [],
    }
    if not kubeconfig_text:
        result['message'] = 'kubeconfig 无法解密或为空'
        return result
    try:
        from kubernetes import client, config
    except ImportError:
        result['message'] = '缺少 kubernetes Python 依赖，无法读取节点详情'
        return result
    path = ''
    try:
        path = _k8s_temp_config(kubeconfig_text)
        api_client = config.new_client_from_config(config_file=path)
        core_api = client.CoreV1Api(api_client)
        node = core_api.read_node(name=node_name, _request_timeout=timeout)
        pod_response = core_api.list_pod_for_all_namespaces(
            field_selector='spec.nodeName=%s' % node_name,
            _request_timeout=timeout,
        )
        pods = list(getattr(pod_response, 'items', []) or [])
        status = getattr(node, 'status', None)
        capacity = getattr(status, 'capacity', None) or {}
        allocatable = getattr(status, 'allocatable', None) or {}
        conditions = getattr(status, 'conditions', None) or []
        ready = any(
            getattr(condition, 'type', '') == 'Ready'
            and str(getattr(condition, 'status', '')).lower() == 'true'
            for condition in conditions
        )
        metadata = getattr(node, 'metadata', None)
        labels = getattr(metadata, 'labels', None) or {}
        roles = sorted(filter(None, [
            key.split('node-role.kubernetes.io/', 1)[1] or 'worker'
            for key in labels
            if key.startswith('node-role.kubernetes.io/')
        ])) or ['worker']
        node_info = getattr(status, 'node_info', None)

        cpu_requests = Decimal('0')
        cpu_limits = Decimal('0')
        memory_requests = Decimal('0')
        memory_limits = Decimal('0')
        pod_rows = []
        for pod in pods:
            pod_cpu_request = _k8s_pod_quantity(pod, 'requests', 'cpu', _k8s_cpu_millicores)
            pod_cpu_limit = _k8s_pod_quantity(pod, 'limits', 'cpu', _k8s_cpu_millicores)
            pod_memory_request = _k8s_pod_quantity(pod, 'requests', 'memory', _k8s_memory_bytes)
            pod_memory_limit = _k8s_pod_quantity(pod, 'limits', 'memory', _k8s_memory_bytes)
            cpu_requests += pod_cpu_request
            cpu_limits += pod_cpu_limit
            memory_requests += pod_memory_request
            memory_limits += pod_memory_limit
            pod_status = getattr(pod, 'status', None)
            pod_rows.append({
                'name': _k8s_name(pod),
                'namespace': _k8s_namespace(pod),
                'status': getattr(pod_status, 'phase', None) or '-',
                'pod_ip': getattr(pod_status, 'pod_ip', None) or '-',
                'created_at': _k8s_created_at(pod),
                'cpu_request': _format_k8s_cpu(pod_cpu_request),
                'cpu_limit': _format_k8s_cpu(pod_cpu_limit),
                'memory_request': _format_k8s_memory(pod_memory_request),
                'memory_limit': _format_k8s_memory(pod_memory_limit),
            })

        cpu_usage = None
        memory_usage = None
        try:
            metrics_api = client.CustomObjectsApi(api_client)
            metrics = metrics_api.get_cluster_custom_object(
                group='metrics.k8s.io',
                version='v1beta1',
                plural='nodes',
                name=node_name,
                _request_timeout=timeout,
            )
            usage = (metrics or {}).get('usage') or {}
            cpu_usage = _k8s_cpu_millicores(usage.get('cpu'))
            memory_usage = _k8s_memory_bytes(usage.get('memory'))
        except Exception as exc:
            result['metrics_message'] = _safe_k8s_error(exc, '节点实时使用量读取失败')

        result['node'] = {
            'name': _k8s_name(node),
            'status': 'Ready' if ready else 'NotReady',
            'ip_address': _k8s_node_ip(node),
            'roles': ', '.join(roles),
            'created_at': _k8s_created_at(node),
            'kubelet_version': getattr(node_info, 'kubelet_version', None) or '-',
            'container_runtime': getattr(node_info, 'container_runtime_version', None) or '-',
            'os_image': getattr(node_info, 'os_image', None) or '-',
            'kernel_version': getattr(node_info, 'kernel_version', None) or '-',
            'architecture': getattr(node_info, 'architecture', None) or '-',
        }
        result['summary'] = {
            'cpu_total': _format_k8s_cpu(_k8s_cpu_millicores(capacity.get('cpu'))),
            'cpu_allocatable': _format_k8s_cpu(_k8s_cpu_millicores(allocatable.get('cpu'))),
            'cpu_usage': _format_k8s_cpu(cpu_usage) if cpu_usage is not None else '-',
            'cpu_request': _format_k8s_cpu(cpu_requests),
            'cpu_limit': _format_k8s_cpu(cpu_limits),
            'memory_total': _format_k8s_memory(_k8s_memory_bytes(capacity.get('memory'))),
            'memory_allocatable': _format_k8s_memory(_k8s_memory_bytes(allocatable.get('memory'))),
            'memory_usage': _format_k8s_memory(memory_usage) if memory_usage is not None else '-',
            'memory_request': _format_k8s_memory(memory_requests),
            'memory_limit': _format_k8s_memory(memory_limits),
            'pod_total': len(pod_rows),
        }
        result['pods'] = sorted(pod_rows, key=lambda item: (item['namespace'], item['name']))
        result['ok'] = True
        result['message'] = '节点详情读取成功'
    except Exception as exc:
        result['message'] = _safe_k8s_error(exc, '节点详情读取失败')
    finally:
        if path:
            try:
                os.unlink(path)
            except OSError:
                pass
    return result


def load_cached_k8s_node_detail(cluster_id, kubeconfig_text, node_name, refresh=False, timeout=8):
    key = k8s_node_detail_cache_key(cluster_id, kubeconfig_text, node_name)
    cached = cache.get(key)
    if not refresh and isinstance(cached, dict) and cached.get('ok'):
        result = dict(cached)
        result['from_cache'] = True
        return result

    loaded = load_k8s_node_detail(kubeconfig_text, node_name, timeout=timeout)
    if loaded.get('ok'):
        cache.set(key, loaded, _k8s_detail_cache_timeout())
        result = dict(loaded)
    elif isinstance(cached, dict) and cached.get('ok'):
        result = dict(cached)
        result['ok'] = False
        result['message'] = loaded.get('message') or '节点详情刷新失败，继续显示已有缓存'
    else:
        result = loaded
    result['from_cache'] = False
    return result


def test_k8s_cluster_connection(cluster, timeout=8):
    kubeconfig = cluster.decrypted_kubeconfig
    checked_at = timezone.now()
    if not kubeconfig:
        cluster.status = K8sCluster.STATUS_OFFLINE
        cluster.last_error = 'Kubeconfig 无法解密或为空'
        cluster.last_checked_at = checked_at
        cluster.save(update_fields=['status', 'last_error', 'last_checked_at', 'updated_at'])
        return False, cluster.last_error

    path = ''
    try:
        descriptor, path = tempfile.mkstemp(prefix='devops-kube-', suffix='.yaml')
        os.chmod(path, 0o600)
        with os.fdopen(descriptor, 'w') as handle:
            handle.write(kubeconfig)
        command = [
            'kubectl',
            '--kubeconfig', path,
            '--namespace', cluster.default_namespace or 'default',
            '--request-timeout=5s',
            'get',
            '--raw=/version',
        ]
        result = subprocess.run(
            command,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            universal_newlines=True,
            timeout=timeout,
            check=False,
        )
        if result.returncode == 0:
            success = True
            message = ''
        else:
            success = False
            message = 'Kubectl 连接失败（退出码 %s）' % result.returncode
    except FileNotFoundError:
        success = False
        message = '未找到 kubectl 命令'
    except subprocess.TimeoutExpired:
        success = False
        message = 'Kubernetes 连接测试超时'
    except (OSError, ValueError):
        success = False
        message = 'Kubernetes 连接测试执行失败'
    finally:
        if path:
            try:
                os.unlink(path)
            except OSError:
                pass

    cluster.status = K8sCluster.STATUS_ONLINE if success else K8sCluster.STATUS_OFFLINE
    cluster.last_error = message[:300]
    cluster.last_checked_at = checked_at
    cluster.save(update_fields=['status', 'last_error', 'last_checked_at', 'updated_at'])
    return success, message


def claim_pending_work(model_class, obj, running_status):
    updated = model_class.objects.filter(
        id=obj.id,
        status=model_class.STATUS_PENDING,
    ).update(status=running_status)
    obj.refresh_from_db()
    return bool(updated)


def claim_running_deployment_if_empty(release, action):
    if release.status != DeploymentRelease.STATUS_RUNNING:
        return False
    has_results = DeploymentResult.objects.filter(release=release, action=action).exists()
    if has_results:
        return False
    release.refresh_from_db()
    return release.status == DeploymentRelease.STATUS_RUNNING


def claim_deployment_rollback(release):
    rollbackable_statuses = (
        DeploymentRelease.STATUS_SUCCESS,
        DeploymentRelease.STATUS_PARTIAL,
        DeploymentRelease.STATUS_FAILED,
    )
    updated = DeploymentRelease.objects.filter(
        id=release.id,
        status__in=rollbackable_statuses,
    ).update(status=DeploymentRelease.STATUS_RUNNING)
    release.refresh_from_db()
    return bool(updated)


def enqueue_background_job(target, *args, **kwargs):
    if getattr(settings, 'DEVOPS_SYNC_TASKS', False):
        return target(*args, **kwargs)
    job_type, target_id, role = background_job_spec(target, args, kwargs)
    return BackgroundJob.objects.create(
        job_type=job_type,
        target_id=target_id,
        role=role,
    )


CI_QUALITY_GATE_FAILURE_STATUSES = frozenset(('failed', 'canceled', 'skipped'))


def _pending_release_for_ci_delivery(delivery):
    """Find one unambiguous pending release for an immutable CI revision."""
    if not delivery.revision:
        return None
    matches = list(DeploymentRelease.objects.select_for_update().filter(
        app__repository=delivery.repository,
        version=delivery.revision,
        status=DeploymentRelease.STATUS_PENDING,
    ).order_by('id')[:2])
    return matches[0] if len(matches) == 1 else None


def record_ci_delivery(values):
    """Persist a sanitized CI delivery and apply its bounded release gate."""
    with transaction.atomic():
        delivery, created = CIDelivery.objects.get_or_create(
            fingerprint=values['fingerprint'],
            defaults={
                'provider': values['provider'],
                'repository': values['repository'],
                'delivery_id': values['delivery_id'],
                'status': values['status'],
                'revision': values['revision'],
                'summary': values['summary'],
            },
        )
        if not created:
            return delivery, False, 'duplicate_delivery'

        release = _pending_release_for_ci_delivery(delivery)
        if release:
            delivery.release = release
            delivery.save(update_fields=['release'])

        if not release:
            return delivery, True, 'delivery_recorded'
        if delivery.status in CI_QUALITY_GATE_FAILURE_STATUSES:
            release.status = DeploymentRelease.STATUS_BLOCKED
            release.summary = 'CI quality gate failed.'
            release.finished_at = timezone.now()
            release.save(update_fields=['status', 'summary', 'finished_at'])
            return delivery, True, 'release_blocked'
        if delivery.status != 'success':
            return delivery, True, 'delivery_recorded'
    return delivery, True, 'delivery_recorded'


def ci_quality_gate_allows_release(release):
    """Apply the latest CI quality gate before a deployment can execute."""
    # Legacy applications without a repository identity cannot be safely
    # matched to a CI provider. They retain the existing approval workflow.
    if not (release.app.repository or '').strip():
        return True
    latest = CIDelivery.objects.filter(
        repository=release.app.repository,
        revision=release.version,
    ).order_by(
        '-received_at', '-id',
    ).first()
    if not latest:
        return False
    if latest.release_id != release.id:
        latest.release = release
        latest.save(update_fields=['release'])
    if latest.status in CI_QUALITY_GATE_FAILURE_STATUSES:
        release.status = DeploymentRelease.STATUS_BLOCKED
        release.summary = 'CI quality gate failed.'
        release.finished_at = timezone.now()
        release.save(update_fields=['status', 'summary', 'finished_at'])
        return False
    return latest.status == 'success'


def background_job_spec(target, args, kwargs):
    """Convert a supported execution call into a safe durable queue reference."""
    if kwargs and set(kwargs) != set(['role']):
        raise ValueError('后台任务仅支持 role 参数')
    if not args:
        raise ValueError('后台任务缺少目标记录')

    obj = args[0]
    role = kwargs.get('role', args[1] if len(args) > 1 else '')
    if len(args) > 2 or (role and not isinstance(role, str)):
        raise ValueError('后台任务参数无效')

    supported = (
        (execute_command_record, CommandExecution, BackgroundJob.TYPE_COMMAND),
        (execute_batch_task, BatchTask, BackgroundJob.TYPE_BATCH_TASK),
        (execute_file_distribution, FileDistribution, BackgroundJob.TYPE_FILE_DISTRIBUTION),
        (execute_deployment_release, DeploymentRelease, BackgroundJob.TYPE_DEPLOYMENT),
        (execute_deployment_rollback, DeploymentRelease, BackgroundJob.TYPE_ROLLBACK),
    )
    for expected_target, model_class, job_type in supported:
        if target is expected_target and isinstance(obj, model_class) and obj.pk:
            if job_type == BackgroundJob.TYPE_FILE_DISTRIBUTION and role:
                raise ValueError('文件分发任务不支持 role 参数')
            return job_type, obj.pk, role
    raise ValueError('不支持的后台任务类型')


def claim_next_background_job():
    """Atomically claim one pending row without holding a transaction for I/O."""
    candidate_ids = BackgroundJob.objects.filter(
        status=BackgroundJob.STATUS_PENDING,
    ).order_by('id').values_list('id', flat=True)[:20]
    now = timezone.now()
    for job_id in candidate_ids:
        updated = BackgroundJob.objects.filter(
            id=job_id,
            status=BackgroundJob.STATUS_PENDING,
        ).update(
            status=BackgroundJob.STATUS_RUNNING,
            attempts=models.F('attempts') + 1,
            started_at=now,
            finished_at=None,
            error='',
        )
        if updated:
            return BackgroundJob.objects.get(id=job_id)
    return None


def background_job_target(job):
    targets = {
        BackgroundJob.TYPE_COMMAND: (CommandExecution, execute_command_record),
        BackgroundJob.TYPE_BATCH_TASK: (BatchTask, execute_batch_task),
        BackgroundJob.TYPE_FILE_DISTRIBUTION: (FileDistribution, execute_file_distribution),
        BackgroundJob.TYPE_DEPLOYMENT: (DeploymentRelease, execute_deployment_release),
        BackgroundJob.TYPE_ROLLBACK: (DeploymentRelease, execute_deployment_rollback),
    }
    model_class, target = targets[job.job_type]
    obj = model_class.objects.filter(id=job.target_id).first()
    if obj is None:
        raise ValueError('后台任务目标不存在')
    return target, obj


def process_background_job(job):
    """Run a claimed job and record the worker result after remote work finishes."""
    try:
        target, obj = background_job_target(job)
        if job.job_type == BackgroundJob.TYPE_FILE_DISTRIBUTION:
            target(obj)
        elif job.role:
            target(obj, job.role)
        else:
            target(obj)
    except Exception as exc:
        mark_background_failure(target if 'target' in locals() else job.job_type, (obj,) if 'obj' in locals() else (), exc)
        if 'obj' in locals() and isinstance(obj, CommandExecution):
            finalize_command_approval(obj)
        message = '后台任务异常：%s' % exc
        BackgroundJob.objects.filter(id=job.id, status=BackgroundJob.STATUS_RUNNING).update(
            status=BackgroundJob.STATUS_FAILED,
            error=message[:500],
            finished_at=timezone.now(),
        )
        return False

    if isinstance(obj, CommandExecution):
        finalize_command_approval(obj)
    if obj.status not in ('success', 'rolled_back'):
        BackgroundJob.objects.filter(id=job.id, status=BackgroundJob.STATUS_RUNNING).update(
            status=BackgroundJob.STATUS_FAILED, finished_at=timezone.now(),
            error=getattr(obj, 'failure_kind', '') or obj.status,
        )
        return False
    BackgroundJob.objects.filter(id=job.id, status=BackgroundJob.STATUS_RUNNING).update(
        status=BackgroundJob.STATUS_SUCCESS,
        finished_at=timezone.now(),
    )
    return True


def fail_timed_out_background_jobs(timeout_seconds):
    """Fail abandoned claims rather than replaying ambiguous remote operations."""
    try:
        timeout_seconds = int(timeout_seconds)
    except (TypeError, ValueError):
        return 0
    if timeout_seconds <= 0:
        return 0
    expired_before = timezone.now() - timedelta(seconds=timeout_seconds)
    jobs = list(BackgroundJob.objects.filter(
        status=BackgroundJob.STATUS_RUNNING,
        started_at__lt=expired_before,
    ).order_by('id')[:100])
    failed = 0
    message = '后台任务超时，未自动重放以避免重复远程操作'
    for job in jobs:
        updated = BackgroundJob.objects.filter(
            id=job.id,
            status=BackgroundJob.STATUS_RUNNING,
        ).update(status=BackgroundJob.STATUS_FAILED, error=message, finished_at=timezone.now())
        if not updated:
            continue
        failed += 1
        try:
            target, obj = background_job_target(job)
        except Exception:
            target, obj = job.job_type, None
        mark_background_failure(target, (obj,) if obj else (), RuntimeError(message))
        if isinstance(obj, CommandExecution):
            finalize_command_approval(obj)
    return failed


BACKGROUND_JOB_DEFAULT_TIMEOUT_SECONDS = 300
BACKGROUND_JOB_RECENT_WINDOW = timedelta(hours=1)
WORKER_ALERT_METRIC_PENDING = 'worker:pending'
WORKER_ALERT_METRIC_FAILURE_RATE = 'worker:failure_rate'
WORKER_ALERT_METRIC_TIMED_OUT = 'worker:timed_out'

WORKER_ALERT_THRESHOLDS = (
    (
        'DEVOPS_WORKER_ALERT_PENDING_THRESHOLD',
        WORKER_ALERT_METRIC_PENDING,
        'pending',
        AlertEvent.LEVEL_WARNING,
        'Worker 待处理任务数',
    ),
    (
        'DEVOPS_WORKER_ALERT_FAILURE_RATE_PERCENT_THRESHOLD',
        WORKER_ALERT_METRIC_FAILURE_RATE,
        'recent_failure_rate_percent',
        AlertEvent.LEVEL_WARNING,
        'Worker 最近一小时任务失败率',
    ),
    (
        'DEVOPS_WORKER_ALERT_TIMED_OUT_THRESHOLD',
        WORKER_ALERT_METRIC_TIMED_OUT,
        'timed_out',
        AlertEvent.LEVEL_WARNING,
        'Worker 超时任务数',
    ),
)


def _positive_worker_alert_threshold(setting_name):
    """Return an enabled numeric worker threshold, otherwise ``None``."""
    try:
        threshold = float(getattr(settings, setting_name, 0))
    except (TypeError, ValueError):
        return None
    return threshold if math.isfinite(threshold) and threshold > 0 else None


def worker_alert_summary_values(summary=None):
    """Return the Worker alert values using public threshold units.

    Queue counts are integers and the rolling failure ratio is converted from
    the internal 0.0--1.0 representation to the configured 0--100 percentage.
    """
    summary = summary if summary is not None else summarize_background_jobs()
    try:
        pending = float(summary['pending'])
        timed_out = float(summary['timed_out'])
        failure_rate_percent = float(summary['recent_failure_rate']) * 100
    except (KeyError, TypeError, ValueError):
        raise ValueError('Worker 汇总缺少有效的阈值告警数值。')
    values = {
        'pending': pending,
        'recent_failure_rate_percent': failure_rate_percent,
        'timed_out': timed_out,
    }
    if not all(math.isfinite(value) for value in values.values()):
        raise ValueError('Worker 汇总缺少有效的阈值告警数值。')
    return values


def summarize_background_jobs(timeout_seconds=None, now=None):
    """Return numeric-only queue health aggregates without changing job state.

    ``recent_*`` values cover completed jobs whose ``finished_at`` is within the
    preceding one-hour window.  Invalid worker timeout configuration falls back
    to 300 seconds so a status read remains available during misconfiguration.
    """
    if timeout_seconds is None:
        timeout_seconds = getattr(
            settings,
            'DEVOPS_WORKER_JOB_TIMEOUT_SECONDS',
            BACKGROUND_JOB_DEFAULT_TIMEOUT_SECONDS,
        )
    try:
        timeout_seconds = int(timeout_seconds)
    except (TypeError, ValueError):
        timeout_seconds = BACKGROUND_JOB_DEFAULT_TIMEOUT_SECONDS
    if timeout_seconds <= 0:
        timeout_seconds = BACKGROUND_JOB_DEFAULT_TIMEOUT_SECONDS

    now = now or timezone.now()
    status_counts = {
        row['status']: row['total']
        for row in BackgroundJob.objects.values('status').annotate(
            total=models.Count('id'),
        )
    }
    expired_before = now - timedelta(seconds=timeout_seconds)
    timed_out = BackgroundJob.objects.filter(
        status=BackgroundJob.STATUS_RUNNING,
        started_at__lt=expired_before,
    ).count()

    recent_counts = {
        row['status']: row['total']
        for row in BackgroundJob.objects.filter(
            status__in=(BackgroundJob.STATUS_SUCCESS, BackgroundJob.STATUS_FAILED),
            finished_at__gte=now - BACKGROUND_JOB_RECENT_WINDOW,
        ).values('status').annotate(total=models.Count('id'))
    }
    recent_completed = sum(recent_counts.values())
    recent_failed = recent_counts.get(BackgroundJob.STATUS_FAILED, 0)

    return {
        'pending': status_counts.get(BackgroundJob.STATUS_PENDING, 0),
        'running': status_counts.get(BackgroundJob.STATUS_RUNNING, 0),
        'success': status_counts.get(BackgroundJob.STATUS_SUCCESS, 0),
        'failed': status_counts.get(BackgroundJob.STATUS_FAILED, 0),
        'timed_out': timed_out,
        'recent_completed': recent_completed,
        'recent_failed': recent_failed,
        'recent_failure_rate': (
            float(recent_failed) / recent_completed if recent_completed else 0.0
        ),
    }


def evaluate_worker_alert_thresholds(summary=None):
    """Record or resolve system Worker alerts from the read-only queue summary.

    A threshold at or below zero (and malformed values) disables that individual
    check.  Failure-rate thresholds use the summary's 0.0--1.0 ratio.
    """
    values = worker_alert_summary_values(summary)
    alerts = {}
    for setting_name, metric, summary_key, level, label in WORKER_ALERT_THRESHOLDS:
        threshold = _positive_worker_alert_threshold(setting_name)
        if threshold is None:
            alerts[metric] = None
            continue
        value = values[summary_key]
        if value >= threshold:
            alert, created = record_alert(
                None,
                metric,
                '%s为 %s，达到阈值 %s。' % (label, value, threshold),
                level,
            )
            alerts[metric] = {'alert': alert, 'created': created, 'triggered': True}
        else:
            alerts[metric] = {
                'alert': resolve_alert(
                    None,
                    metric,
                    '%s已恢复正常：当前值 %s，阈值 %s。' % (label, value, threshold),
                ),
                'created': False,
                'triggered': False,
            }
    return alerts


INTEGRATION_HEALTH_SUMMARIES = {
    IntegrationHealthEvent.CATEGORY_OK: '连接或投递正常',
    IntegrationHealthEvent.CATEGORY_HTTP_ERROR: '远端返回 HTTP 错误',
    IntegrationHealthEvent.CATEGORY_TIMEOUT: '请求超时',
    IntegrationHealthEvent.CATEGORY_REQUEST_ERROR: '请求异常',
    IntegrationHealthEvent.CATEGORY_CONFIGURATION: '配置不可用',
    IntegrationHealthEvent.CATEGORY_VALIDATION_ERROR: '请求校验失败',
    IntegrationHealthEvent.CATEGORY_REJECTED: '请求已拒绝',
    IntegrationHealthEvent.CATEGORY_DUPLICATE: '重复投递已忽略',
    IntegrationHealthEvent.CATEGORY_UNAVAILABLE: '服务暂不可用',
    IntegrationHealthEvent.CATEGORY_INTERNAL_ERROR: '处理异常',
}


def _integration_health_source(source=None, source_id=None, source_name=''):
    """Return a safe configuration/channel reference without serializing values."""
    if source is not None:
        if isinstance(source, int):
            source_id = source
        elif isinstance(source, str):
            source_name = source
        else:
            source_id = getattr(source, 'pk', source_id)
            source_name = getattr(source, 'name', source_name)

    try:
        source_id = int(source_id) if source_id not in (None, '') else None
    except (TypeError, ValueError):
        raise ValueError('集成来源编号无效')
    if source_id is not None and source_id <= 0:
        raise ValueError('集成来源编号无效')

    source_name = str(source_name or '').replace('\n', ' ').replace('\r', ' ').strip()
    # References are labels only. Drop URL-like or query-like input rather than
    # risking an endpoint, token, or other secret entering this audit table.
    if any(marker in source_name for marker in ('://', '/', '?', '&', '=', '@')):
        source_name = ''
    source_name = re.sub(r'[^\w .()#-]', '', source_name).strip()[:100]
    return source_id, source_name


def _integration_health_status(status, category):
    allowed_types = set(item[0] for item in IntegrationHealthEvent.TYPE_CHOICES)
    allowed_statuses = set(item[0] for item in IntegrationHealthEvent.STATUS_CHOICES)
    allowed_categories = set(item[0] for item in IntegrationHealthEvent.CATEGORY_CHOICES)
    if status not in allowed_statuses:
        raise ValueError('集成健康状态无效')
    if not category:
        category = (IntegrationHealthEvent.CATEGORY_OK
                    if status == IntegrationHealthEvent.STATUS_SUCCESS
                    else IntegrationHealthEvent.CATEGORY_INTERNAL_ERROR)
    if category not in allowed_categories:
        raise ValueError('集成健康分类无效')
    if status == IntegrationHealthEvent.STATUS_SUCCESS and category not in (
            IntegrationHealthEvent.CATEGORY_OK,
            IntegrationHealthEvent.CATEGORY_DUPLICATE):
        raise ValueError('成功事件仅支持正常或重复分类')
    return allowed_types, category


def integration_health_summary(category, summary=''):
    """Return a fixed safe message; never persist caller or remote response text."""
    return INTEGRATION_HEALTH_SUMMARIES[category]


def record_integration_health_event(integration_type, source=None,
                                    status=IntegrationHealthEvent.STATUS_SUCCESS,
                                    category='', summary='', occurred_at=None,
                                    source_id=None, source_name=''):
    """Append a safe outcome for a configured external integration.

    ``summary`` is deliberately accepted only for a stable caller signature and
    is discarded.  Categories select the fixed summaries above, so raw response
    bodies, webhook payloads, headers, URLs, and exception messages cannot be
    written to this table.
    """
    allowed_types, category = _integration_health_status(status, category)
    if integration_type not in allowed_types:
        raise ValueError('集成类型无效')
    source_id, source_name = _integration_health_source(source, source_id, source_name)
    return IntegrationHealthEvent.objects.create(
        integration_type=integration_type,
        source_id=source_id,
        source_name=source_name,
        status=status,
        category=category,
        summary=integration_health_summary(category, summary),
        occurred_at=occurred_at or timezone.now(),
    )


def probe_configured_integrations():
    """Probe configured monitor integrations and persist only safe outcomes."""
    from monitor.services import probe_monitor_integrations

    probes = probe_monitor_integrations()
    groups = (
        ('prometheus', IntegrationHealthEvent.TYPE_PROMETHEUS),
        ('alertmanager', IntegrationHealthEvent.TYPE_ALERTMANAGER),
        ('wecom', IntegrationHealthEvent.TYPE_NOTIFICATION),
    )
    summary = {'checked': 0, 'success': 0, 'failed': 0, 'skipped': 0}
    for key, integration_type in groups:
        for item in probes.get(key, []):
            if not isinstance(item, dict) or not item.get('source_id'):
                summary['skipped'] += 1
                continue
            summary['checked'] += 1
            ok = bool(item.get('ok'))
            record_integration_health_event(
                integration_type,
                source_id=item.get('source_id'),
                source_name=item.get('source_name'),
                status=IntegrationHealthEvent.STATUS_SUCCESS if ok else IntegrationHealthEvent.STATUS_FAILED,
                category=item.get('category') or IntegrationHealthEvent.CATEGORY_INTERNAL_ERROR,
            )
            summary['success' if ok else 'failed'] += 1
    return summary


def process_integration_health_escalations(now=None):
    """Notify once for repeated integration failures and optional recovery."""
    now = now or timezone.now()
    policy = IntegrationHealthEscalationPolicy.objects.select_related('channel').first()
    result = {'checked': 0, 'notified': 0, 'recovered': 0, 'skipped': 0}
    if not policy or not policy.enabled or not policy.channel or not policy.channel.enabled:
        return result
    threshold = max(1, int(policy.consecutive_failures or 1))
    cooldown = max(0, int(policy.cooldown_minutes or 0))
    latest_keys = IntegrationHealthEvent.objects.values('integration_type', 'source_id').annotate(last_id=models.Max('id'))
    for key in latest_keys:
        event = IntegrationHealthEvent.objects.filter(id=key['last_id']).first()
        if not event:
            continue
        result['checked'] += 1
        summary = summarize_integration_health(
            event.integration_type, source_id=event.source_id, source_name=event.source_name,
        )
        title = '集成健康：%s/%s' % (event.integration_type, event.source_name or event.source_id or '-')
        if event.status == IntegrationHealthEvent.STATUS_FAILED and summary['consecutive_failures'] >= threshold:
            recent = NotificationLog.objects.filter(
                channel=policy.channel, event_type=NotificationLog.EVENT_INTEGRATION_HEALTH,
                title=title, content__startswith='状态：失败',
            ).order_by('-created_at').first()
            if recent and cooldown and recent.created_at >= now - timezone.timedelta(minutes=cooldown):
                result['skipped'] += 1
                continue
            log = send_notification_channel(
                policy.channel, NotificationLog.EVENT_INTEGRATION_HEALTH, title,
                '状态：失败\n连续失败：%s\n分类：%s' % (summary['consecutive_failures'], event.category),
            )
            result['notified'] += int(log.status == NotificationLog.STATUS_SUCCESS)
        elif event.status == IntegrationHealthEvent.STATUS_SUCCESS and policy.notify_recovery:
            previous_failure = NotificationLog.objects.filter(
                channel=policy.channel, event_type=NotificationLog.EVENT_INTEGRATION_HEALTH,
                title=title, status=NotificationLog.STATUS_SUCCESS,
                content__startswith='状态：已恢复',
            ).order_by('-created_at').first()
            if previous_failure:
                continue
            log = send_notification_channel(
                policy.channel, NotificationLog.EVENT_INTEGRATION_HEALTH, title,
                '状态：已恢复\n最近检查：%s' % (event.occurred_at.strftime('%Y-%m-%d %H:%M:%S')),
            )
            result['recovered'] += int(log.status == NotificationLog.STATUS_SUCCESS)
    return result


def summarize_integration_health(integration_type, source=None, source_id=None,
                                 source_name='', recent_since=None):
    """Return safe status counts and latest outcome for one integration reference."""
    allowed_types, unused_category = _integration_health_status(
        IntegrationHealthEvent.STATUS_SUCCESS, IntegrationHealthEvent.CATEGORY_OK)
    if integration_type not in allowed_types:
        raise ValueError('集成类型无效')
    source_id, source_name = _integration_health_source(source, source_id, source_name)
    events = IntegrationHealthEvent.objects.filter(integration_type=integration_type)
    if source_id is not None:
        events = events.filter(source_id=source_id)
    if source_name:
        events = events.filter(source_name=source_name)

    latest = events.first()
    consecutive_failures = 0
    for event in events.only('status'):
        if event.status != IntegrationHealthEvent.STATUS_FAILED:
            break
        consecutive_failures += 1

    recent_since = recent_since or (timezone.now() - timedelta(hours=24))
    recent_events = events.filter(occurred_at__gte=recent_since)
    recent_event_counts = {
        'total': recent_events.count(),
        IntegrationHealthEvent.STATUS_SUCCESS: recent_events.filter(
            status=IntegrationHealthEvent.STATUS_SUCCESS).count(),
        IntegrationHealthEvent.STATUS_FAILED: recent_events.filter(
            status=IntegrationHealthEvent.STATUS_FAILED).count(),
    }
    current_status = latest.status if latest else 'unknown'
    return {
        'integration_type': integration_type,
        'source_id': source_id,
        'source_name': source_name,
        'current_state': current_status,
        'current_status': current_status,
        'latest_check': latest.occurred_at if latest else None,
        'latest_category': latest.category if latest else '',
        'latest_summary': latest.summary if latest else '',
        'consecutive_failures': consecutive_failures,
        'recent_since': recent_since,
        'recent_event_counts': recent_event_counts,
    }


def process_next_background_job(max_attempts=1):
    job = claim_next_background_job()
    if job is None:
        return None
    try:
        max_attempts = max(1, int(max_attempts))
    except (TypeError, ValueError):
        max_attempts = 1
    if job.attempts > max_attempts:
        message = '后台任务超过最大尝试次数'
        BackgroundJob.objects.filter(id=job.id).update(
            status=BackgroundJob.STATUS_FAILED,
            error=message,
            finished_at=timezone.now(),
        )
        if job.job_type == BackgroundJob.TYPE_COMMAND:
            record = CommandExecution.objects.filter(id=job.target_id).first()
            if record:
                mark_background_failure('process_next_background_job', (record,), RuntimeError(message))
                finalize_command_approval(record)
        return job
    process_background_job(job)
    return job


def mark_background_failure(target, args, exc):
    message = '后台任务异常：%s' % exc
    target_name = getattr(target, '__name__', str(target))
    obj = args[0] if args else None
    AuditLog.objects.create(
        user='system',
        action='后台任务异常',
        target_type=obj.__class__.__name__ if obj else target_name,
        target_id=str(getattr(obj, 'id', '') or ''),
        detail='%s: %s' % (target_name, message),
    )
    if isinstance(obj, CommandExecution):
        obj.status = CommandExecution.STATUS_FAILED
        obj.error = message
        obj.finished_at = timezone.now()
        obj.save(update_fields=['status', 'error', 'finished_at'])
        return
    if isinstance(obj, BatchTask):
        if not isinstance(exc, TimeoutError):
            obj.status = BatchTask.STATUS_FAILED
            obj.summary = message[:300]
            obj.finished_at = timezone.now()
            obj.save(update_fields=['status', 'summary', 'finished_at'])
            return
        unknown = '后台任务结果未知：%s；未自动重放，晚到结果不会覆盖此状态' % str(exc)
        updated = BatchTask.objects.filter(
            id=obj.id, status=BatchTask.STATUS_RUNNING,
        ).update(status=BatchTask.STATUS_UNKNOWN, summary=unknown, finished_at=timezone.now())
        if updated:
            BatchTaskResult.objects.filter(
                task_id=obj.id,
                status__in=[CommandExecution.STATUS_PENDING, CommandExecution.STATUS_RUNNING],
            ).update(status=CommandExecution.STATUS_UNKNOWN, error=unknown)
        obj.refresh_from_db()
        return
    if isinstance(obj, FileDistribution):
        obj.status = FileDistribution.STATUS_FAILED
        obj.summary = message[:300]
        obj.finished_at = timezone.now()
        obj.save(update_fields=['status', 'summary', 'finished_at'])
        return
    if isinstance(obj, DeploymentRelease):
        obj.status = DeploymentRelease.STATUS_FAILED
        obj.summary = message[:300]
        obj.finished_at = timezone.now()
        obj.save(update_fields=['status', 'summary', 'finished_at'])
        return


def run_background_job(target, args, kwargs):
    try:
        return target(*args, **kwargs)
    except Exception as exc:
        mark_background_failure(target, args, exc)
        print('后台任务执行失败：%s' % exc)


def client_ip(request):
    forwarded_for = request.META.get('HTTP_X_FORWARDED_FOR')
    if forwarded_for:
        return forwarded_for.split(',')[0].strip()
    return request.META.get('REMOTE_ADDR', '')


def audit(request, action, target_type='', target_id='', detail=''):
    AuditLog.objects.create(
        user=request.session.get('user_name', ''),
        action=action,
        target_type=target_type,
        target_id=str(target_id or ''),
        detail=detail,
        ip_address=client_ip(request),
    )


def _controlled_integration_time(value):
    if not value:
        return None
    return timezone.localtime(value).strftime('%Y-%m-%d %H:%M:%S')


def safe_collection_run_summary(run):
    """Return bounded collection metadata without config or provider responses."""
    return {
        'id': run.id,
        'connector_id': run.connector_id,
        'status': run.status,
        'outcome_category': run.outcome_category,
        'finding_count': run.finding_count,
        'started_at': _controlled_integration_time(run.started_at),
        'finished_at': _controlled_integration_time(run.finished_at),
    }


def safe_infrastructure_plan_summary(plan):
    """Return a read-only plan record; provider definitions are digest-only."""
    return {
        'id': plan.id,
        'blueprint_id': plan.blueprint_id,
        'status': plan.status,
        'outcome_category': plan.outcome_category,
        'definition_digest': plan.definition_digest,
        'resource_count': plan.resource_count,
        'summary': plan.summary,
        'created_at': _controlled_integration_time(plan.created_at),
    }


def integration_readiness_payload():
    """Build the safe, admin-only integration readiness read model."""
    # Imported lazily because api.py imports service permissions and audit helpers.
    from .api import worker_observability_payload

    recent_runs = list(GitOpsCollectionRun.objects.order_by('-created_at', '-id')[:10])
    recent_runs.extend(VulnerabilityImportRun.objects.order_by('-created_at', '-id')[:10])
    recent_runs.sort(key=lambda item: (item.created_at, item.id), reverse=True)
    return {
        'worker': worker_observability_payload(),
        'connectors': [item.safe_summary() for item in IntegrationConnector.objects.order_by('name', 'id')],
        'collections': [safe_collection_run_summary(item) for item in recent_runs[:10]],
        'blueprint_plans': [safe_infrastructure_plan_summary(item) for item in InfrastructurePlan.objects.order_by('-created_at', '-id')[:10]],
    }


def request_controlled_collection(connector, requester=''):
    """Trigger only the configured connector's local, no-network default adapter."""
    from .integrations import collect_gitops_connector, collect_vulnerability_connector

    if not isinstance(connector, IntegrationConnector) or not connector.pk:
        raise ValueError('连接器不存在')
    if connector.connector_type == IntegrationConnector.TYPE_GITOPS:
        return collect_gitops_connector(connector, triggered_by=requester)
    if connector.connector_type == IntegrationConnector.TYPE_VULNERABILITY:
        return collect_vulnerability_connector(connector, triggered_by=requester)
    raise ValueError('连接器类型无效')


def request_controlled_infrastructure_plan(blueprint, requester=''):
    """Create a local planning request only; this never invokes a provider."""
    from .integrations import request_infrastructure_plan

    if not isinstance(blueprint, InfrastructureBlueprint) or not blueprint.pk:
        raise ValueError('基础设施蓝图不存在')
    return request_infrastructure_plan(blueprint, requested_by=requester)


def revoke_module_permission(request, permission):
    """Remove one explicit override and record its return to global-role behavior."""
    permission_id = permission.id
    with transaction.atomic():
        locked_permission = DevOpsModulePermission.objects.select_for_update().select_related('user').filter(
            id=permission_id,
        ).first()
        if not locked_permission:
            return False
        detail = '用户=%s, 模块=%s, 旧角色=%s, 结果=继承全局角色' % (
            locked_permission.user.user,
            locked_permission.module,
            locked_permission.role,
        )
        locked_permission.delete()
        audit(request, '撤销模块权限', 'DevOpsModulePermission', permission_id, detail)
    return True


def clear_module_permissions(request, user):
    """Remove only the selected user's explicit module overrides."""
    with transaction.atomic():
        permissions = list(DevOpsModulePermission.objects.select_for_update().filter(user=user).order_by('module'))
        before = ','.join('%s:%s' % (permission.module, permission.role) for permission in permissions) or '-'
        detail = '用户=%s, 旧模块权限=%s, 结果=继承全局角色' % (user.user, before)
        permission_ids = [permission.id for permission in permissions]
        if permission_ids:
            DevOpsModulePermission.objects.filter(id__in=permission_ids).delete()
        audit(request, '清空模块权限', 'User', user.id, detail)
    return len(permissions)


def create_project_onboarding(request, cleaned_data):
    """Create the project aggregate and its optional catalog records atomically."""
    username = request.session.get('user_name', '')
    with transaction.atomic():
        project = DevOpsProject.objects.create(
            name=cleaned_data['name'],
            owner=cleaned_data.get('owner', ''),
            description=cleaned_data.get('description', ''),
            monitoring_enabled=cleaned_data.get('monitoring_enabled', False),
            monitor_cpu=cleaned_data.get('monitor_cpu', '80%'),
            monitor_memory=cleaned_data.get('monitor_memory', '80%'),
            monitor_disk=cleaned_data.get('monitor_disk', '80%'),
            created_by=username,
        )
        hosts = list(cleaned_data.get('hosts') or [])
        groups = list(cleaned_data.get('groups') or [])
        tags = list(cleaned_data.get('tags') or [])
        services = list(cleaned_data.get('services') or [])
        apps = list(cleaned_data.get('deployment_apps') or [])
        group_name = cleaned_data.get('create_group_name', '')
        if group_name:
            group = HostGroup.objects.create(name=group_name, created_by=username)
            group.hosts.set(hosts)
            groups.append(group)
        tag_name = cleaned_data.get('create_tag_name', '')
        if tag_name:
            tag = HostTag.objects.create(name=tag_name, created_by=username)
            tag.hosts.set(hosts)
            tags.append(tag)
        service_name = cleaned_data.get('create_service_name', '')
        if service_name:
            service = ServiceCatalog.objects.create(name=service_name, owner=project.owner, created_by=username)
            service.hosts.set(hosts)
            services.append(service)
        app_name = cleaned_data.get('create_app_name', '')
        if app_name:
            apps.append(DeploymentApp.objects.create(
                name=app_name,
                repository=cleaned_data.get('create_app_repository') or None,
                created_by=username,
            ))
        project.hosts.set(hosts)
        project.groups.set(groups)
        project.tags.set(tags)
        project.services.set(services)
        project.deployment_apps.set(apps)
        audit(request, '项目接入', 'DevOpsProject', project.id, '项目=%s, 主机=%s, 服务=%s, 应用=%s' % (
            project.name, len(hosts), len(services), len(apps),
        ))
    return project


def cleanup_audit_logs(retention_days=None):
    days = retention_days
    if days is None:
        days = int(getattr(settings, 'AUDIT_LOG_RETENTION_DAYS', 0) or 0)
    days = int(days or 0)
    if days <= 0:
        return 0
    cutoff = timezone.now() - timezone.timedelta(days=days)
    deleted, details = AuditLog.objects.filter(created_at__lt=cutoff).delete()
    return deleted


def _permission_cache(request):
	cache = getattr(request, '_devops_permission_cache', None)
	if cache is None:
		cache = {}
		request._devops_permission_cache = cache
	return cache


def user_role(request):
	permission_cache = _permission_cache(request)
	if 'user_role' in permission_cache:
		return permission_cache['user_role']
	user_id = request.session.get('user_id')
	if not user_id:
		permission_cache['user_role'] = DevOpsRole.ROLE_VIEWER
		return permission_cache['user_role']
	try:
		permission_cache['user_role'] = DevOpsRole.objects.get(user_id=user_id).role
	except DevOpsRole.DoesNotExist:
		permission_cache['user_role'] = DevOpsRole.ROLE_ADMIN if not DevOpsRole.objects.exists() else DevOpsRole.ROLE_OPERATOR
	return permission_cache['user_role']


def module_role(request, module=''):
	permission_cache = _permission_cache(request)
	module_roles = permission_cache.setdefault('module_roles', {})
	if module in module_roles:
		return module_roles[module]
	base_role = user_role(request)
	user_id = request.session.get('user_id')
	if not user_id or not module:
		module_roles[module] = base_role
		return module_roles[module]
	try:
		module_roles[module] = DevOpsModulePermission.objects.get(user_id=user_id, module=module).role
	except DevOpsModulePermission.DoesNotExist:
		module_roles[module] = base_role
	return module_roles[module]


def has_role(request, minimum_role, module=''):
	permission_cache = _permission_cache(request)
	role_results = permission_cache.setdefault('role_results', {})
	cache_key = (minimum_role, module)
	if cache_key in role_results:
		return role_results[cache_key]
	resolved_module_role = module_role(request, module)
	if resolved_module_role == DevOpsModulePermission.ROLE_NONE:
		role_results[cache_key] = False
		return False
	if request.session.get('user_id') and not has_configured_role(request):
		role_results[cache_key] = ROLE_RANKS.get(DevOpsRole.ROLE_OPERATOR, 0) >= ROLE_RANKS.get(minimum_role, 0)
		return role_results[cache_key]
	role_results[cache_key] = ROLE_RANKS.get(resolved_module_role, 0) >= ROLE_RANKS.get(minimum_role, 0)
	return role_results[cache_key]


def host_scope_for_request(request):
    user_id = request.session.get('user_id')
    if not user_id:
        return None
    try:
        return DevOpsHostScope.objects.get(user_id=user_id)
    except DevOpsHostScope.DoesNotExist:
        return None


def has_explicit_admin_role(request):
	permission_cache = _permission_cache(request)
	if 'has_explicit_admin_role' in permission_cache:
		return permission_cache['has_explicit_admin_role']
	user_id = request.session.get('user_id')
	if not user_id:
		permission_cache['has_explicit_admin_role'] = False
		return False
	try:
		permission_cache['has_explicit_admin_role'] = DevOpsRole.objects.get(user_id=user_id).role == DevOpsRole.ROLE_ADMIN
	except DevOpsRole.DoesNotExist:
		permission_cache['has_explicit_admin_role'] = not DevOpsRole.objects.exists()
	return permission_cache['has_explicit_admin_role']


def has_configured_role(request):
	permission_cache = _permission_cache(request)
	if 'has_configured_role' in permission_cache:
		return permission_cache['has_configured_role']
	user_id = request.session.get('user_id')
	if not user_id:
		permission_cache['has_configured_role'] = False
		return False
	permission_cache['has_configured_role'] = DevOpsRole.objects.filter(user_id=user_id).exists()
	return permission_cache['has_configured_role']


def visible_hosts_for_request(request):
	scope = host_scope_for_request(request)
	if not scope:
		if has_explicit_admin_role(request):
			return NewLinux.objects.all()
		if not has_configured_role(request):
			return NewLinux.objects.all()
		return NewLinux.objects.none()
	group_ids = list(scope.groups.values_list('id', flat=True))
	tag_ids = list(scope.tags.values_list('id', flat=True))
	if not group_ids and not tag_ids:
		return NewLinux.objects.none()
	query = models.Q()
	if group_ids:
		query |= models.Q(hostgroup__id__in=group_ids)
	if tag_ids:
		query |= models.Q(hosttag__id__in=tag_ids)
	return NewLinux.objects.filter(query).distinct()


def can_access_host(request, host):
    if not host:
        return True
    return visible_hosts_for_request(request).filter(id=host.id).exists()


def can_access_hosts(request, hosts):
    host_ids = [host.id for host in hosts]
    if not host_ids:
        return True
    allowed_ids = set(visible_hosts_for_request(request).filter(id__in=host_ids).values_list('id', flat=True))
    return set(host_ids).issubset(allowed_ids)


def can_decide_deployment_approval(request, approval):
    """A deployment approval is actionable only when every release host is visible."""
    if approval.request_type == ApprovalRequest.TYPE_COMMAND and approval.host_id:
        return can_access_host(request, approval.host)
    if approval.request_type != ApprovalRequest.TYPE_DEPLOYMENT or not approval.deployment_release_id:
        return True
    return can_access_hosts(request, approval.deployment_release.hosts.all())


def incident_reference_hosts(incident):
    hosts = []
    if incident.host_id:
        hosts.append(incident.host)
    if incident.alert_id and incident.alert.host_id:
        hosts.append(incident.alert.host)
    if incident.command_execution_id and incident.command_execution.host_id:
        hosts.append(incident.command_execution.host)
    if incident.deployment_release_id:
        hosts.extend(list(incident.deployment_release.hosts.all()))
    return hosts


def can_access_incident(request, incident):
    return can_access_hosts(request, incident_reference_hosts(incident))


def create_incident(request, title, severity, description='', host=None, alert=None,
                    deployment_release=None, command_execution=None):
    incident = Incident(
        title=title,
        severity=severity,
        description=description,
        host=host,
        alert=alert,
        deployment_release=deployment_release,
        command_execution=command_execution,
        created_by=request.session.get('user_name', ''),
    )
    if not can_access_incident(request, incident):
        return None
    incident.save()
    audit(request, '创建事件工单', 'Incident', incident.id, incident.title)
    return incident


def create_critical_alert_incident(alert):
    """Create or correlate one bounded incident for an active critical alert.

    Critical alerts for the same host that arrive within a short window share an
    incident.  The alert remains the source of truth; the timeline only records
    a safe correlation marker and never copies the alert payload.
    """
    if alert.level != AlertEvent.LEVEL_CRITICAL or alert.status == AlertEvent.STATUS_SILENCED:
        return None
    incident = Incident.objects.filter(
        alert=alert,
        status__in=(Incident.STATUS_OPEN, Incident.STATUS_PROCESSING),
    ).first()
    if incident:
        return incident

    # Maintenance only suppresses incident creation.  AlertEvent remains the
    # lifecycle source of truth so operators retain visibility and history.
    if alert.host_id and active_maintenance_windows_for_host(alert.host).exists():
        return None

    # Host-level correlation keeps a burst of related symptoms actionable while
    # retaining separate incidents across hosts or after the correlation window.
    if alert.host_id:
        window_seconds = _alert_incident_correlation_window_seconds()
        cutoff = timezone.now() - timezone.timedelta(seconds=window_seconds)
        if window_seconds <= 0:
            return Incident.objects.create(
                title='严重告警：%s' % (alert.metric or 'general'),
                severity=Incident.SEVERITY_CRITICAL,
                host=alert.host,
                alert=alert,
                created_by='system',
            )
        incident = Incident.objects.filter(
            host_id=alert.host_id,
            severity=Incident.SEVERITY_CRITICAL,
            status__in=(Incident.STATUS_OPEN, Incident.STATUS_PROCESSING),
            created_at__gte=cutoff,
        ).order_by('-created_at', '-id').first()
        if incident:
            _record_critical_alert_correlation(incident, alert)
            return incident

        # Dependencies are treated as an undirected component for incident
        # correlation: either an upstream or downstream service can surface the
        # first symptom.  Only hosts attached to a connected service qualify.
        connected_host_ids = _connected_service_host_ids(alert.host)
        if connected_host_ids:
            incident = Incident.objects.filter(
                host_id__in=connected_host_ids,
                severity=Incident.SEVERITY_CRITICAL,
                status__in=(Incident.STATUS_OPEN, Incident.STATUS_PROCESSING),
                created_at__gte=cutoff,
            ).order_by('-created_at', '-id').first()
            if incident:
                _record_critical_alert_correlation(incident, alert)
                return incident
    return Incident.objects.create(
        title='严重告警：%s' % (alert.metric or 'general'),
        severity=Incident.SEVERITY_CRITICAL,
        host=alert.host,
        alert=alert,
        created_by='system',
    )


def _alert_incident_correlation_window_seconds():
    window_seconds = getattr(settings, 'ALERT_INCIDENT_CORRELATION_WINDOW_SECONDS', 900)
    try:
        return max(0, int(window_seconds))
    except (TypeError, ValueError):
        return 900


def _record_critical_alert_correlation(incident, alert):
    """Append a safe marker without copying untrusted alert content."""
    IncidentTimeline.objects.create(
        incident=incident,
        note='关联严重告警 #%s（指标：%s）' % (alert.id, alert.metric or 'general'),
        created_by='system',
    )


def _connected_service_host_ids(host):
    """Return hosts in the host service's undirected dependency component."""
    service_ids = set(ServiceCatalog.objects.filter(hosts=host).values_list('id', flat=True))
    if not service_ids:
        return set()
    adjacency = {}
    for service_id, upstream_id in ServiceDependency.objects.values_list('service_id', 'upstream_service_id'):
        adjacency.setdefault(service_id, set()).add(upstream_id)
        adjacency.setdefault(upstream_id, set()).add(service_id)
    pending = list(service_ids)
    while pending:
        service_id = pending.pop()
        for neighbor_id in adjacency.get(service_id, set()):
            if neighbor_id not in service_ids:
                service_ids.add(neighbor_id)
                pending.append(neighbor_id)
    return set(ServiceCatalog.objects.filter(id__in=service_ids).values_list('hosts__id', flat=True)) - {None}


def update_incident_status(request, incident, status):
    previous_status = incident.status
    incident.status = status
    if status == Incident.STATUS_RESOLVED and not incident.resolved_at:
        incident.resolved_at = timezone.now()
    if status in (Incident.STATUS_OPEN, Incident.STATUS_PROCESSING):
        incident.resolved_at = None
    incident.save()
    audit(request, '更新事件状态', 'Incident', incident.id, '%s -> %s' % (previous_status, status))
    return incident


def assign_incident(request, incident, owner, sla_due_at=None):
    incident.owner = owner
    incident.assigned_at = timezone.now()
    incident.sla_due_at = sla_due_at
    incident.save(update_fields=['owner', 'assigned_at', 'sla_due_at', 'updated_at'])
    audit(request, '分派事件负责人', 'Incident', incident.id, '负责人=%s' % owner)
    return incident


def add_incident_timeline_note(request, incident, note):
    entry = IncidentTimeline.objects.create(
        incident=incident,
        note=note,
        created_by=request.session.get('user_name', ''),
    )
    audit(request, '追加事件时间线', 'Incident', incident.id, '时间线 #%s' % entry.id)
    return entry


def record_incident_postmortem(request, incident, root_cause, resolution, follow_up):
    incident.root_cause = root_cause
    incident.resolution = resolution
    incident.follow_up = follow_up
    incident.save(update_fields=['root_cause', 'resolution', 'follow_up', 'updated_at'])
    audit(request, '记录事件复盘', 'Incident', incident.id, incident.title)
    return incident


def create_inspection_recommendation(request, compliance_result, runbook, summary=''):
    if compliance_result.state != ComplianceResult.STATE_DRIFT:
        raise ValueError('仅存在漂移的检查结果可创建建议')
    if not runbook.enabled or not runbook.requires_approval:
        raise ValueError('建议必须关联已启用且需要审批的运行手册')
    if not can_access_host(request, compliance_result.host):
        raise PermissionError('目标主机不在当前用户授权范围内')
    if not runbook.allowed_hosts.filter(id=compliance_result.host_id).exists():
        raise ValueError('目标主机不在运行手册授权范围内')
    if runbook.service_id and not runbook.service.hosts.filter(id=compliance_result.host_id).exists():
        raise ValueError('目标主机不属于运行手册关联服务')
    recommendation, _ = InspectionRecommendation.objects.get_or_create(
        compliance_result=compliance_result,
        runbook=runbook,
        defaults={
            'host': compliance_result.host,
            'summary': summary,
            'created_by': request.session.get('user_name', ''),
        },
    )
    audit(request, '创建检查修复建议', 'InspectionRecommendation', recommendation.id, '运行手册=%s' % runbook.id)
    return recommendation


def initiate_inspection_recommendation(request, recommendation):
    if recommendation.status == InspectionRecommendation.STATUS_INITIATED:
        raise ValueError('建议已提交审批')
    if not can_access_host(request, recommendation.host):
        raise PermissionError('目标主机不在当前用户授权范围内')
    record, approval = initiate_runbook(request, recommendation.runbook, recommendation.host)
    recommendation.status = InspectionRecommendation.STATUS_INITIATED
    recommendation.initiated_approval = approval
    recommendation.save(update_fields=['status', 'initiated_approval', 'updated_at'])
    audit(request, '提交检查修复建议审批', 'InspectionRecommendation', recommendation.id, '审批=%s' % approval.id)
    return record, approval


def evaluate_command_policy(command, role=DevOpsRole.ROLE_OPERATOR):
    normalized = ' '.join(command.strip().lower().split())
    policies = CommandPolicy.objects.filter(enabled=True)
    for policy in policies:
        if policy.pattern.lower() in normalized:
            if policy.action == CommandPolicy.ACTION_ALLOW:
                return COMMAND_ALLOWED, policy
            if policy.action == CommandPolicy.ACTION_REQUIRE_ADMIN and role != DevOpsRole.ROLE_ADMIN:
                return COMMAND_ADMIN_REQUIRED, policy
            if policy.action == CommandPolicy.ACTION_BLOCK:
                return COMMAND_BLOCKED, policy

    if matches_default_dangerous_command(normalized):
        return COMMAND_BLOCKED, None
    return COMMAND_ALLOWED, None


def matches_default_dangerous_command(normalized_command):
    for pattern in DANGEROUS_COMMANDS:
        if pattern in normalized_command:
            return True
    try:
        tokens = shlex.split(normalized_command)
    except ValueError:
        tokens = normalized_command.split()
    if tokens and tokens[0] == 'sudo':
        tokens = tokens[1:]
    if not tokens:
        return False
    command_name = tokens[0].split('/')[-1]
    if command_name in SYSTEM_POWER_COMMANDS:
        return True
    if command_name == 'rm':
        flags = ''.join(token[1:] for token in tokens[1:] if token.startswith('-') and not token.startswith('--'))
        targets = [token for token in tokens[1:] if not token.startswith('-')]
        if 'r' in flags and 'f' in flags and any(target in ('/', '/*') for target in targets):
            return True
    return False


def command_denied_message(decision, policy=None):
    if decision == COMMAND_ADMIN_REQUIRED:
        reason = policy.reason if policy and policy.reason else '该命令需要管理员权限'
        return '命令需要管理员权限：%s' % reason
    reason = policy.reason if policy and policy.reason else '命令包含高危操作'
    return '%s，已被平台拦截' % reason


def is_dangerous_command(command):
    decision, policy = evaluate_command_policy(command)
    return decision in (COMMAND_BLOCKED, COMMAND_ADMIN_REQUIRED)


def task_retry_count():
    return max(0, int(getattr(settings, 'DEVOPS_TASK_RETRY_COUNT', 0) or 0))


def ssh_connect_timeout():
    return max(1, int(getattr(settings, 'DEVOPS_SSH_CONNECT_TIMEOUT_SECONDS', 10) or 10))


def command_timeout():
    return max(1, int(getattr(settings, 'DEVOPS_COMMAND_TIMEOUT_SECONDS', 60) or 60))


def command_output_max_bytes():
    return max(1, int(getattr(settings, 'DEVOPS_COMMAND_OUTPUT_MAX_BYTES', 204800) or 204800))


def execute_command_record(record, role=DevOpsRole.ROLE_OPERATOR):
    if not claim_pending_work(CommandExecution, record, CommandExecution.STATUS_RUNNING):
        return record

    decision, policy = evaluate_command_policy(record.command, role)
    if decision in (COMMAND_BLOCKED, COMMAND_ADMIN_REQUIRED):
        record.status = CommandExecution.STATUS_BLOCKED
        record.error = command_denied_message(decision, policy)
        record.finished_at = timezone.now()
        record.save()
        return record

    started = time.time()
    attempts = task_retry_count() + 1
    record.status = CommandExecution.STATUS_FAILED
    for attempt in range(1, attempts + 1):
        client = None
        try:
            client = create_host_ssh_client(record.host, timeout=ssh_connect_timeout())
            deadline = time.monotonic() + command_timeout()
            stdin, stdout, stderr = client.exec_command(record.command, timeout=command_timeout())
            record.exit_code, record.output, record.error = read_result(
                stdout.channel, command_output_max_bytes(), deadline)
            if record.exit_code == 0:
                record.status = CommandExecution.STATUS_SUCCESS
                record.failure_kind = ''
            elif record.exit_code is None:
                record.failure_kind = 'unknown'
                record.error = 'SSH结果未知，未重试'
            else:
                record.failure_kind = 'nonzero_exit'
                record.error = 'exit=%s %s' % (record.exit_code, record.error)
            break
        except Exception as exc:
            if client is not None:
                record.failure_kind = 'timeout' if isinstance(exc, TimeoutError) else 'unknown'
                record.error = 'SSH执行超时，结果未知' if isinstance(exc, TimeoutError) else 'SSH结果未知，未重试'
                break
            record.failure_kind = 'connect_timeout' if isinstance(exc, TimeoutError) else 'connection'
            record.error = 'SSH连接超时' if isinstance(exc, TimeoutError) else 'SSH连接失败'
        finally:
            if client:
                client.close()
    record.duration_ms = int((time.time() - started) * 1000)
    record.finished_at = timezone.now()
    record.save()
    return record


def execute_batch_task(task, role=DevOpsRole.ROLE_OPERATOR):
    if not claim_pending_work(BatchTask, task, BatchTask.STATUS_RUNNING):
        return task

    decision, policy = evaluate_command_policy(task.command, role)
    if decision != COMMAND_ALLOWED:
        task.status = BatchTask.STATUS_BLOCKED
        task.summary = command_denied_message(decision, policy)
        task.finished_at = timezone.now()
        task.save()
        for host in task.hosts.all():
            BatchTaskResult.objects.create(
                task=task,
                host=host,
                status=CommandExecution.STATUS_BLOCKED,
                error=task.summary,
            )
        return task

    success_count = 0
    failed_count = 0
    for host in task.hosts.all():
        with transaction.atomic():
            locked_task = BatchTask.objects.select_for_update().get(id=task.id)
            if locked_task.status != BatchTask.STATUS_RUNNING:
                task.refresh_from_db()
                return task
            result = BatchTaskResult.objects.filter(task=locked_task, host=host).order_by('id').first()
            if result and result.status != CommandExecution.STATUS_PENDING:
                continue
            if not result:
                result = BatchTaskResult.objects.create(task=locked_task, host=host)
            claimed = BatchTaskResult.objects.filter(
                id=result.id, status=CommandExecution.STATUS_PENDING,
            ).update(status=CommandExecution.STATUS_RUNNING)
            if not claimed:
                continue
        task.refresh_from_db()
        if task.status != BatchTask.STATUS_RUNNING:
            return task
        record = CommandExecution.objects.create(
            host=host,
            command=task.command,
            created_by=task.created_by,
        )
        attached = BatchTaskResult.objects.filter(
            id=result.id, status=CommandExecution.STATUS_RUNNING,
        ).update(command_execution=record)
        task.refresh_from_db()
        result.refresh_from_db()
        if not attached or task.status != BatchTask.STATUS_RUNNING or result.status != CommandExecution.STATUS_RUNNING:
            record.status = CommandExecution.STATUS_UNKNOWN
            record.failure_kind = 'late_worker'
            record.error = '任务已超时或被其他 Worker 抢占，未下发 SSH 命令'
            record.finished_at = timezone.now()
            record.save(update_fields=['status', 'failure_kind', 'error', 'finished_at'])
            continue
        execute_command_record(record, role)
        BatchTaskResult.objects.filter(
            id=result.id, status=CommandExecution.STATUS_RUNNING,
        ).update(
            command_execution=record,
            status=record.status,
            output=record.output,
            error=record.error,
            duration_ms=record.duration_ms,
        )
        if record.status == CommandExecution.STATUS_SUCCESS:
            success_count += 1
        else:
            failed_count += 1
    status = BatchTask.STATUS_PARTIAL if success_count and failed_count else (
        BatchTask.STATUS_SUCCESS if success_count else BatchTask.STATUS_FAILED
    )
    BatchTask.objects.filter(id=task.id, status=BatchTask.STATUS_RUNNING).update(
        status=status,
        summary='成功 %s 台，失败 %s 台' % (success_count, failed_count),
        finished_at=timezone.now(),
    )
    task.refresh_from_db()
    return task


def service_command(action, service_name):
    return 'systemctl %s %s' % (action, service_name)


def alert_fingerprint(host, metric):
    host_id = host.id if host else 'none'
    return '%s:%s' % (host_id, metric or 'general')


def is_alert_silenced(host, metric, now=None):
    now = now or timezone.now()
    silences = AlertSilence.objects.filter(starts_at__lte=now, ends_at__gte=now)
    return silences.filter(host=host, metric__in=[metric, '']).exists() or silences.filter(host__isnull=True, metric__in=[metric, '']).exists()


def record_alert(host, metric, message, level=AlertEvent.LEVEL_WARNING):
    now = timezone.now()
    fingerprint = alert_fingerprint(host, metric)
    active_statuses = [
        AlertEvent.STATUS_OPEN,
        AlertEvent.STATUS_PROCESSING,
        AlertEvent.STATUS_SILENCED,
    ]
    alert = AlertEvent.objects.filter(fingerprint=fingerprint, status__in=active_statuses).first()
    if alert:
        alert.repeat_count += 1
        alert.last_seen_at = now
        alert.message = message
        if is_alert_silenced(host, metric):
            alert.status = AlertEvent.STATUS_SILENCED
            alert.remark = '命中静默规则'
        alert.save(update_fields=['repeat_count', 'last_seen_at', 'message', 'status', 'remark', 'updated_at'])
        if alert.status == AlertEvent.STATUS_SILENCED:
            _cancel_oncall_escalations(alert, AlertOnCallEscalation.STATUS_CANCELLED, now=now)
        return alert, False

    status = AlertEvent.STATUS_SILENCED if is_alert_silenced(host, metric) else AlertEvent.STATUS_OPEN
    alert = AlertEvent.objects.create(
        host=host,
        level=level,
        metric=metric,
        message=message,
        status=status,
        fingerprint=fingerprint,
        first_seen_at=now,
        last_seen_at=now,
        remark='命中静默规则' if status == AlertEvent.STATUS_SILENCED else '',
    )
    if alert.status != AlertEvent.STATUS_SILENCED:
        notify_alert(alert)
        create_critical_alert_incident(alert)
    return alert, True


def resolve_alert(host, metric, message='指标已恢复正常'):
    fingerprint = alert_fingerprint(host, metric)
    active_statuses = [
        AlertEvent.STATUS_OPEN,
        AlertEvent.STATUS_PROCESSING,
        AlertEvent.STATUS_SILENCED,
    ]
    alert = AlertEvent.objects.filter(fingerprint=fingerprint, status__in=active_statuses).first()
    if not alert:
        return None
    alert = update_alert_status(
        alert,
        AlertEvent.STATUS_RESOLVED,
        handler='system',
        remark=message,
    )
    try:
        from monitor.services import send_alert_event_notifications
        send_alert_event_notifications(alert, status=AlertEvent.STATUS_RESOLVED)
    except Exception:
        pass
    return alert


def compliance_metric(baseline):
    return 'compliance:%s' % baseline.id


def compliance_scan_command(baseline):
    if baseline.baseline_type == ComplianceBaseline.TYPE_SERVICE_ACTIVE:
        if not re.match(r'^[A-Za-z0-9_.@:-]+$', baseline.service_name or ''):
            return None, ''
        return 'systemctl is-active -- %s' % shlex.quote(baseline.service_name), 'active'
    path = baseline.file_path or ''
    sha = (baseline.expected_sha256 or '').lower()
    if (baseline.baseline_type != ComplianceBaseline.TYPE_FILE_SHA256 or not path.startswith('/')
            or '\x00' in path or '\n' in path or '\r' in path
            or posixpath.normpath(path) != path or not re.match(r'^[a-f0-9]{64}$', sha)):
        return None, ''
    return 'sha256sum -- %s' % shlex.quote(path), sha


def scan_compliance_baseline(baseline):
    """Scan a fixed, validated baseline without accepting arbitrary commands."""
    scanned = 0
    command, expected = compliance_scan_command(baseline)
    for host in baseline.hosts.all():
        client = None
        state = ComplianceResult.STATE_ERROR
        actual_value = ''
        try:
            if not command:
                raise ValueError('invalid compliance baseline')
            client = create_host_ssh_client(host, timeout=ssh_connect_timeout())
            stdin, stdout, stderr = client.exec_command(command, timeout=command_timeout())
            output = (stdout.read() or b'').decode('utf-8', 'ignore').strip()
            if baseline.baseline_type == ComplianceBaseline.TYPE_FILE_SHA256:
                actual_value = output.split()[0].lower() if output else ''
                if not re.match(r'^[a-f0-9]{64}$', actual_value):
                    actual_value = ''
            else:
                actual_value = output[:100]
            state = ComplianceResult.STATE_COMPLIANT if actual_value == expected else ComplianceResult.STATE_DRIFT
        except Exception:
            state = ComplianceResult.STATE_ERROR
        finally:
            if client:
                client.close()
        ComplianceResult.objects.update_or_create(
            baseline=baseline, host=host,
            defaults={'state': state, 'actual_value': actual_value},
        )
        if state == ComplianceResult.STATE_DRIFT:
            record_alert(host, compliance_metric(baseline), '合规基线“%s”存在漂移' % baseline.name, AlertEvent.LEVEL_WARNING)
        elif state == ComplianceResult.STATE_COMPLIANT:
            resolve_alert(host, compliance_metric(baseline), '合规基线“%s”已恢复' % baseline.name)
        scanned += 1
    return scanned


def scan_compliance_baselines():
    return sum(scan_compliance_baseline(baseline) for baseline in ComplianceBaseline.objects.prefetch_related('hosts'))


def dingtalk_signed_url(url, secret):
    if not secret:
        return url
    timestamp = str(int(time.time() * 1000))
    string_to_sign = '%s\n%s' % (timestamp, secret)
    digest = hmac.new(
        secret.encode('utf-8'),
        string_to_sign.encode('utf-8'),
        hashlib.sha256,
    ).digest()
    sign = urlparse.quote_plus(base64.b64encode(digest))
    separator = '&' if '?' in url else '?'
    return '%s%stimestamp=%s&sign=%s' % (url, separator, timestamp, sign)


def build_wecom_approval_link(approval):
    """Create an expiring navigation link; authorization remains server-side."""
    base_url = (getattr(settings, 'PLATFORM_PUBLIC_BASE_URL', '') or '').rstrip('/')
    if not base_url or not getattr(approval, 'id', None):
        return ''
    token = TimestampSigner(salt='devops.wecom.approval').sign(str(approval.id))
    return '%s/devops/wecom/approvals/%s/?token=%s' % (
        base_url, approval.id, urlparse.quote(token, safe=''),
    )


def valid_wecom_approval_link(approval_id, token):
    if not approval_id or not token:
        return False
    try:
        value = TimestampSigner(salt='devops.wecom.approval').unsign(
            token, max_age=max(60, int(getattr(settings, 'WECOM_APPROVAL_LINK_TTL_SECONDS', 900))),
        )
    except Exception:
        return False
    return str(approval_id) == value


def notification_payload(channel, event_type, title, content, wecom_link=''):
    if channel.channel_type in (NotificationChannel.TYPE_WECOM, NotificationChannel.TYPE_DINGTALK):
        if channel.channel_type == NotificationChannel.TYPE_WECOM and wecom_link:
            content = '%s\n[在平台中处理](%s)' % (content, wecom_link)
        return {
            'msgtype': 'text',
            'text': {
                'content': '%s\n%s' % (title, content),
            },
        }
    return {
        'event_type': event_type,
        'title': title,
        'content': content,
    }


def notification_failure(category, attempt_count, summary):
    return {
        'status': NotificationLog.STATUS_FAILED,
        'failure_category': category,
        'attempt_count': attempt_count,
        'response': summary,
    }


def send_notification_channel(channel, event_type, title, content, wecom_link='', managed=False):
    dedup_seconds = 0 if managed else getattr(settings, 'NOTIFICATION_DEDUP_SECONDS', 300)
    if dedup_seconds:
        since = timezone.now() - timezone.timedelta(seconds=dedup_seconds)
        recent = NotificationLog.objects.filter(
            channel=channel,
            event_type=event_type,
            title=title,
            content=content,
            created_at__gte=since,
            status=NotificationLog.STATUS_SUCCESS,
            attempt_count__gt=0,
        ).exists()
        if recent:
            return NotificationLog.objects.create(
                channel=channel,
                event_type=event_type,
                title=title,
                content=content,
                status=NotificationLog.STATUS_SUCCESS,
                response='deduped: %s秒内重复通知已跳过' % dedup_seconds,
                attempt_count=0,
            )

    url = channel.decrypted_webhook_url
    if not url:
        return NotificationLog.objects.create(
            channel=channel,
            event_type=event_type,
            title=title,
            content=content,
            **notification_failure('configuration', 0, '渠道配置不可用'),
        )

    if channel.channel_type == NotificationChannel.TYPE_DINGTALK:
        url = dingtalk_signed_url(url, channel.decrypted_secret)

    payload = notification_payload(channel, event_type, title, content, wecom_link=wecom_link)
    attempts = max(1, int(getattr(settings, 'NOTIFICATION_RETRY_COUNT', 0) or 0) + 1)
    if managed:
        attempts = 1
    timeout = max(1, int(getattr(settings, 'NOTIFICATION_TIMEOUT_SECONDS', 5) or 5))
    status = NotificationLog.STATUS_FAILED
    failure_category = 'request_error'
    response_message = '请求失败'
    for attempt in range(1, attempts + 1):
        try:
            response = requests.post(url, json=payload, timeout=timeout)
            response_message = 'HTTP %s' % response.status_code
            status = NotificationLog.STATUS_SUCCESS if 200 <= response.status_code < 300 else NotificationLog.STATUS_FAILED
            if channel.channel_type in ('wecom', 'dingtalk') and getattr(response, 'text', ''):
                if isinstance(response.text, str) and json.loads(response.text).get('errcode') not in (0, '0'):
                    status = NotificationLog.STATUS_FAILED
            failure_category = '' if status == NotificationLog.STATUS_SUCCESS else 'http_error'
        except Exception as exc:
            exception_name = exc.__class__.__name__.lower()
            failure_category = 'timeout' if 'timeout' in exception_name else 'request_error'
            response_message = '请求超时' if failure_category == 'timeout' else '请求异常'
            status = NotificationLog.STATUS_FAILED
        if status == NotificationLog.STATUS_SUCCESS:
            break
    if attempts > 1:
        response_message = '%s（已尝试 %s 次）' % (response_message, attempt)
    return NotificationLog.objects.create(
        channel=channel,
        event_type=event_type,
        title=title,
        content=content,
        status=status,
        response=response_message,
        failure_category=failure_category,
        attempt_count=attempt,
    )


def render_notification_template(event_type, title, content, values=None):
    template = NotificationTemplate.objects.filter(event_type=event_type).first()
    if not template:
        return title, content
    values = values or {}
    replacements = {
        '{{title}}': title,
        '{{content}}': content,
    }
    for key, value in values.items():
        replacements['{{%s}}' % key] = str(value or '-')

    def replace_fixed(text):
        for placeholder, value in replacements.items():
            text = text.replace(placeholder, value)
        return text

    return (
        replace_fixed(template.title_template) if template.title_template else title,
        replace_fixed(template.content_template) if template.content_template else content,
    )


def alert_level_rank(level):
    return {
        AlertEvent.LEVEL_INFO: 1,
        AlertEvent.LEVEL_WARNING: 2,
        AlertEvent.LEVEL_CRITICAL: 3,
    }.get(level, 0)


def send_notifications(event_type, title, content, template_values=None, escalation_alert=None, wecom_link=''):
    title, content = render_notification_template(event_type, title, content, template_values)
    channels = NotificationChannel.objects.filter(enabled=True)
    if event_type == NotificationLog.EVENT_ALERT:
        channels = channels.filter(notify_alert=True)
    elif event_type == NotificationLog.EVENT_APPROVAL:
        channels = channels.filter(notify_approval=True)
    elif event_type == NotificationLog.EVENT_DEPLOYMENT:
        channels = channels.filter(notify_deployment=True)
    channels = list(channels)
    if event_type == NotificationLog.EVENT_ALERT and escalation_alert:
        rule = AlertNotificationEscalation.objects.select_related('channel').filter(enabled=True).first()
        if rule and rule.channel and rule.channel.enabled and alert_level_rank(escalation_alert.level) >= alert_level_rank(rule.minimum_level):
            if rule.channel_id not in [channel.id for channel in channels]:
                channels.append(rule.channel)
    logs = []
    for channel in channels:
        if event_type == 'alert' and isinstance(escalation_alert, AlertEvent) and escalation_alert.pk:
            from monitor.outbox import deliver, enqueue
            result = deliver(enqueue(escalation_alert, 'devops', channel.pk))
            if result and result.get('log'):
                logs.append(result['log'])
        else:
            logs.append(send_notification_channel(channel, event_type, title, content, wecom_link=wecom_link))
    return logs


ONCALL_ESCALATION_DELAY = timedelta(minutes=15)


def _alert_notification_details(alert):
    host_name = alert.host.linux_name if alert.host else '-'
    title = '告警通知：%s %s' % (host_name, alert.metric or 'general')
    content = '级别：%s\n状态：%s\n内容：%s' % (
        alert.get_level_display() if hasattr(alert, 'get_level_display') else alert.level,
        alert.get_status_display() if hasattr(alert, 'get_status_display') else alert.status,
        alert.message,
    )
    values = {
        'host': host_name,
        'metric': alert.metric or 'general',
        'level': alert.level,
        'status': alert.status,
        'message': alert.message,
    }
    return title, content, values


def _alert_notification_message(alert):
    title, content, values = _alert_notification_details(alert)
    return render_notification_template(
        NotificationLog.EVENT_ALERT,
        title,
        content,
        values=values,
    )


def _matching_oncall_policies(alert):
    if not alert.host_id:
        return ServiceOnCallPolicy.objects.none()
    return ServiceOnCallPolicy.objects.filter(
        enabled=True,
        service__hosts=alert.host_id,
    ).select_related('service', 'primary_channel', 'backup_channel').order_by('service__name', 'id')


def resolve_oncall_primary_route(policy, at=None):
    """Resolve a weekly Shanghai-time rotation without changing policy state."""
    if type(policy) is not ServiceOnCallPolicy:
        return None
    fallback = {
        'user': policy.primary_user,
        'channel': policy.primary_channel,
        'member': None,
    }
    if at is None:
        at = timezone.now()
    if not isinstance(at, datetime) or timezone.is_naive(at):
        return fallback
    try:
        members = [
            member for member in policy.rotation_members.filter(enabled=True).select_related(
                'user', 'channel'
            ).order_by('position', 'id')
            if type(member.user) is User
            and type(member.channel) is NotificationChannel
            and member.channel.enabled
        ]
    except Exception:
        return fallback
    if not members:
        return fallback
    try:
        local_time = at.astimezone(ONCALL_ROTATION_TIMEZONE)
        week_index = (local_time.date() - ONCALL_ROTATION_EPOCH.date()).days // 7
        member = members[week_index % len(members)]
    except Exception:
        return fallback
    return {'user': member.user, 'channel': member.channel, 'member': member}


def inspect_oncall_coverage():
    """Return a read-only, secret-free coverage assessment for every service."""
    services = ServiceCatalog.objects.select_related(
        'oncall_policy__primary_channel',
        'oncall_policy__backup_channel',
    ).prefetch_related(
        models.Prefetch(
            'oncall_policy__rotation_members',
            queryset=ServiceOnCallRotationMember.objects.select_related('channel').order_by(
                'position', 'id'
            ),
        )
    ).order_by('name', 'id')
    results = []
    for service in services:
        issues = []
        try:
            policy = service.oncall_policy
        except ServiceOnCallPolicy.DoesNotExist:
            policy = None
        if not policy:
            issues.append({
                'code': 'missing_policy',
                'message': '未配置服务值班策略',
            })
        else:
            if not policy.enabled:
                issues.append({
                    'code': 'policy_disabled',
                    'message': '服务值班策略已停用',
                })
            if not policy.primary_channel.enabled:
                issues.append({
                    'code': 'primary_channel_disabled',
                    'message': '主值班通知渠道已停用',
                })
            if not policy.backup_channel.enabled:
                issues.append({
                    'code': 'backup_channel_disabled',
                    'message': '备值班通知渠道已停用',
                })
            members = list(policy.rotation_members.all())
            if members:
                enabled_members = [member for member in members if member.enabled]
                usable_members = [
                    member for member in enabled_members if member.channel.enabled
                ]
                if not usable_members:
                    issues.append({
                        'code': 'rotation_unavailable',
                        'message': '轮值名单存在但没有可用的启用成员',
                    })
                positions = [member.position for member in enabled_members]
                if positions and positions != list(range(1, len(positions) + 1)):
                    issues.append({
                        'code': 'rotation_positions_non_contiguous',
                        'message': '启用轮值成员的位置不连续',
                    })
        results.append({
            'service_id': service.id,
            'service_name': service.name,
            'status': 'risk' if issues else 'healthy',
            'issues': issues,
        })
    return results


def _notify_alert_oncall(alert, now=None):
    """Deliver a newly opened service alert to its primary on-call routes only."""
    policies = list(_matching_oncall_policies(alert))
    if not policies:
        return [], False

    now = now or timezone.now()
    title, content = _alert_notification_message(alert)
    logs = []
    for policy in policies:
        escalation, created = AlertOnCallEscalation.objects.get_or_create(
            alert=alert,
            service=policy.service,
            defaults={
                'policy': policy,
                'primary_notified_at': now,
            },
        )
        if not created:
            continue
        route = resolve_oncall_primary_route(policy, at=now)
        channel = route['channel'] if route else policy.primary_channel
        if not channel.enabled:
            escalation.failure_category = 'primary_channel_unavailable'
            escalation.save(update_fields=['failure_category', 'updated_at'])
            continue
        log = send_notification_channel(channel, NotificationLog.EVENT_ALERT, title, content)
        logs.append(log)
        if log.status == NotificationLog.STATUS_FAILED:
            escalation.failure_category = 'primary_%s' % (log.failure_category or 'send_failed')
            escalation.save(update_fields=['failure_category', 'updated_at'])
    return logs, True


def _cancel_oncall_escalations(alert, status, now=None):
    now = now or timezone.now()
    updates = {'status': status, 'updated_at': now}
    if status == AlertOnCallEscalation.STATUS_ACKNOWLEDGED:
        updates['acknowledged_at'] = now
    else:
        updates['cancelled_at'] = now
    return AlertOnCallEscalation.objects.filter(
        alert=alert,
        status=AlertOnCallEscalation.STATUS_ACTIVE,
    ).update(**updates)


def process_due_oncall_escalations(now=None):
    """Send a single backup notification after 15 minutes of an open alert.

    This scheduler is intentionally limited to database state and the existing
    notification sender. It never changes the alert lifecycle itself.
    """
    now = now or timezone.now()
    due_at = now - ONCALL_ESCALATION_DELAY
    result = {'scanned': 0, 'escalated': 0, 'cancelled': 0, 'errors': 0}
    escalations = AlertOnCallEscalation.objects.filter(
        status=AlertOnCallEscalation.STATUS_ACTIVE,
        primary_notified_at__lte=due_at,
        backup_claimed_at__isnull=True,
    ).select_related(
        'alert', 'service', 'policy', 'policy__backup_channel'
    ).order_by('id')
    for escalation in escalations:
        result['scanned'] += 1
        if escalation.alert.status != AlertEvent.STATUS_OPEN:
            _cancel_oncall_escalations(
                escalation.alert,
                AlertOnCallEscalation.STATUS_ACKNOWLEDGED
                if escalation.alert.status == AlertEvent.STATUS_PROCESSING
                else AlertOnCallEscalation.STATUS_CANCELLED,
                now=now,
            )
            result['cancelled'] += 1
            continue
        policy = escalation.policy
        if not policy or not policy.enabled:
            updated = AlertOnCallEscalation.objects.filter(
                id=escalation.id, status=AlertOnCallEscalation.STATUS_ACTIVE,
                backup_claimed_at__isnull=True,
            ).update(
                status=AlertOnCallEscalation.STATUS_CANCELLED,
                cancelled_at=now,
                updated_at=now,
            )
            result['cancelled'] += updated
            continue
        channel = policy.backup_channel
        if not channel.enabled:
            updated = AlertOnCallEscalation.objects.filter(
                id=escalation.id, status=AlertOnCallEscalation.STATUS_ACTIVE,
                backup_claimed_at__isnull=True,
            ).update(
                status=AlertOnCallEscalation.STATUS_FAILED,
                failure_category='backup_channel_unavailable',
                updated_at=now,
            )
            result['errors'] += updated
            continue
        claimed = AlertOnCallEscalation.objects.filter(
            id=escalation.id,
            status=AlertOnCallEscalation.STATUS_ACTIVE,
            backup_claimed_at__isnull=True,
        ).update(backup_claimed_at=now, updated_at=now)
        if not claimed:
            continue
        title, content = _alert_notification_message(escalation.alert)
        log = send_notification_channel(channel, NotificationLog.EVENT_ALERT, title, content)
        fields = {
            'backup_notified_at': now,
            'status': AlertOnCallEscalation.STATUS_ESCALATED,
            'updated_at': now,
        }
        if log.status == NotificationLog.STATUS_FAILED:
            fields['failure_category'] = 'backup_%s' % (log.failure_category or 'send_failed')
            fields['status'] = AlertOnCallEscalation.STATUS_FAILED
            result['errors'] += 1
        else:
            result['escalated'] += 1
        AlertOnCallEscalation.objects.filter(id=escalation.id).update(**fields)
    return result


def notify_alert(alert):
    logs, oncall_matched = _notify_alert_oncall(alert)
    if oncall_matched:
        return logs
    title, content, values = _alert_notification_details(alert)
    logs = send_notifications(
        NotificationLog.EVENT_ALERT, title, content,
        template_values=values, escalation_alert=alert,
    )
    try:
        from monitor.services import send_alert_event_notifications
        send_alert_event_notifications(alert, status=alert.status)
    except Exception:
        pass
    return logs


def notify_approval(approval, action):
    title = '审批%s：%s' % (action, approval.title)
    content = '类型：%s\n状态：%s\n申请人：%s\n审批人：%s\n原因：%s\n意见：%s' % (
        approval.get_request_type_display(),
        approval.get_status_display(),
        approval.requester or '-',
        approval.approver or '-',
        approval.reason or '-',
        approval.comment or '-',
    )
    return send_notifications(NotificationLog.EVENT_APPROVAL, title, content, {
        'title': approval.title,
        'status': approval.status,
        'requester': approval.requester,
        'approver': approval.approver,
    }, wecom_link=build_wecom_approval_link(approval))


def notify_deployment(release, action='发布结果'):
    title = '%s：%s %s' % (action, release.app.name, release.version)
    content = '状态：%s\n摘要：%s\n提交人：%s' % (
        release.get_status_display(),
        release.summary or '-',
        release.created_by or '-',
    )
    return send_notifications(NotificationLog.EVENT_DEPLOYMENT, title, content, {
        'app': release.app.name,
        'version': release.version,
        'status': release.status,
        'summary': release.summary,
    })


def update_alert_status(alert, to_status, handler='', remark='', from_status=None):
    from_status = from_status if from_status is not None else alert.status
    alert.status = to_status
    alert.handler = handler
    alert.remark = remark
    alert.save()
    AlertHistory.objects.create(
        alert=alert,
        from_status=from_status,
        to_status=to_status,
        handler=handler,
        remark=remark,
    )
    if to_status == AlertEvent.STATUS_PROCESSING:
        _cancel_oncall_escalations(alert, AlertOnCallEscalation.STATUS_ACKNOWLEDGED)
    elif to_status in (
            AlertEvent.STATUS_SILENCED,
            AlertEvent.STATUS_RESOLVED,
            AlertEvent.STATUS_CLOSED,
    ):
        _cancel_oncall_escalations(alert, AlertOnCallEscalation.STATUS_CANCELLED)
    return alert


def record_metric_sample(host, metric, value, collected_at=None, unit='percent'):
    return MetricSample.objects.create(
        host=host,
        metric=metric,
        value=float(value),
        unit=unit,
        collected_at=collected_at or timezone.now(),
    )


def cleanup_metric_samples(retention_days=None, now=None):
    days = retention_days
    if days is None:
        days = int(getattr(settings, 'METRIC_SAMPLE_RETENTION_DAYS', 0) or 0)
    days = int(days or 0)
    if days <= 0:
        return 0
    cutoff = (now or timezone.now()) - timezone.timedelta(days=days)
    deleted, details = MetricSample.objects.filter(collected_at__lt=cutoff).delete()
    return deleted


def cleanup_service_slo_evaluations(retention_days=None, now=None):
    """Remove only expired bounded SLO state summaries."""
    days = retention_days
    if days is None:
        days = int(getattr(settings, 'SERVICE_SLO_EVALUATION_RETENTION_DAYS', 90) or 0)
    days = int(days or 0)
    if days <= 0:
        return 0
    cutoff = (now or timezone.now()) - timezone.timedelta(days=days)
    deleted, details = ServiceSloEvaluation.objects.filter(evaluated_at__lt=cutoff).delete()
    return deleted


def latest_metric_map(hosts=None):
    hosts = hosts or []
    host_ids = [host.id for host in hosts]
    samples = MetricSample.objects.filter(host_id__in=host_ids) if host_ids else MetricSample.objects.none()
    result = {}
    for sample in samples.order_by('host_id', 'metric', '-collected_at'):
        key = (sample.host_id, sample.metric)
        if key not in result:
            result[key] = sample
    return result


CAPACITY_FORECAST_WINDOW_DAYS = 30
CAPACITY_FORECAST_MAX_DAYS = 365
CAPACITY_FORECAST_MAX_HOSTS = 50
CAPACITY_FORECAST_MIN_SAMPLES = 3


def _capacity_percent(value):
    try:
        percent = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(percent):
        return None
    percent = percent * 100 if 0 <= percent <= 1 else percent
    return percent if 0 <= percent <= 100 else None


def forecast_host_capacity(hosts, now=None):
    """Return a bounded, safe capacity forecast for the supplied hosts."""
    now = now or timezone.now()
    hosts = list(hosts)[:CAPACITY_FORECAST_MAX_HOSTS]
    host_ids = [host.id for host in hosts]
    metrics = (
        MetricSample.METRIC_CPU,
        MetricSample.METRIC_MEMORY,
        MetricSample.METRIC_DISK,
    )
    samples_by_key = {(host.id, metric): {} for host in hosts for metric in metrics}
    cutoff = now - timezone.timedelta(days=CAPACITY_FORECAST_WINDOW_DAYS)
    samples = MetricSample.objects.filter(
        host_id__in=host_ids,
        metric__in=metrics,
        collected_at__gte=cutoff,
        collected_at__lte=now,
    ).order_by('host_id', 'metric', 'collected_at', 'id')
    for sample in samples.iterator():
        value = _capacity_percent(sample.value)
        if value is None:
            continue
        key = (sample.host_id, sample.metric)
        # A later row for the same timestamp replaces the earlier duplicate.
        samples_by_key[key][sample.collected_at] = value

    forecasts = []
    for host in hosts:
        safe_host = {'id': host.id, 'name': host.linux_name}
        for metric in metrics:
            points = sorted(samples_by_key[(host.id, metric)].items())
            result = {
                'host': safe_host,
                'metric': metric,
                'state': 'insufficient_data',
                'sample_count': len(points),
            }
            if len(points) < CAPACITY_FORECAST_MIN_SAMPLES:
                forecasts.append(result)
                continue

            x_values = [(point[0] - now).total_seconds() / 86400.0 for point in points]
            y_values = [point[1] for point in points]
            if y_values[-1] >= 100:
                result['state'] = 'risk'
                result['days_to_threshold'] = 1
                forecasts.append(result)
                continue
            x_mean = sum(x_values) / len(x_values)
            y_mean = sum(y_values) / len(y_values)
            denominator = sum((value - x_mean) ** 2 for value in x_values)
            if not denominator:
                forecasts.append(result)
                continue
            slope = sum(
                (x_value - x_mean) * (y_value - y_mean)
                for x_value, y_value in zip(x_values, y_values)
            ) / denominator
            current = y_mean + slope * (0 - x_mean)
            if not math.isfinite(slope) or not math.isfinite(current):
                forecasts.append(result)
                continue
            if current >= 100:
                result['state'] = 'risk'
                result['days_to_threshold'] = 1
                forecasts.append(result)
                continue
            if slope <= 0:
                result['state'] = 'stable'
                forecasts.append(result)
                continue
            days = max(1, int(math.ceil((100.0 - current) / slope)))
            if days <= CAPACITY_FORECAST_MAX_DAYS:
                result['state'] = 'risk'
                result['days_to_threshold'] = days
            else:
                result['state'] = 'stable'
            forecasts.append(result)
    return forecasts


def _capacity_simulation_risk(cpu_percent, memory_percent):
    values = [value for value in (cpu_percent, memory_percent) if value is not None]
    if not values:
        return 'unknown'
    highest = max(values)
    if highest >= 90:
        return 'high'
    if highest >= 75:
        return 'medium'
    return 'low'


def simulate_capacity_cost_change(hosts, costs, cpu_delta_percent, memory_delta_percent, instance_delta):
    """Calculate scoped capacity and cost aggregates without writes or external calls."""
    hosts = list(hosts)
    latest_metrics = latest_metric_map(hosts)
    metric_values = {
        MetricSample.METRIC_CPU: [],
        MetricSample.METRIC_MEMORY: [],
    }
    sampled_host_ids = set()
    for host in hosts:
        for metric in metric_values:
            sample = latest_metrics.get((host.id, metric))
            value = _capacity_percent(sample.value) if sample else None
            if value is not None:
                metric_values[metric].append(value)
                sampled_host_ids.add(host.id)

    def average(metric):
        values = metric_values[metric]
        return sum(values) / len(values) if values else None

    baseline_cpu = average(MetricSample.METRIC_CPU)
    baseline_memory = average(MetricSample.METRIC_MEMORY)
    baseline_host_count = len(hosts)
    projected_host_count = max(1, baseline_host_count + instance_delta)
    capacity_factor = float(baseline_host_count) / projected_host_count if baseline_host_count else 1.0
    projected_cpu = (
        baseline_cpu * (1 + (cpu_delta_percent / 100.0)) * capacity_factor
        if baseline_cpu is not None else None
    )
    projected_memory = (
        baseline_memory * (1 + (memory_delta_percent / 100.0)) * capacity_factor
        if baseline_memory is not None else None
    )

    latest_costs = {}
    for cost in costs.order_by('resource_id', 'currency', '-cost_date', '-id').iterator():
        latest_costs.setdefault((cost.resource_id, cost.currency), cost)
    totals = {}
    counts = {}
    for cost in latest_costs.values():
        totals[cost.currency] = totals.get(cost.currency, Decimal('0')) + cost.amount
        counts[cost.currency] = counts.get(cost.currency, 0) + 1
    cost_summaries = []
    for currency in sorted(totals):
        baseline = totals[currency].quantize(Decimal('0.0001'))
        projected_count = max(0, counts[currency] + instance_delta)
        projected = (baseline * Decimal(projected_count) / Decimal(counts[currency])).quantize(Decimal('0.0001'))
        cost_summaries.append({
            'currency': currency,
            'baseline_daily': str(baseline),
            'projected_daily': str(projected),
            'delta_daily': str((projected - baseline).quantize(Decimal('0.0001'))),
        })
    return {
        'capacity': {
            'baseline_risk': _capacity_simulation_risk(baseline_cpu, baseline_memory),
            'projected_risk': _capacity_simulation_risk(projected_cpu, projected_memory),
            'sampled_host_count': len(sampled_host_ids),
        },
        'costs': cost_summaries,
    }


def deployment_risk_preview(hosts, now=None):
    """Return read-only deployment risk data for the selected hosts."""
    hosts = list(hosts)
    host_ids = [host.id for host in hosts]
    if not host_ids:
        return {
            'hosts': hosts,
            'active_alerts': AlertEvent.objects.none(),
            'recent_releases': DeploymentRelease.objects.none(),
            'pending_approvals': ApprovalRequest.objects.none(),
            'host_metrics': [],
        }

    cutoff = (now or timezone.now()) - timezone.timedelta(hours=24)
    active_alerts = AlertEvent.objects.filter(
        host_id__in=host_ids,
        status__in=(AlertEvent.STATUS_OPEN, AlertEvent.STATUS_PROCESSING),
    ).select_related('host')
    recent_releases = DeploymentRelease.objects.filter(
        hosts__in=host_ids,
        created_at__gte=cutoff,
    ).select_related('app').distinct()
    pending_approvals = ApprovalRequest.objects.filter(
        request_type__in=(ApprovalRequest.TYPE_DEPLOYMENT, ApprovalRequest.TYPE_ROLLBACK),
        status=ApprovalRequest.STATUS_PENDING,
        deployment_release__hosts__in=host_ids,
    ).select_related('deployment_release__app').distinct()
    metrics = latest_metric_map(hosts)
    host_metrics = []
    for host in hosts:
        host_metrics.append({
            'host': host,
            'cpu': metrics.get((host.id, MetricSample.METRIC_CPU)),
            'memory': metrics.get((host.id, MetricSample.METRIC_MEMORY)),
            'disk': metrics.get((host.id, MetricSample.METRIC_DISK)),
        })
    return {
        'hosts': hosts,
        'active_alerts': active_alerts,
        'recent_releases': recent_releases,
        'pending_approvals': pending_approvals,
        'host_metrics': host_metrics,
    }


def active_maintenance_windows_for_hosts(hosts, now=None):
    """Return enabled windows that affect the supplied hosts through topology.

    A service-scoped window affects every host associated with that service.  The
    query intentionally returns only window metadata; callers must still enforce
    their own DevOps role and host-scope checks before rendering it.
    """
    host_ids = [host.id for host in hosts if getattr(host, 'id', None)]
    if not host_ids:
        return MaintenanceWindow.objects.none()
    current = now or timezone.now()
    return MaintenanceWindow.objects.filter(
        enabled=True,
        starts_at__lte=current,
        ends_at__gte=current,
    ).filter(
        models.Q(hosts__id__in=host_ids) |
        models.Q(services__hosts__id__in=host_ids)
    ).distinct()


def active_maintenance_windows_for_host(host, now=None):
    return active_maintenance_windows_for_hosts([host], now=now)


def active_maintenance_windows_for_release(release, now=None):
    """Find active host- or service-scoped windows matching a release.

    Services are resolved both from their topology hosts and from the existing
    project-to-deployment-app relation, so an application can be covered before
    its host assignment is populated.
    """
    current = now or timezone.now()
    host_ids = list(release.hosts.values_list('id', flat=True))
    service_ids = list(ServiceCatalog.objects.filter(
        devops_projects__deployment_apps=release.app,
    ).values_list('id', flat=True).distinct())
    if not host_ids and not service_ids:
        return MaintenanceWindow.objects.none()
    matches = models.Q()
    if host_ids:
        matches |= models.Q(hosts__id__in=host_ids)
        matches |= models.Q(services__hosts__id__in=host_ids)
    if service_ids:
        matches |= models.Q(services__id__in=service_ids)
    return MaintenanceWindow.objects.filter(
        enabled=True,
        starts_at__lte=current,
        ends_at__gte=current,
    ).filter(matches).distinct()


@transaction.atomic
def require_deployment_maintenance_approval(release, requester='', now=None):
    """Create or reuse a deployment approval when an active window applies.

    The caller is responsible for deciding whether to execute immediately.  A
    final approval is never reused, which keeps a later maintenance window from
    being silently approved by an earlier completed request.
    """
    # Lock the parent release so concurrent submission retries cannot create two
    # pending approvals for the same maintenance window.
    release = DeploymentRelease.objects.select_for_update().get(pk=release.pk)
    windows = active_maintenance_windows_for_release(release, now=now)
    if not windows.exists():
        return None
    approval = ApprovalRequest.objects.filter(
        request_type=ApprovalRequest.TYPE_DEPLOYMENT,
        deployment_release=release,
        status__in=(ApprovalRequest.STATUS_PENDING, ApprovalRequest.STATUS_APPROVED),
    ).order_by('-created_at').first()
    if approval:
        return approval
    names = list(windows.values_list('name', flat=True)[:5])
    reason = '维护窗口要求审批：%s' % '、'.join(names)
    approval = create_deployment_approval(release, requester=requester, reason=reason[:500])
    return approval


SLO_PROMETHEUS_QUERY_TEMPLATES = {
    ServiceSlo.KIND_AVAILABILITY: 'avg(up{{{selector}}})',
    ServiceSlo.KIND_LATENCY: (
        'histogram_quantile(0.95, sum(rate(http_request_duration_seconds_bucket{{{selector}}}[{window}m])) by (le))'
    ),
    ServiceSlo.KIND_ERROR_RATE: (
        'sum(rate(http_requests_total{{code=~"5..",{selector}}}[{window}m])) / '
        'sum(rate(http_requests_total{{{selector}}}[{window}m]))'
    ),
}


def _service_slo_query(slo):
    """Render only one of the fixed server-owned Prometheus query templates."""
    template = SLO_PROMETHEUS_QUERY_TEMPLATES.get(slo.metric_kind)
    if not template:
        return None
    window = int(slo.window_minutes)
    if window < 1 or window > 10080:
        return None
    # The selector is server-rendered from a bounded catalog identifier; callers
    # cannot supply PromQL or alter the fixed query structure.
    selector = 'service=%s' % json.dumps(slo.service.name)
    return template.format(selector=selector, window=window)


def _service_slo_numeric_result(body):
    try:
        data = body['data']
        result_type = data['resultType']
        result = data['result']
        if result_type in ('scalar', 'string'):
            value = result[1]
        elif result_type == 'vector' and len(result) == 1:
            value = result[0]['value'][1]
        else:
            return None
        value = float(value)
    except (KeyError, TypeError, ValueError, IndexError):
        return None
    return value if math.isfinite(value) else None


def _service_slo_display_value(slo, value):
    if slo.metric_kind == ServiceSlo.KIND_AVAILABILITY:
        return value * 100, '%0.3f%%' % (value * 100)
    if slo.metric_kind == ServiceSlo.KIND_ERROR_RATE:
        return value * 100, '%0.3f%%' % (value * 100)
    if slo.metric_kind == ServiceSlo.KIND_LATENCY:
        return value * 1000, '%0.3f ms' % (value * 1000)
    return None, ''


def _service_slo_budget_snapshot(slo, displayed):
    """Return safe error-budget values only for percentage-based SLOs."""
    if displayed is None or slo.metric_kind not in (
            ServiceSlo.KIND_AVAILABILITY, ServiceSlo.KIND_ERROR_RATE):
        return None, None
    target = float(slo.target)
    if slo.metric_kind == ServiceSlo.KIND_AVAILABILITY:
        allowed_error = 100 - target
        observed_error = 100 - displayed
    else:
        allowed_error = target
        observed_error = displayed
    if allowed_error <= 0:
        return None, None
    burn_rate = max(0, observed_error / allowed_error)
    budget_remaining = max(0, min(100, (1 - burn_rate) * 100))
    return budget_remaining, burn_rate


def evaluate_service_slo(slo, now=None):
    """Evaluate an SLO without retaining raw upstream results or query text."""
    now = now or timezone.now()
    query = _service_slo_query(slo)
    state = ServiceSlo.STATE_UNAVAILABLE
    summary = '指标不可用'
    observed_value = None
    budget_remaining_percent = None
    burn_rate = None
    if query:
        from monitor.models import PrometheusConfig
        from monitor.services import query_prometheus

        config = PrometheusConfig.objects.filter(enabled=True).exclude(prometheus_url='').order_by('id').first()
        result = query_prometheus(config, query) if config else None
        value = _service_slo_numeric_result(result.get('body') if isinstance(result, dict) and result.get('ok') else None)
        if value is not None:
            displayed, label = _service_slo_display_value(slo, value)
            if displayed is not None:
                observed_value = displayed
                budget_remaining_percent, burn_rate = _service_slo_budget_snapshot(slo, displayed)
                healthy = displayed >= float(slo.target) if slo.metric_kind == ServiceSlo.KIND_AVAILABILITY else displayed <= float(slo.target)
                state = ServiceSlo.STATE_HEALTHY if healthy else ServiceSlo.STATE_EXHAUSTED
                summary = '%s，目标 %s' % (label, slo.target)
    slo.last_state = state
    slo.last_summary = summary[:200]
    slo.last_evaluated_at = now
    slo.save(update_fields=['last_state', 'last_summary', 'last_evaluated_at', 'updated_at'])
    return {
        'state': state,
        'summary': slo.last_summary,
        'observed_value': observed_value,
        'budget_remaining_percent': budget_remaining_percent,
        'burn_rate': burn_rate,
    }


def _record_service_slo_evaluation(
        slo_id, state, summary, evaluated_at, observed_value=None,
        budget_remaining_percent=None, burn_rate=None):
    """Persist one evaluation and atomically claim a new exhaustion notification."""
    with transaction.atomic():
        locked_slo = ServiceSlo.objects.select_for_update().get(pk=slo_id)
        previous = ServiceSloEvaluation.objects.filter(
            slo=locked_slo,
        ).order_by('-evaluated_at', '-id').first()
        ServiceSloEvaluation.objects.create(
            slo=locked_slo,
            state=state,
            summary=summary,
            observed_value=observed_value,
            budget_remaining_percent=budget_remaining_percent,
            burn_rate=burn_rate,
            evaluated_at=evaluated_at,
        )
        if state != ServiceSlo.STATE_EXHAUSTED:
            ServiceSlo.objects.filter(pk=locked_slo.pk).update(
                last_notification_state=state,
            )
            return False
        if previous and previous.state == ServiceSlo.STATE_EXHAUSTED:
            return False
        # Conditional update is the durable claim. A second overlapping job
        # observes zero updated rows and must not send the same notification.
        claimed = ServiceSlo.objects.filter(pk=locked_slo.pk).exclude(
            last_notification_state=ServiceSlo.STATE_EXHAUSTED,
        ).update(last_notification_state=ServiceSlo.STATE_EXHAUSTED)
        return claimed == 1


def evaluate_enabled_service_slos(now=None):
    """Evaluate enabled SLOs without retaining upstream query data or errors."""
    now = now or timezone.now()
    result = {'evaluated': 0, 'exhausted': 0, 'unavailable': 0, 'errors': 0}
    enabled_slos = ServiceSlo.objects.filter(enabled=True).select_related('service').order_by('id')
    valid_states = set(dict(ServiceSlo.STATE_CHOICES))
    for slo in enabled_slos:
        try:
            evaluation = evaluate_service_slo(slo, now=now)
            state = evaluation.get('state')
            summary = str(evaluation.get('summary') or '')[:200]
            observed_value = evaluation.get('observed_value')
            budget_remaining_percent = evaluation.get('budget_remaining_percent')
            burn_rate = evaluation.get('burn_rate')
            if state not in valid_states:
                raise ValueError('unsupported SLO state')
        except Exception:
            state = ServiceSlo.STATE_UNAVAILABLE
            summary = '指标不可用'
            observed_value = None
            budget_remaining_percent = None
            burn_rate = None
            result['errors'] += 1

        should_notify = _record_service_slo_evaluation(
            slo.id, state, summary, now, observed_value,
            budget_remaining_percent, burn_rate,
        )
        result['evaluated'] += 1
        if state == ServiceSlo.STATE_EXHAUSTED:
            result['exhausted'] += 1
            if should_notify:
                try:
                    send_notifications(
                        NotificationLog.EVENT_ALERT,
                        '服务 SLO 预算耗尽',
                        'SLO #%s 指标=%s 状态=预算耗尽' % (slo.id, slo.metric_kind),
                    )
                except Exception:
                    # Persisted evaluation history is independent of notification delivery.
                    pass
        elif state == ServiceSlo.STATE_UNAVAILABLE:
            result['unavailable'] += 1
    return result


def deployment_service_slos(release):
    services = ServiceCatalog.objects.filter(
        models.Q(devops_projects__deployment_apps=release.app) |
        models.Q(hosts__in=release.hosts.all())
    ).distinct()
    return ServiceSlo.objects.filter(service__in=services, enabled=True).select_related('service')


def evaluate_deployment_health(release, batch_hosts, now=None):
    """Persist a fixed, post-release health summary for a release host batch.

    It intentionally counts only fixed signal categories.  Alert messages,
    command text/output, and upstream SLO query details never enter the record.
    """
    now = now or timezone.now()
    requested_host_ids = [
        getattr(host, 'pk', host) for host in (batch_hosts or [])
    ]
    batch_host_ids = sorted(set(release.hosts.filter(
        pk__in=[host_id for host_id in requested_host_ids if host_id],
    ).values_list('pk', flat=True)))
    if not batch_host_ids:
        raise ValueError('发布健康评估必须指定发布范围内的批次主机')
    release_started_at = release.created_at

    critical_alert_count = AlertEvent.objects.filter(
        host_id__in=batch_host_ids,
        level=AlertEvent.LEVEL_CRITICAL,
        status__in=(AlertEvent.STATUS_OPEN, AlertEvent.STATUS_PROCESSING, AlertEvent.STATUS_SILENCED),
        created_at__gte=release_started_at,
    ).count()
    failed_command_count = CommandExecution.objects.filter(
        host_id__in=batch_host_ids,
        status=CommandExecution.STATUS_FAILED,
        created_at__gte=release_started_at,
    ).count()
    associated_services = ServiceCatalog.objects.filter(
        hosts__id__in=batch_host_ids,
    ).distinct()
    exhausted_slo_count = ServiceSlo.objects.filter(
        service__in=associated_services,
        enabled=True,
        last_state=ServiceSlo.STATE_EXHAUSTED,
        last_evaluated_at__gte=release_started_at,
        last_evaluated_at__lte=now,
    ).count()

    score = max(0, 100 - (critical_alert_count * 50) -
                (failed_command_count * 25) - (exhausted_slo_count * 25))
    status = (
        DeploymentHealthEvaluation.STATUS_UNHEALTHY
        if critical_alert_count or failed_command_count or exhausted_slo_count
        else DeploymentHealthEvaluation.STATUS_HEALTHY
    )
    summary = 'critical_alert=%s, failed_command=%s, exhausted_slo=%s' % (
        critical_alert_count, failed_command_count, exhausted_slo_count,
    )
    return DeploymentHealthEvaluation.objects.create(
        release=release,
        batch_identity='host_ids=%s' % ','.join(str(host_id) for host_id in batch_host_ids),
        status=status,
        score=score,
        summary=summary,
        evaluated_at=now,
    )


def require_deployment_slo_approval(release, requester=''):
    """Require an existing deployment approval when an enabled SLO is exhausted."""
    with transaction.atomic():
        release = DeploymentRelease.objects.select_for_update().get(pk=release.pk)
        slo_count = 0
        exhausted = []
        unavailable_count = 0
        for slo in deployment_service_slos(release):
            slo_count += 1
            try:
                state = evaluate_service_slo(slo)['state']
            except Exception:
                # An unavailable metrics integration must preserve the release path.
                state = ServiceSlo.STATE_UNAVAILABLE
            if state == ServiceSlo.STATE_EXHAUSTED:
                exhausted.append(slo.service.name)
            elif state == ServiceSlo.STATE_UNAVAILABLE:
                unavailable_count += 1
        state = (
            ServiceSlo.STATE_EXHAUSTED if exhausted else
            ServiceSlo.STATE_UNAVAILABLE if unavailable_count else
            ServiceSlo.STATE_HEALTHY
        )
        AuditLog.objects.create(
            user=requester or 'system',
            action='服务SLO发布门禁',
            target_type='DeploymentRelease',
            target_id=str(release.id),
            detail='状态=%s, SLO数量=%s, 耗尽数量=%s' % (state, slo_count, len(exhausted)),
            ip_address='',
        )
        if not exhausted:
            return None
        approval = ApprovalRequest.objects.filter(
            request_type=ApprovalRequest.TYPE_DEPLOYMENT,
            deployment_release=release,
            status__in=(ApprovalRequest.STATUS_PENDING, ApprovalRequest.STATUS_APPROVED),
        ).order_by('-created_at').first()
        if approval:
            return approval
        reason = 'SLO 预算耗尽：%s' % '、'.join(exhausted[:5])
        return create_deployment_approval(release, requester=requester, reason=reason[:500])


def require_deployment_risk_approval(release, requester=''):
    """Create or reuse approval when a release preview has critical signals.

    This is a read-only risk calculation followed by an idempotent approval
    write.  The preview itself never creates a release, approval, or worker
    job; only the normal release submission path calls this gate.
    """
    from .release_impact import build_release_impact_preview

    with transaction.atomic():
        release = DeploymentRelease.objects.select_for_update().get(pk=release.pk)
        services = ServiceCatalog.objects.filter(
            models.Q(devops_projects__deployment_apps=release.app) |
            models.Q(hosts__in=release.hosts.all()),
        ).distinct()
        # Releases without a mapped service retain the legacy path; there is
        # no authorized service context from which to derive risk evidence.
        if not services.exists():
            return None
        try:
            preview = build_release_impact_preview(
                release, list(services), list(release.hosts.all()),
                batch_size=release.rollout_batch_size,
            )
        except ValueError:
            # Invalid or incomplete legacy release context must not turn the
            # optional risk gate into a new deployment failure mode.
            return None
        evidence = preview['evidence_counts']
        AuditLog.objects.create(
            user=requester or 'system',
            action='发布风险门禁',
            target_type='DeploymentRelease',
            target_id=str(release.id),
            detail='风险=%s, 原因数=%s, 严重信号=%s' % (
                preview['risk'], len(preview['reasons']),
                sum(evidence[key] for key in (
                    'critical_alerts', 'exhausted_slos',
                    'unhealthy_deployments', 'failed_ci_deliveries',
                )),
            ),
            ip_address='',
        )
        if preview['risk'] != 'critical':
            return None
        approval = ApprovalRequest.objects.filter(
            request_type=ApprovalRequest.TYPE_DEPLOYMENT,
            deployment_release=release,
            status__in=(ApprovalRequest.STATUS_PENDING, ApprovalRequest.STATUS_APPROVED),
        ).order_by('-created_at').first()
        if approval:
            return approval
        return create_deployment_approval(
            release,
            requester=requester,
            reason='发布风险门禁：检测到高风险信号（类别数=%s）' % len(preview['reasons']),
        )


def validate_remote_path(remote_path):
    if not remote_path or not remote_path.startswith('/'):
        return False, '远端路径必须是绝对路径'
    normalized = posixpath.normpath(remote_path)
    if normalized in ('/', '.', ''):
        return False, '不能分发到根目录'
    if '..' in remote_path.split('/'):
        return False, '远端路径不能包含 ..'
    return True, normalized


def execute_file_distribution(distribution):
    if not claim_pending_work(FileDistribution, distribution, FileDistribution.STATUS_RUNNING):
        return distribution

    valid, normalized_path = validate_remote_path(distribution.remote_path)
    if not valid:
        distribution.status = FileDistribution.STATUS_BLOCKED
        distribution.summary = normalized_path
        distribution.finished_at = timezone.now()
        distribution.save()
        for host in distribution.hosts.all():
            FileDistributionResult.objects.create(
                distribution=distribution,
                host=host,
                status=CommandExecution.STATUS_BLOCKED,
                message=normalized_path,
            )
        return distribution

    distribution.remote_path = normalized_path
    distribution.save(update_fields=['remote_path'])
    success_count = 0
    failed_count = 0
    local_path = distribution.source_file.path
    for host in distribution.hosts.all():
        started = time.time()
        status = CommandExecution.STATUS_SUCCESS
        message = '分发成功'
        attempts = task_retry_count() + 1
        last_message = ''
        for attempt in range(1, attempts + 1):
            client = None
            try:
                client = create_host_ssh_client(host, timeout=ssh_connect_timeout())
                sftp = client.open_sftp()
                try:
                    sftp.put(local_path, normalized_path)
                finally:
                    sftp.close()
                status = CommandExecution.STATUS_SUCCESS
                message = '分发成功'
                break
            except Exception as exc:
                status = CommandExecution.STATUS_FAILED
                last_message = describe_ssh_error(exc)
                message = last_message
            finally:
                if client:
                    client.close()
            if status == CommandExecution.STATUS_FAILED and attempt < attempts:
                message = '%s，准备重试 %s/%s' % (last_message, attempt, attempts - 1)
        if status == CommandExecution.STATUS_FAILED and attempts > 1 and last_message:
            message = '%s（已尝试 %s 次）' % (last_message, attempts)
        if status == CommandExecution.STATUS_SUCCESS:
            success_count += 1
        else:
            failed_count += 1
        FileDistributionResult.objects.create(
            distribution=distribution,
            host=host,
            status=status,
            message=message,
            duration_ms=int((time.time() - started) * 1000),
        )

    if success_count and failed_count:
        distribution.status = FileDistribution.STATUS_PARTIAL
    elif success_count:
        distribution.status = FileDistribution.STATUS_SUCCESS
    else:
        distribution.status = FileDistribution.STATUS_FAILED
    distribution.summary = '成功 %s 台，失败 %s 台' % (success_count, failed_count)
    distribution.finished_at = timezone.now()
    distribution.save()
    return distribution


def create_deployment_result(release, host, action, record):
    return DeploymentResult.objects.create(
        release=release,
        host=host,
        action=action,
        command_execution=record,
        status=record.status,
        output=record.output,
        error=record.error,
        duration_ms=record.duration_ms,
    )


def execute_deployment_release(release, role=DevOpsRole.ROLE_OPERATOR):
    # CI callbacks never trigger execution. An unfinished linked CI delivery
    # holds the release in its existing pending state for the normal workflow.
    if release.status == DeploymentRelease.STATUS_PENDING and not ci_quality_gate_allows_release(release):
        return release
    claimed = claim_pending_work(DeploymentRelease, release, DeploymentRelease.STATUS_RUNNING)
    if not claimed:
        return release

    decision, policy = evaluate_command_policy(release.deploy_script, role)
    if decision != COMMAND_ALLOWED:
        message = command_denied_message(decision, policy)
        release.status = DeploymentRelease.STATUS_BLOCKED
        release.summary = message
        release.finished_at = timezone.now()
        release.save()
        for host in release.hosts.all():
            DeploymentResult.objects.create(
                release=release,
                host=host,
                action=DeploymentResult.ACTION_DEPLOY,
                status=CommandExecution.STATUS_BLOCKED,
                error=message,
            )
        notify_deployment(release)
        return release

    success_count = 0
    failed_count = 0
    hosts = list(release.hosts.all())
    batch_size = release.rollout_batch_size
    batches = (
        [hosts[index:index + batch_size] for index in range(0, len(hosts), batch_size)]
        if batch_size else [hosts]
    )
    for batch_hosts in batches:
        for host in batch_hosts:
            record = CommandExecution.objects.create(
                host=host,
                command=release.deploy_script,
                created_by=release.created_by,
            )
            execute_command_record(record, role)
            create_deployment_result(release, host, DeploymentResult.ACTION_DEPLOY, record)
            if record.status == CommandExecution.STATUS_SUCCESS:
                success_count += 1
            else:
                failed_count += 1

        if batch_size and batch_hosts:
            evaluation = evaluate_deployment_health(release, batch_hosts=batch_hosts)
            if evaluation.status == DeploymentHealthEvaluation.STATUS_UNHEALTHY:
                release.status = DeploymentRelease.STATUS_BLOCKED
                release.summary = '发布健康评估不通过，已停止后续批次'
                release.finished_at = timezone.now()
                release.save(update_fields=['status', 'summary', 'finished_at'])
                approval = ApprovalRequest.objects.filter(
                    deployment_release=release,
                    request_type=ApprovalRequest.TYPE_ROLLBACK,
                    status__in=(ApprovalRequest.STATUS_PENDING, ApprovalRequest.STATUS_APPROVED),
                ).order_by('-created_at').first()
                if not approval:
                    create_rollback_approval(
                        release,
                        requester=release.created_by,
                        reason='发布健康评估不通过，需人工确认回滚',
                    )
                AuditLog.objects.create(
                    user=release.created_by or 'system',
                    action='发布健康守护拦截',
                    target_type='DeploymentRelease',
                    target_id=str(release.id),
                    detail='批次=%s, 状态=%s, 分数=%s' % (
                        evaluation.batch_identity, evaluation.status, evaluation.score,
                    ),
                    ip_address='',
                )
                notify_deployment(release, '发布健康守护')
                return release

    if success_count and failed_count:
        release.status = DeploymentRelease.STATUS_PARTIAL
    elif success_count:
        release.status = DeploymentRelease.STATUS_SUCCESS
    else:
        release.status = DeploymentRelease.STATUS_FAILED
    release.summary = '成功 %s 台，失败 %s 台' % (success_count, failed_count)
    release.finished_at = timezone.now()
    release.save()
    notify_deployment(release)
    return release


def execute_deployment_rollback(release, role=DevOpsRole.ROLE_OPERATOR):
    claimed = claim_deployment_rollback(release)
    if not claimed:
        return release

    if not release.rollback_script.strip():
        release.status = DeploymentRelease.STATUS_FAILED
        release.summary = '未配置回滚脚本'
        release.finished_at = timezone.now()
        release.save(update_fields=['status', 'summary', 'finished_at'])
        notify_deployment(release, '回滚结果')
        return release

    decision, policy = evaluate_command_policy(release.rollback_script, role)
    if decision != COMMAND_ALLOWED:
        message = command_denied_message(decision, policy)
        release.status = DeploymentRelease.STATUS_FAILED
        release.summary = message
        release.finished_at = timezone.now()
        release.save(update_fields=['status', 'summary', 'finished_at'])
        for host in release.hosts.all():
            DeploymentResult.objects.create(
                release=release,
                host=host,
                action=DeploymentResult.ACTION_ROLLBACK,
                status=CommandExecution.STATUS_BLOCKED,
                error=message,
            )
        notify_deployment(release, '回滚结果')
        return release

    success_count = 0
    failed_count = 0
    for host in release.hosts.all():
        record = CommandExecution.objects.create(
            host=host,
            command=release.rollback_script,
            created_by=release.created_by,
        )
        execute_command_record(record, role)
        create_deployment_result(release, host, DeploymentResult.ACTION_ROLLBACK, record)
        if record.status == CommandExecution.STATUS_SUCCESS:
            success_count += 1
        else:
            failed_count += 1
    release.status = DeploymentRelease.STATUS_ROLLED_BACK if success_count else DeploymentRelease.STATUS_FAILED
    if success_count and failed_count:
        release.status = DeploymentRelease.STATUS_PARTIAL
    release.summary = '回滚成功 %s 台，失败 %s 台' % (success_count, failed_count)
    release.finished_at = timezone.now()
    release.save()
    notify_deployment(release, '回滚结果')
    return release


def create_command_approval(host, command, requester='', reason=''):
    approval = ApprovalRequest.objects.create(
        request_type=ApprovalRequest.TYPE_COMMAND,
        title='命令执行审批：%s' % host,
        host=host,
        command=command,
        requester=requester,
        reason=reason,
    )
    notify_approval(approval, '创建')
    return approval


class RunbookInitiationError(ValueError):
    pass


def initiate_runbook(request, runbook, host):
    """Create a pending command and approval; never invoke SSH from this path."""
    if not has_role(request, DevOpsRole.ROLE_OPERATOR, DevOpsModulePermission.MODULE_COMMAND):
        raise PermissionError('没有命令执行权限')
    if not runbook.enabled:
        raise RunbookInitiationError('运行手册未启用')
    if not runbook.requires_approval:
        raise RunbookInitiationError('运行手册必须经过审批')
    if not can_access_host(request, host):
        raise PermissionError('目标主机不在当前用户授权范围内')
    if not runbook.allowed_hosts.filter(id=host.id).exists():
        raise RunbookInitiationError('目标主机不在运行手册授权范围内')
    if runbook.service_id and not runbook.service.hosts.filter(id=host.id).exists():
        raise RunbookInitiationError('目标主机不属于运行手册关联服务')

    decision, policy = evaluate_command_policy(runbook.command_template, user_role(request))
    if decision == COMMAND_BLOCKED:
        raise RunbookInitiationError(command_denied_message(decision, policy))
    record = CommandExecution.objects.create(
        host=host,
        runbook_template=runbook,
        command=runbook.command_template,
        created_by=request.session.get('user_name', ''),
    )
    approval = create_command_approval(
        host, runbook.command_template, request.session.get('user_name', ''),
        '受控运行手册 #%s v%s' % (runbook.id, runbook.version),
    )
    approval.command_execution = record
    approval.save(update_fields=['command_execution'])
    audit(request, '发起受控运行手册', 'RunbookTemplate', runbook.id, '版本=%s, 主机=%s, 审批=%s' % (
        runbook.version, host.id, approval.id,
    ))
    return record, approval


def create_deployment_approval(release, requester='', reason=''):
    approval = ApprovalRequest.objects.create(
        request_type=ApprovalRequest.TYPE_DEPLOYMENT,
        title='发布审批：%s %s' % (release.app.name, release.version),
        deployment_release=release,
        requester=requester,
        reason=reason,
    )
    notify_approval(approval, '创建')
    return approval


def _validated_cloud_tags(tags):
    if tags is None:
        return {}
    if not isinstance(tags, dict) or len(tags) > 30:
        raise ValueError('云资源标签无效')
    normalized = {}
    for key, value in tags.items():
        key = str(key or '').strip()
        value = str(value or '').strip()
        if not CLOUD_TAG_KEY_RE.match(key) or len(value) > 128 or CLOUD_SENSITIVE_TAG_RE.search(key):
            raise ValueError('云资源标签无效')
        normalized[key] = value
    return normalized


def _cloud_tag_digest(tags):
    canonical = json.dumps(_validated_cloud_tags(tags), ensure_ascii=True, sort_keys=True, separators=(',', ':'))
    return hashlib.sha256(canonical.encode('utf-8')).hexdigest()


def record_cloud_resource_summary(service, provider, resource_type, resource_identifier, region, tags=None):
    """Upsert a bounded cloud-inventory summary without accepting credentials or raw tag output."""
    if not isinstance(service, ServiceCatalog) or not service.pk:
        raise ValueError('服务目录记录无效')
    provider = str(provider or '').strip().lower()
    resource_type = str(resource_type or '').strip()
    resource_identifier = str(resource_identifier or '').strip()
    region = str(region or '').strip().lower()
    allowed_providers = set(dict(CloudResourceSummary.PROVIDER_CHOICES))
    if provider not in allowed_providers:
        raise ValueError('云服务商无效')
    if not CLOUD_RESOURCE_TYPE_RE.match(resource_type):
        raise ValueError('云资源类型无效')
    if not CLOUD_RESOURCE_IDENTIFIER_RE.match(resource_identifier):
        raise ValueError('云资源标识无效')
    if not CLOUD_REGION_RE.match(region):
        raise ValueError('云资源区域无效')
    defaults = {'service': service, 'tag_digest': _cloud_tag_digest(tags)}
    resource, _ = CloudResourceSummary.objects.update_or_create(
        provider=provider, resource_type=resource_type,
        resource_identifier=resource_identifier, region=region,
        defaults=defaults,
    )
    return resource


def record_cloud_daily_cost(resource, cost_date, amount, currency='USD'):
    """Store a validated daily aggregate; this function never fetches billing data."""
    if not isinstance(resource, CloudResourceSummary) or not resource.pk:
        raise ValueError('云资源记录无效')
    if isinstance(cost_date, str):
        try:
            cost_date = datetime.strptime(cost_date, '%Y-%m-%d').date()
        except ValueError:
            raise ValueError('成本日期无效')
    if not hasattr(cost_date, 'isoformat'):
        raise ValueError('成本日期无效')
    try:
        amount = Decimal(str(amount))
    except (InvalidOperation, TypeError, ValueError):
        raise ValueError('成本金额无效')
    if not amount.is_finite() or amount < 0 or amount > Decimal('9999999999.9999'):
        raise ValueError('成本金额无效')
    currency = str(currency or '').strip().upper()
    if not re.match(r'^[A-Z]{3}$', currency):
        raise ValueError('成本币种无效')
    summary, _ = CloudDailyCostSummary.objects.update_or_create(
        resource=resource, cost_date=cost_date, currency=currency,
        defaults={'amount': amount.quantize(Decimal('0.0001'))},
    )
    return summary


def create_rollback_approval(release, requester='', reason=''):
    approval = ApprovalRequest.objects.create(
        request_type=ApprovalRequest.TYPE_ROLLBACK,
        title='回滚审批：%s %s' % (release.app.name, release.version),
        deployment_release=release,
        requester=requester,
        reason=reason,
    )
    notify_approval(approval, '创建')
    return approval


def _approved_terminal_runbook_execution(record):
    return (
        record.runbook_template_id and
        record.status in (
            CommandExecution.STATUS_SUCCESS,
            CommandExecution.STATUS_FAILED,
            CommandExecution.STATUS_BLOCKED,
        ) and
        ApprovalRequest.objects.filter(
            request_type=ApprovalRequest.TYPE_COMMAND,
            command_execution=record,
            status__in=(
                ApprovalRequest.STATUS_EXECUTED,
                ApprovalRequest.STATUS_FAILED,
            ),
        ).exists()
    )


def _eligible_rollback_runbook(runbook, host):
    rollback = runbook.rollback_runbook
    if not rollback or not rollback.enabled or not rollback.requires_approval:
        return None
    if not rollback.allowed_hosts.filter(id=host.id).exists():
        return None
    if rollback.service_id and not rollback.service.hosts.filter(id=host.id).exists():
        return None
    return rollback


def verify_runbook_execution_health(record):
    """Persist local alert-derived health and optionally queue a fixed rollback approval.

    This intentionally does not probe remote systems, read command output, or execute a
    rollback.  The one-to-one record makes repeated worker completion idempotent.
    """
    if not _approved_terminal_runbook_execution(record):
        return None
    with transaction.atomic():
        existing = RunbookHealthVerification.objects.filter(command_execution=record).first()
        if existing:
            return existing
        active_critical_count = AlertEvent.objects.filter(
            host_id=record.host_id,
            level=AlertEvent.LEVEL_CRITICAL,
            status__in=(AlertEvent.STATUS_OPEN, AlertEvent.STATUS_PROCESSING),
        ).count()
        status = (
            RunbookHealthVerification.STATUS_UNHEALTHY if active_critical_count
            else RunbookHealthVerification.STATUS_HEALTHY
        )
        verification = RunbookHealthVerification.objects.create(
            command_execution=record,
            status=status,
            active_critical_alert_count=active_critical_count,
            summary='critical_alert=%s' % active_critical_count,
        )
        if status != RunbookHealthVerification.STATUS_UNHEALTHY:
            return verification
        rollback = _eligible_rollback_runbook(record.runbook_template, record.host)
        if not rollback:
            return verification
        rollback_record = CommandExecution.objects.create(
            host=record.host,
            runbook_template=rollback,
            command=rollback.command_template,
            created_by=record.created_by,
        )
        rollback_approval = create_command_approval(
            record.host,
            rollback.command_template,
            record.created_by,
            '运行手册健康验证未通过，等待固定回滚运行手册审批',
        )
        rollback_approval.command_execution = rollback_record
        rollback_approval.save(update_fields=['command_execution'])
        verification.rollback_approval = rollback_approval
        verification.save(update_fields=['rollback_approval'])
        return verification


def finalize_command_approval(record):
    """Move a queued runbook approval only after its existing command worker reaches a terminal state."""
    if not record.runbook_template_id:
        return
    if record.status == CommandExecution.STATUS_SUCCESS:
        status = ApprovalRequest.STATUS_EXECUTED
    elif record.status in (CommandExecution.STATUS_FAILED, CommandExecution.STATUS_BLOCKED):
        status = ApprovalRequest.STATUS_FAILED
    else:
        return
    for approval in ApprovalRequest.objects.filter(
            request_type=ApprovalRequest.TYPE_COMMAND,
            command_execution=record,
            status=ApprovalRequest.STATUS_APPROVED):
        approval.status = status
        approval.executed_at = timezone.now()
        approval.save(update_fields=['status', 'executed_at'])
        notify_approval(approval, '执行')
    verify_runbook_execution_health(record)


def execute_approval_request(approval, role=DevOpsRole.ROLE_ADMIN):
    if approval.request_type == ApprovalRequest.TYPE_COMMAND:
        if approval.command_execution_id:
            record = approval.command_execution
            enqueue_background_job(execute_command_record, record, role)
            finalize_command_approval(record)
            return approval
        record = CommandExecution.objects.create(
            host=approval.host,
            command=approval.command,
            created_by=approval.requester,
        )
        execute_command_record(record, role)
        approval.command_execution = record
        approval.status = ApprovalRequest.STATUS_EXECUTED if record.status != CommandExecution.STATUS_FAILED else ApprovalRequest.STATUS_FAILED
        approval.executed_at = timezone.now()
        approval.save()
        notify_approval(approval, '执行')
        return approval

    if approval.request_type == ApprovalRequest.TYPE_DEPLOYMENT and approval.deployment_release:
        if not ci_quality_gate_allows_release(approval.deployment_release):
            # An approval is not execution. Preserve it while CI is pending;
            # a failed gate may already have blocked the release.
            return approval
        execute_deployment_release(approval.deployment_release, role)
        approval.status = ApprovalRequest.STATUS_EXECUTED
        if approval.deployment_release.status == DeploymentRelease.STATUS_FAILED:
            approval.status = ApprovalRequest.STATUS_FAILED
        approval.executed_at = timezone.now()
        approval.save()
        notify_approval(approval, '执行')
        return approval

    if approval.request_type == ApprovalRequest.TYPE_ROLLBACK and approval.deployment_release:
        execute_deployment_rollback(approval.deployment_release, role)
        approval.status = ApprovalRequest.STATUS_EXECUTED
        if approval.deployment_release.status == DeploymentRelease.STATUS_FAILED:
            approval.status = ApprovalRequest.STATUS_FAILED
        approval.executed_at = timezone.now()
        approval.save()
        notify_approval(approval, '执行')
        return approval

    approval.status = ApprovalRequest.STATUS_FAILED
    approval.comment = '审批目标不存在'
    approval.executed_at = timezone.now()
    approval.save()
    notify_approval(approval, '执行')
    return approval
