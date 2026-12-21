"""Bounded Git object import. Repository content is data, never executable code."""
import base64
import ipaddress
import json
import os
from pathlib import Path
import re
import selectors
import signal
import shutil
import socket
import subprocess
import tempfile
import time
from urllib.parse import urlsplit, urlunsplit

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from .models import KnowledgeDocument, KnowledgeRepository

MAX_DOCUMENTS = 500
MAX_DOCUMENT_BYTES = 256 * 1024
MAX_TOTAL_BYTES = 5 * 1024 * 1024
MAX_REPOSITORY_BYTES = 64 * 1024 * 1024


class KnowledgeSyncError(ValueError):
    pass


def _repository_target(url):
    try:
        parsed = urlsplit(url)
        host = (parsed.hostname or '').lower()
        port = parsed.port or 443
        if (parsed.scheme != 'https' or not host or parsed.username or parsed.password
                or parsed.query or parsed.fragment or not parsed.path or port != 443
                or any(ord(c) < 33 for c in url) or '\\' in url):
            raise ValueError()
        allowed = getattr(settings, 'KNOWLEDGE_GIT_ALLOWED_HOSTS', os.environ.get('KNOWLEDGE_GIT_ALLOWED_HOSTS', ''))
        allowed = {item.strip().lower() for item in allowed.split(',')} if isinstance(allowed, str) else set(allowed)
        addresses = sorted({entry[4][0] for entry in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)})
        if not addresses or any(not ipaddress.ip_address(ip).is_global for ip in addresses) and host not in allowed:
            raise ValueError()
    except (ValueError, OSError, TypeError):
        raise KnowledgeSyncError('仓库必须使用 HTTPS 标准端口；内网地址需配置允许的 Git 主机。') from None
    return urlunsplit(('https', parsed.netloc, parsed.path, '', '')), host, addresses[0]


def validate_repository_url(url):
    return _repository_target(url)[0]


def _git(args, directory, env, limit=1024 * 1024, deadline=None):
    """Read a bounded pipe; discard all Git error text which could contain secrets."""
    deadline = min(deadline or time.monotonic() + 60, time.monotonic() + 60)
    process = subprocess.Popen(
        [shutil.which('git') or 'git', '--no-replace-objects'] + args,
        cwd=directory, env=env, stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, start_new_session=True,
    )
    output = bytearray()
    selector = selectors.DefaultSelector()
    selector.register(process.stdout, selectors.EVENT_READ)
    try:
        while selector.get_map():
            if time.monotonic() > deadline:
                raise KnowledgeSyncError('Git 同步超时。')
            size = 0
            for path in Path(directory).rglob('*'):
                try:
                    if path.is_file():
                        size += path.stat().st_size
                except FileNotFoundError:
                    # Git atomically renames temporary pack files during fetch.
                    continue
            if size > MAX_REPOSITORY_BYTES:
                raise KnowledgeSyncError('Git 仓库超过同步大小限制。')
            for key, _ in selector.select(timeout=0.1):
                chunk = os.read(key.fileobj.fileno(), 65536)
                if not chunk:
                    selector.unregister(key.fileobj)
                    continue
                output.extend(chunk)
                if len(output) > limit:
                    raise KnowledgeSyncError('Git 文档超过同步大小限制。')
        remaining = max(0.01, deadline - time.monotonic())
        if process.wait(timeout=remaining):
            raise KnowledgeSyncError('Git 同步失败，请检查地址、分支及访问凭据。')
        return bytes(output)
    finally:
        selector.close()
        # Git starts transport/index-pack children; terminate the whole session.
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        process.wait()
        process.stdout.close()


def _environment(directory, host, address, token):
    # Ignore inherited Git config, proxies, credential helpers and global hooks.
    env = {'PATH': os.defpath, 'HOME': directory, 'LANG': 'C.UTF-8',
           'GIT_CONFIG_NOSYSTEM': '1', 'GIT_CONFIG_GLOBAL': os.devnull,
           'GIT_TERMINAL_PROMPT': '0', 'GIT_ALLOW_PROTOCOL': 'https'}
    address = '[%s]' % address if ':' in address else address
    config = [('http.followRedirects', 'false'), ('http.proxy', ''),
              ('http.sslVerify', 'true'), ('credential.helper', ''),
              ('core.hooksPath', os.devnull), ('fetch.fsckObjects', 'true'),
              ('http.curloptResolve', '%s:443:%s' % (host, address))]
    if token:
        encoded = base64.b64encode(('oauth2:' + token).encode()).decode('ascii')
        config.append(('http.extraHeader', 'Authorization: Basic ' + encoded))
    env['GIT_CONFIG_COUNT'] = str(len(config))
    for index, (key, value) in enumerate(config):
        env['GIT_CONFIG_KEY_%d' % index] = key
        env['GIT_CONFIG_VALUE_%d' % index] = value
    return env


def _read_documents(repo):
    url, host, address = _repository_target(repo.url)
    branch = repo.branch
    if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._/-]{0,199}', branch) or '..' in branch or '@{' in branch:
        raise KnowledgeSyncError('Git 分支名称无效。')
    deadline = time.monotonic() + 120
    with tempfile.TemporaryDirectory(prefix='aiops-knowledge-') as directory:
        env = _environment(directory, host, address, repo.decrypted_token)
        version = _git(['--version'], directory, env, deadline=deadline).decode('ascii')
        match = re.search(r'(\d+)\.(\d+)', version)
        if not match or tuple(map(int, match.groups())) < (2, 34):
            raise KnowledgeSyncError('知识库同步要求 Git 2.34 或更新版本。')
        _git(['init', '--bare', '--template=', '.'], directory, env, deadline=deadline)
        _git(['fetch', '--depth=1', '--no-tags', '--no-recurse-submodules', url,
              'refs/heads/' + branch], directory, env, deadline=deadline)
        revision = _git(['rev-parse', '--verify', 'FETCH_HEAD^{commit}'], directory, env, limit=100, deadline=deadline).decode().strip()
        tree = _git(['ls-tree', '-rz', '-l', revision], directory, env, deadline=deadline)
        documents = []
        total = 0
        for entry in tree.split(b'\0'):
            if not entry:
                continue
            description, raw_path = entry.split(b'\t', 1)
            mode, kind, oid, raw_size = description.split()
            path = raw_path.decode('utf-8')
            if Path(path).suffix.lower() not in ('.md', '.markdown', '.json'):
                continue
            if mode not in (b'100644', b'100755') or kind != b'blob':
                raise KnowledgeSyncError('知识库文档不能是符号链接或子模块。')
            size = int(raw_size)
            total += size
            if size > MAX_DOCUMENT_BYTES or total > MAX_TOTAL_BYTES or len(documents) >= MAX_DOCUMENTS or len(path) > 500:
                raise KnowledgeSyncError('知识库文档数量或大小超过限制。')
            content = _git(['cat-file', 'blob', oid.decode('ascii')], directory, env,
                           limit=MAX_DOCUMENT_BYTES, deadline=deadline).decode('utf-8')
            metadata = {}
            title = Path(path).stem
            if path.lower().endswith('.json'):
                metadata = json.loads(content)
                # Repositories often contain package/config JSON unrelated to runbooks.
                if not isinstance(metadata, dict) or 'steps' not in metadata:
                    continue
                if (not isinstance(metadata, dict) or not isinstance(metadata.get('title'), str)
                        or not isinstance(metadata.get('steps'), list)
                        or not isinstance(metadata.get('keywords', []), list)
                        or any(not isinstance(step, str) for step in metadata['steps'])
                        or any(not isinstance(word, str) for word in metadata.get('keywords', []))):
                    raise KnowledgeSyncError('JSON Runbook 必须包含 title、steps 文本列表和可选 keywords 文本列表。')
                metadata = {key: metadata[key] for key in ('title', 'steps', 'keywords') if key in metadata}
                title = metadata['title']
            else:
                heading = re.search(r'^#\s+(.+)$', content, re.MULTILINE)
                if heading:
                    title = heading.group(1)
            documents.append({'path': path, 'title': title[:200], 'content': content, 'metadata': metadata})
        return revision, documents


def sync_repository(repo):
    """Fetch outside the transaction, then atomically replace the indexed snapshot."""
    try:
        repo = KnowledgeRepository.objects.get(pk=repo.pk)
        if not repo.enabled:
            raise KnowledgeSyncError('知识库已停用。')
        original = (repo.url, repo.branch, repo.token, repo.last_revision, repo.updated_at)
        revision, documents = _read_documents(repo)
        with transaction.atomic():
            locked = KnowledgeRepository.objects.select_for_update().get(pk=repo.pk)
            if not locked.enabled or original != (locked.url, locked.branch, locked.token, locked.last_revision, locked.updated_at):
                raise KnowledgeSyncError('仓库配置或同步状态已变化，请重新同步。')
            paths = []
            for data in documents:
                paths.append(data['path'])
                doc, created = KnowledgeDocument.objects.get_or_create(repository=locked, path=data['path'], defaults=dict(data, revision=revision))
                if not created:
                    if doc.content != data['content'] and doc.runbook_id:
                        # Keep host visibility scope; require an administrator to
                        # review the changed guidance before it can run again.
                        doc.requires_review = True
                    for key, value in data.items():
                        setattr(doc, key, value)
                    doc.revision = revision
                    doc.save()
            locked.documents.exclude(path__in=paths).delete()
            locked.last_revision = revision
            locked.last_sync_at = timezone.now()
            locked.last_error = ''
            locked.save(update_fields=['last_revision', 'last_sync_at', 'last_error', 'updated_at'])
        return len(documents)
    except Exception as exc:
        message = str(exc) if isinstance(exc, KnowledgeSyncError) else '知识库同步失败，请检查仓库内容和 Git 配置。'
        KnowledgeRepository.objects.filter(pk=repo.pk).update(last_error=message[:300])
        raise KnowledgeSyncError(message) from None
