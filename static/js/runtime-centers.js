(function () {
    const root = document.querySelector('.runtime-center');
    if (!root) return;
    const endpoint = root.dataset.endpoint;
    const state = root.querySelector('[data-state]');
    const updated = root.querySelector('[data-updated]');
    const labels = { healthy: '健康', running: '运行中', pending: '等待中', error: '异常', failed: '失败', stale: 'stale', absent: 'absent', unavailable: 'unavailable', success: '成功', blocked: '已拦截' };
    const statusClass = (value) => ['healthy', 'running', 'pending', 'success'].indexOf(value) >= 0 ? 'healthy' : ['stale'].indexOf(value) >= 0 ? 'warning' : ['error', 'failed'].indexOf(value) >= 0 ? 'danger' : 'muted';
    const text = (value) => value === null || value === undefined || value === '' ? '-' : String(value);
    function status(value) { const key = value || 'unavailable'; return `<span class="runtime-status runtime-status--${statusClass(key)}">${labels[key] || key}</span>`; }
    function error(message) { state.className = 'runtime-state is-error'; state.textContent = message; }
    async function load() {
        state.className = 'runtime-state'; state.textContent = '正在加载…';
        try {
            const response = await fetch(endpoint, { credentials: 'same-origin', headers: { Accept: 'application/json' } });
            const payload = await response.json();
            if (!response.ok || payload.ok === false) throw new Error(payload.message || `加载失败（${response.status}）`);
            if (root.id === 'runtime-status-center') renderRuntime(payload); else renderCollections(payload);
            state.textContent = '已加载真实运行记录';
            updated.textContent = text(payload.updated_at);
        } catch (err) { error(err.message || '加载失败，请稍后重试'); }
    }
    function renderRuntime(payload) {
        const health = payload.health || {};
        const items = [
            ['Worker', health.worker || {}, ['pending', 'running', 'failed', 'timed_out']],
            ['Scheduler', { status: health.scheduler && health.scheduler.status, detail: (health.scheduler && health.scheduler.tasks || []).length + ' 个任务' }, ['detail']],
            ['采集', health.collection || {}, ['last_finished_at', 'next_run_at']],
            ['通知', { status: health.notifications && health.notifications.status, detail: (health.notifications && health.notifications.channels || []).length + ' 个渠道' }, ['detail']],
            ['备份', health.backup || {}, ['configured', 'message']],
        ];
        root.querySelector('[data-components]').innerHTML = items.map(([title, item, fields]) => `<article class="runtime-card"><div class="runtime-card__heading"><h2>${title}</h2>${status(item.status)}</div><dl>${fields.map(field => `<dt>${fieldLabel(field)}</dt><dd>${field === 'configured' ? (item[field] ? '已配置' : '未配置') : text(item[field])}</dd>`).join('')}</dl></article>`).join('');
        const special = payload.special_directory;
        if (special && special.available === false) { const banner = root.querySelector('[data-special-directory]'); banner.hidden = false; banner.textContent = `${special.label || '095 专用目录'}缺失：本页面不创建目录，也不生成虚假数据。`; }
    }
    function fieldLabel(field) { return { pending: '等待执行', running: '执行中', failed: '失败', timed_out: '超时', detail: '摘要', last_finished_at: '最近完成', next_run_at: '下次运行', configured: '配置状态', message: '说明' }[field] || field; }
    function renderCollections(payload) {
        const connectors = root.querySelector('[data-connectors]');
        connectors.innerHTML = (payload.connectors || []).map(item => `<article class="collection-connector"><h2>${text(item.name)}</h2><p>类型：${text(item.connector_type)}</p><p>状态：${status(item.status)}</p><p>模式：${item.read_only ? '只读' : '受控'}</p></article>`).join('') || '<div class="collection-empty">暂无连接器记录</div>';
        root.querySelector('[data-collections]').innerHTML = (payload.collections || []).map(item => `<tr><td>${text(item.connector_name)} <small class="runtime-muted">#${text(item.connector_id)}</small></td><td>${status(item.status)}</td><td class="collection-classification ${item.outcome_category === 'timeout' ? 'is-warning' : item.status === 'failed' ? 'is-danger' : ''}">${text(item.outcome_category)}</td><td>${text(item.started_at)}</td><td>${text(item.finished_at)}</td><td>${duration(item.started_at, item.finished_at)}</td><td>${text(item.finding_count)}</td></tr>`).join('') || '<tr><td colspan="7" class="collection-empty">暂无采集运行记录</td></tr>';
    }
    function duration(start, finish) { if (!start || !finish) return '-'; const value = (Date.parse(finish.replace(' ', 'T')) - Date.parse(start.replace(' ', 'T'))) / 1000; return Number.isFinite(value) && value >= 0 ? `${value.toFixed(1)} 秒` : '-'; }
    root.querySelector('[data-retry]').addEventListener('click', load);
    load();
}());
