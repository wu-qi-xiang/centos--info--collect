"""Session-authenticated knowledge workspace, using standard CSRF POST forms."""
import re

from django.db import transaction
from django.db.models import Q
from django.http import HttpResponseForbidden, HttpResponseNotAllowed
from django.shortcuts import render

from devops.models import DevOpsRole
from devops.services import audit, has_role
from userprofile.decorators import session_login_required
from .models import KnowledgeRepository
from .knowledge_sync import sync_repository, validate_repository_url
from .knowledge_service import eligible_runbooks, recommend, require_executor, scoped_alerts, submit_recommendation, visible_documents


def _manage(request):
    if not has_role(request, DevOpsRole.ROLE_ADMIN):
        raise PermissionError('仅管理员可以管理知识仓库')


def _positive_id(value):
    try:
        result = int(value)
        if result <= 0:
            raise ValueError()
        return result
    except (ValueError, TypeError):
        raise ValueError('请选择有效记录')


def _management_action(request, action):
    _manage(request)
    if action == 'save_repository':
        with transaction.atomic():
            repo_id = request.POST.get('repository_id')
            repo = KnowledgeRepository.objects.select_for_update().get(pk=_positive_id(repo_id)) if repo_id else KnowledgeRepository()
            original_source = (repo.url, repo.branch)
            repo.name = request.POST.get('name', '').strip()
            repo.url = validate_repository_url(request.POST.get('url', '').strip())
            repo.branch = request.POST.get('branch', 'main').strip() or 'main'
            repo.enabled = request.POST.get('enabled') == 'on'
            if request.POST.get('token'):
                repo.token = request.POST['token']
            if not repo.name or len(repo.name) > 120 or len(repo.branch) > 200:
                raise ValueError('名称或分支格式无效')
            if not re.match(r'^[A-Za-z0-9][A-Za-z0-9._/-]{0,199}$', repo.branch) or '..' in repo.branch or repo.branch.endswith('/'):
                raise ValueError('分支格式无效')
            if repo.pk and original_source != (repo.url, repo.branch):
                repo.documents.all().delete()
                repo.last_revision = ''
                repo.last_sync_at = None
                repo.last_error = ''
            repo.full_clean()
            repo.save()
            audit(request, '保存知识仓库', 'KnowledgeRepository', repo.id)
            return '仓库已保存；同步后可查看文档'
    if action == 'sync_repository':
        repo = KnowledgeRepository.objects.get(pk=_positive_id(request.POST.get('repository_id')))
        count = sync_repository(repo)
        audit(request, '同步知识仓库', 'KnowledgeRepository', repo.id, '文档数=%s' % count)
        return '同步完成，已更新 %s 篇文档' % count
    with transaction.atomic():
        if action == 'toggle_repository':
            repo = KnowledgeRepository.objects.select_for_update().get(pk=_positive_id(request.POST.get('repository_id')))
            repo.enabled = not repo.enabled
            repo.save(update_fields=['enabled', 'updated_at'])
            audit(request, '切换知识仓库状态', 'KnowledgeRepository', repo.id)
            return '仓库状态已更新'
        if action == 'bind_runbook':
            doc_id = _positive_id(request.POST.get('document_id'))
            initial = visible_documents(request).get(pk=doc_id)
            KnowledgeRepository.objects.select_for_update().get(pk=initial.repository_id)
            document = visible_documents(request).get(pk=doc_id)
            if request.POST.get('revision') != document.revision:
                raise ValueError('文档版本已变化，请刷新后重新绑定')
            runbook_id = request.POST.get('runbook_id')
            runbook = eligible_runbooks(request).filter(pk=_positive_id(runbook_id)).first() if runbook_id else None
            if runbook_id and not runbook:
                raise ValueError('Runbook 不存在或无权使用')
            document.runbook = runbook
            document.requires_review = False
            document.save(update_fields=['runbook', 'requires_review', 'updated_at'])
            audit(request, '绑定知识 Runbook', 'KnowledgeDocument', document.id, 'runbook=%s' % (runbook.id if runbook else 'none'))
            return 'Runbook 绑定已更新'
    raise ValueError('不支持的操作')


@session_login_required
def knowledge_base(request):
    if request.method not in ('GET', 'POST'):
        return HttpResponseNotAllowed(['GET', 'POST'])
    if not has_role(request, DevOpsRole.ROLE_VIEWER):
        return HttpResponseForbidden('没有知识库查看权限')
    context = {'can_manage': has_role(request, DevOpsRole.ROLE_ADMIN), 'recommendation': None, 'result': None, 'error': '', 'notice': ''}
    try:
        require_executor(request)
        context['can_execute'] = True
    except PermissionError:
        context['can_execute'] = False
    status = 200
    if request.method == 'POST':
        try:
            action = request.POST.get('action')
            if action == 'recommend':
                context['recommendation'] = recommend(request, _positive_id(request.POST.get('alert_id')))
            elif action == 'submit':
                context['result'] = submit_recommendation(request, request.POST.get('selection', ''))
                context['notice'] = '已提交审批；审批通过后由任务工作进程执行'
            else:
                context['notice'] = _management_action(request, action)
        except PermissionError as exc:
            context['error'], status = str(exc), 403
        except ValueError as exc:
            # Validation errors from helpers are intentionally sanitized.
            context['error'], status = str(exc), 400
        except Exception:
            context['error'], status = '操作失败，请检查配置、记录状态或稍后重试', 400
    q = request.GET.get('q', '').strip()[:200]
    documents = visible_documents(request)
    selected = documents.filter(pk=request.GET.get('document_id')).first() if re.fullmatch(r'[0-9]{1,18}', request.GET.get('document_id', '')) else None
    if q:
        documents = documents.filter(Q(title__icontains=q) | Q(content__icontains=q) | Q(path__icontains=q))
    repositories = []
    if context['can_manage']:
        for repo in KnowledgeRepository.objects.all().order_by('id'):
            repositories.append({'id': repo.id, 'name': repo.name, 'url': repo.url, 'branch': repo.branch, 'enabled': repo.enabled, 'token_set': bool(repo.token), 'last_revision': repo.last_revision, 'last_sync_at': repo.last_sync_at, 'last_error': repo.last_error})
    context['repository_count'] = KnowledgeRepository.objects.count() if context['can_manage'] else visible_documents(request).values('repository_id').distinct().count()
    context.update({'q': q, 'repositories': repositories, 'documents': documents.order_by('repository_id', 'path')[:200], 'selected_document': selected, 'runbooks': eligible_runbooks(request), 'alerts': scoped_alerts(request)[:100]})
    return render(request, 'aiops/knowledge_base.html', context, status=status)
