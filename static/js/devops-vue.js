(function () {
    if (!window.Vue) {
        document.getElementById('devops-vue-root').innerHTML = '<div class="vue-error">Vue 加载失败，请检查本地 Vue 静态文件。</div>';
        return;
    }

    const { createApp } = window.Vue;

    function csrfToken() {
        const match = document.cookie.match(/(?:^|; )csrftoken=([^;]+)/);
        return match ? decodeURIComponent(match[1]) : '';
    }

    async function apiFetch(url, options) {
        const response = await fetch(url, Object.assign({
            credentials: 'same-origin',
            headers: {
                'Content-Type': 'application/json',
                'X-CSRFToken': csrfToken(),
            },
        }, options || {}));
        const payload = await response.json();
        if (!response.ok || payload.ok === false) {
            throw new Error(payload.message || `HTTP ${response.status}`);
        }
        return payload;
    }

    createApp({
        delimiters: ['[[', ']]'],
        data() {
            return {
                loading: true,
                refreshing: false,
                activeTab: 'dashboard',
                error: '',
                notice: '',
                globalSearch: {
                    open: false, loading: false, error: '', query: '', total: 0,
                    results: { hosts: [], tasks: [], alerts: [], services: [], knowledge: [] },
                },
                lastLoadedAt: '',
                bootstrap: {
                    user: { id: '', name: '-', role: '-' },
                    permissions: {},
                    counts: {},
                },
                dashboard: {
                    counts: {},
                    recent_commands: [],
                    host_metrics: [],
                    updated_at: '',
                    special_directory: { label: '095 专用目录', available: false },
                },
                hosts: [],
                commands: [],
                tasks: [],
                taskFilters: { status: '', page: 1, limit: 20, total: 0, hasNext: false },
                approvals: [],
                deployments: [],
                files: [],
                incidents: [],
                notifications: { loading: false, available: false, channels: [], logs: [], error: '' },
                inspectionRecommendations: [],
                serviceCatalog: [],
                cloudResources: [],
                cloudCosts: [],
                ciDeliveries: [],
                featureAccess: { incidents: false, commandCenter: false, serviceCost: false, deliveryGates: false },
                commandCenter: { loading: false, error: '', counts: {}, timeline: [], actionSummary: {}, updatedAt: '' },
                integrationReadiness: { loading: false, error: '', worker: null, connectors: [], collections: [], blueprints: [], plans: [], collecting: null, planning: null },
                auditLogs: [],
                approvalComments: {},
                approvalBusy: null,
                metrics: null,
                refreshTimer: null,
                commandForm: { host_id: '', command: '' },
                taskForm: { name: '', host_ids: [], command: '' },
                metricFilters: { host: '', range: '24h' },
                auditFilters: { q: '', user: '', action: '', target_type: '' },
                tabs: [
                    { key: 'dashboard', label: '概览', icon: 'fas fa-gauge-high', group: 'execution' },
                    { key: 'hosts', label: '主机', icon: 'fas fa-server', group: 'execution' },
                    { key: 'commands', label: '命令', icon: 'fas fa-terminal', permission: 'command', group: 'execution' },
                    { key: 'tasks', label: '任务', icon: 'fas fa-layer-group', permission: 'task', group: 'execution' },
                    { key: 'approvals', label: '审批', icon: 'fas fa-shield-alt', permission: 'approval', group: 'governance' },
                    { key: 'deployments', label: '发布', icon: 'fas fa-rocket', permission: 'deployment', group: 'delivery' },
                    { key: 'command-center', label: '事件指挥', icon: 'fas fa-tower-broadcast', feature: 'commandCenter', group: 'governance' },
                    { key: 'incident-hub', label: '事件闭环', icon: 'fas fa-arrows-to-circle', feature: 'commandCenter', group: 'governance' },
                    { key: 'incidents', label: '事件与巡检', icon: 'fas fa-triangle-exclamation', feature: 'incidents', group: 'governance' },
                    { key: 'service-cost', label: '服务与云成本', icon: 'fas fa-cloud', feature: 'serviceCost', group: 'governance' },
                    { key: 'delivery-gates', label: 'CI 发布门禁', icon: 'fas fa-code-branch', feature: 'deliveryGates', group: 'delivery' },
                    { key: 'integration-readiness', label: '集成就绪度', icon: 'fas fa-heart-pulse', feature: 'integrationReadiness', group: 'delivery' },
                    { key: 'files', label: '文件', icon: 'fas fa-file-arrow-up', permission: 'file', group: 'delivery' },
                    { key: 'audit', label: '审计', icon: 'fas fa-clipboard-list', permission: 'audit', group: 'governance' },
                ],
            };
        },
        computed: {
            counts() {
                return (this.dashboard && this.dashboard.counts) || (this.bootstrap && this.bootstrap.counts) || {};
            },
            recentCommands() {
                return (this.dashboard && this.dashboard.recent_commands) || [];
            },
            recentAlerts() {
                const terminalStates = ['resolved', 'closed', 'silenced'];
                return ((this.dashboard && this.dashboard.recent_alerts) || []).filter((item) => {
                    return terminalStates.indexOf(item.status) === -1;
                });
            },
            dashboardUpdatedAt() {
                return this.dashboard.updated_at || this.lastLoadedAt || '';
            },
            specialDirectory() {
                return this.dashboard.special_directory || { label: '095 专用目录', available: false };
            },
            pendingApprovals() {
                return (this.approvals || []).filter((item) => item.status === 'pending');
            },
            priorityItems() {
                const alerts = this.recentAlerts.map((item) => ({
                    id: item.id, key: `alert-${item.id}`,
                    type: '告警',
                    title: item.message || '未命名告警',
                    meta: [item.host && item.host.name, item.level_label || item.level, item.created_at].filter(Boolean),
                    status: item.level === 'critical' ? 'failed' : 'pending',
                    statusLabel: item.level_label || '待处理',
                    priority: item.level === 'critical' ? 0 : item.level === 'warning' ? 1 : 2,
                }));
                const approvals = this.pendingApprovals.map((item) => ({
                    id: item.id, key: `approval-${item.id}`,
                    type: '审批',
                    title: item.title || `审批 #${item.id}`,
                    meta: [item.request_type_label, item.requester, item.created_at].filter(Boolean),
                    status: 'pending',
                    statusLabel: '待审批',
                    priority: 3,
                }));
                return alerts.concat(approvals).sort((left, right) => left.priority - right.priority).slice(0, 6);
            },
            activeWorkItems() {
                const activeStates = ['pending', 'running'];
                const commands = (this.commands || []).filter((item) => activeStates.indexOf(item.status) !== -1).map((item) => ({
                    id: item.id, key: `command-${item.id}`,
                    type: '命令',
                    title: `命令 #${item.id}`,
                    meta: [item.host && item.host.name, item.created_at].filter(Boolean),
                    status: item.status,
                    statusLabel: item.status_label || item.status,
                }));
                const tasks = (this.tasks || []).filter((item) => activeStates.indexOf(item.status) !== -1).map((item) => ({
                    id: item.id, key: `task-${item.id}`,
                    type: '任务',
                    title: item.name || `任务 #${item.id}`,
                    meta: [`${item.host_count || 0} 台主机`, item.created_at].filter(Boolean),
                    status: item.status,
                    statusLabel: item.status_label || item.status,
                }));
                const deployments = (this.deployments || []).filter((item) => activeStates.indexOf(item.status) !== -1).map((item) => ({
                    id: item.id, key: `deployment-${item.id}`,
                    type: '发布',
                    title: `${(item.app && item.app.name) || '应用'} ${item.version || ''}`.trim(),
                    meta: [`${item.host_count || 0} 台主机`, item.created_at].filter(Boolean),
                    status: item.status,
                    statusLabel: item.status_label || item.status,
                }));
                return commands.concat(tasks, deployments).slice(0, 6);
            },
            activeWorkCount() {
                const activeStates = ['pending', 'running'];
                return [this.commands, this.tasks, this.deployments].reduce((total, items) => {
                    return total + (items || []).filter((item) => activeStates.indexOf(item.status) !== -1).length;
                }, 0);
            },
            commandCenterCounts() {
                return this.commandCenter.counts || {};
            },
            commandCenterRisk() {
                const counts = this.commandCenterCounts;
                if (counts.critical_incidents || counts.open_incidents || counts.failed_ci_deliveries || this.commandCenterActionSummary.overdue) return 'critical';
                if (counts.unhealthy_releases || counts.exhausted_slos || counts.pending_approvals || counts.active_alerts) return 'warning';
                return 'healthy';
            },
            commandCenterRiskLabel() {
                const labels = {
                    critical: '高风险', high: '高风险', warning: '需关注', medium: '需关注',
                    healthy: '稳定', low: '稳定', unknown: '待评估',
                };
                return labels[this.commandCenterRisk] || this.commandCenterRisk;
            },
            commandCenterActionSummary() {
                return this.commandCenter.actionSummary || {};
            },
            incidentHubItems() {
                const alerts = this.recentAlerts.map((item) => ({
                    key: `hub-alert-${item.id}`, kind: '告警', icon: 'fas fa-bell', tone: item.level === 'critical' ? 'critical' : 'warning',
                    title: item.message || '未命名告警', meta: [item.host && item.host.name, item.level_label || item.level, item.created_at].filter(Boolean),
                    status: item.status || 'open', statusLabel: item.status_label || '待处理',
                }));
                const incidents = (this.incidents || []).slice(0, 8).map((item) => ({
                    key: `hub-incident-${item.id}`, kind: '事件', icon: 'fas fa-triangle-exclamation', tone: item.severity === 'critical' ? 'critical' : 'warning',
                    title: item.title || `事件 #${item.id}`, meta: [item.owner ? `负责人 ${item.owner}` : '', item.sla_due_at ? `SLA ${item.sla_due_at}` : ''].filter(Boolean),
                    status: item.status || 'open', statusLabel: item.status_label || item.status || '开放',
                }));
                const approvals = this.pendingApprovals.slice(0, 8).map((item) => ({
                    key: `hub-approval-${item.id}`, kind: '审批', icon: 'fas fa-shield-halved', tone: 'pending',
                    title: item.title || `审批 #${item.id}`, meta: [item.request_type_label, item.requester].filter(Boolean),
                    status: 'pending', statusLabel: '待审批',
                }));
                return alerts.concat(incidents, approvals).slice(0, 12);
            },
            incidentHubNextActions() {
                const actions = [];
                (this.commandCenter.timeline || []).slice(0, 5).forEach((item) => actions.push({
                    key: `timeline-${item.kind || 'event'}-${item.id || item.occurred_at}`, title: item.title || `${item.kind || '事件'} #${item.id || '-'}`,
                    meta: [item.occurred_at, item.status].filter(Boolean), tone: item.level || item.status || 'pending',
                }));
                const summary = this.commandCenterActionSummary;
                if (summary.overdue) actions.unshift({ key: 'overdue', title: '处理逾期行动项', meta: [`${summary.overdue} 项需要升级`], tone: 'critical' });
                if (this.pendingApprovals.length) actions.push({ key: 'approval', title: '完成待审批变更评审', meta: [`${this.pendingApprovals.length} 项待处理`], tone: 'pending' });
                return actions.slice(0, 6);
            },
            hostMetrics() {
                return (this.dashboard && this.dashboard.host_metrics) || [];
            },
            canRunCommand() {
                return this.bootstrap && this.bootstrap.permissions && this.bootstrap.permissions.command;
            },
            canRunTask() {
                return this.bootstrap && this.bootstrap.permissions && this.bootstrap.permissions.task;
            },
            canDecideApproval() {
                return this.bootstrap && this.bootstrap.permissions && this.bootstrap.permissions.approval_admin;
            },
            visibleTabs() {
                const permissions = (this.bootstrap && this.bootstrap.permissions) || {};
                return this.tabs.filter((tab) => {
                    if (tab.permission && !permissions[tab.permission]) return false;
                    return !tab.feature || this.featureAccess[tab.feature];
                });
            },
            tabGroups() {
                const definitions = [
                    { key: 'execution', label: '执行中心', hint: '主机、命令与运行任务', icon: 'fas fa-bolt' },
                    { key: 'delivery', label: '发布交付', hint: '发布、门禁与集成状态', icon: 'fas fa-truck-fast' },
                    { key: 'governance', label: '运维治理', hint: '审批、事件与审计', icon: 'fas fa-compass' },
                ];
                return definitions.map((group) => Object.assign({}, group, {
                    tabs: this.visibleTabs.filter((tab) => tab.group === group.key),
                })).filter((group) => group.tabs.length);
            },
            hasRunningWork() {
                const activeStates = ['pending', 'running'];
                return [this.commands, this.tasks, this.deployments, this.files].some((items) => {
                    return (items || []).some((item) => activeStates.indexOf(item.status) !== -1);
                });
            },
            selectedMetricSummary() {
                if (!this.metrics || !this.metrics.series) return { cpu: null, memory: null, disk: null };
                const latest = {};
                ['cpu', 'memory', 'disk'].forEach((name) => {
                    const values = this.metrics.series[name] || [];
                    const present = values.filter((value) => value !== null && value !== undefined);
                    latest[name] = present.length ? present[present.length - 1] : null;
                });
                return latest;
            },
            metricPolyline() {
                if (!this.metrics || !this.metrics.labels || !this.metrics.labels.length) return '';
                const values = this.metrics.series.cpu || [];
                const points = [];
                const width = 720;
                const height = 220;
                const pad = 24;
                values.forEach((value, index) => {
                    if (value === null || value === undefined) return;
                    const x = values.length === 1 ? pad : pad + (index / (values.length - 1)) * (width - pad * 2);
                    const y = height - pad - (Math.max(0, Math.min(100, value)) / 100) * (height - pad * 2);
                    points.push(`${x.toFixed(1)},${y.toFixed(1)}`);
                });
                return points.join(' ');
            },
        },
        methods: {
            openGlobalSearch() {
                this.globalSearch.open = true;
                this.globalSearch.error = '';
                this.$nextTick(() => { if (this.$refs.globalSearchInput) this.$refs.globalSearchInput.focus(); });
            },
            closeGlobalSearch() { this.globalSearch.open = false; },
            onGlobalSearchKeydown(event) {
                if (event.key === 'Escape') { event.preventDefault(); this.closeGlobalSearch(); }
            },
            async runGlobalSearch() {
                const query = (this.globalSearch.query || '').trim();
                if (!query) {
                    this.globalSearch.results = { hosts: [], tasks: [], alerts: [], services: [], knowledge: [] };
                    this.globalSearch.total = 0; this.globalSearch.error = ''; return;
                }
                this.globalSearch.loading = true; this.globalSearch.error = '';
                try {
                    const payload = await apiFetch(`/devops/api/search/?q=${encodeURIComponent(query)}`);
                    this.globalSearch.results = payload.results || { hosts: [], tasks: [], alerts: [], services: [], knowledge: [] };
                    this.globalSearch.total = Number(payload.total || 0);
                } catch (error) {
                    this.globalSearch.results = { hosts: [], tasks: [], alerts: [], services: [], knowledge: [] };
                    this.globalSearch.total = 0; this.globalSearch.error = error.message || '搜索失败，请稍后重试';
                } finally { this.globalSearch.loading = false; }
            },
            async loadAll() {
                this.loading = true;
                this.error = '';
                try {
                    const [bootstrap, dashboard, hosts, commands, tasks, approvals, deployments, files] = await Promise.all([
                        apiFetch('/devops/api/bootstrap/'),
                        apiFetch('/devops/api/dashboard/'),
                        apiFetch('/devops/api/hosts/'),
                        apiFetch('/devops/api/commands/?limit=20'),
                        apiFetch(this.taskQuery()),
                        apiFetch('/devops/api/approvals/?limit=50'),
                        apiFetch('/devops/api/deployments/?limit=20'),
                        apiFetch('/devops/api/files/?limit=20'),
                    ]);
                    this.bootstrap = bootstrap;
                    this.dashboard = dashboard;
                    this.hosts = hosts.results || [];
                    this.commands = commands.results || [];
                    this.tasks = tasks.results || [];
                    this.taskFilters.total = tasks.total || 0;
                    this.taskFilters.hasNext = !!tasks.has_next;
                    this.approvals = approvals.results || [];
                    this.syncApprovalComments();
                    this.deployments = deployments.results || [];
                    this.files = files.results || [];
                    const permissions = (this.bootstrap && this.bootstrap.permissions) || {};
                    this.auditLogs = [];
                    if (permissions.audit) {
                        await this.loadAuditLogs();
                    }
                    await this.loadWorkflowSummaries();
                    await this.loadCommandCenter();
                    await this.loadNotifications();
                    await this.loadIntegrationReadiness();
                    if (!this.visibleTabs.some((tab) => tab.key === this.activeTab)) this.activeTab = 'dashboard';
                    if (!this.commandForm.host_id && this.hosts.length) this.commandForm.host_id = this.hosts[0].id;
                    if (!this.taskForm.host_ids.length && this.hosts.length) this.taskForm.host_ids = [this.hosts[0].id];
                    if (!this.metricFilters.host && this.hosts.length) this.metricFilters.host = this.hosts[0].id;
                    this.metrics = null;
                    if (permissions.metric) {
                        await this.loadMetrics();
                    }
                    this.lastLoadedAt = dashboard.updated_at || new Date().toISOString();
                    this.scheduleStatusRefresh();
                } catch (error) {
                    this.error = error.message || '工作台加载失败';
                } finally {
                    this.loading = false;
                }
            },
            async refresh() {
                this.refreshing = true;
                this.notice = '';
                await this.loadAll();
                this.refreshing = false;
            },
            taskQuery() {
                const params = new URLSearchParams({
                    limit: String(this.taskFilters.limit), page: String(this.taskFilters.page),
                });
                if (this.taskFilters.status) params.set('status', this.taskFilters.status);
                return `/devops/api/tasks/?${params.toString()}`;
            },
            async loadTasks() {
                const payload = await apiFetch(this.taskQuery());
                this.tasks = payload.results || [];
                this.taskFilters.total = payload.total || 0;
                this.taskFilters.hasNext = !!payload.has_next;
            },
            async filterTasks() {
                this.taskFilters.page = 1;
                await this.loadTasks();
            },
            async nextTaskPage() {
                if (!this.taskFilters.hasNext) return;
                this.taskFilters.page += 1;
                await this.loadTasks();
            },
            async previousTaskPage() {
                if (this.taskFilters.page <= 1) return;
                this.taskFilters.page -= 1;
                await this.loadTasks();
            },
            async loadMetrics() {
                if (!this.metricFilters.host) return;
                const query = new URLSearchParams({
                    host: this.metricFilters.host,
                    range: this.metricFilters.range,
                });
                this.metrics = await apiFetch(`/devops/api/metrics/?${query.toString()}`);
            },
            async loadOptionalSummary(url) {
                try {
                    const payload = await apiFetch(url);
                    return { available: true, results: payload.results || [] };
                } catch (error) {
                    return { available: false, results: [] };
                }
            },
            async loadWorkflowSummaries() {
                const [incidents, inspections, services, resources, costs, deliveries] = await Promise.all([
                    this.loadOptionalSummary('/devops/api/incidents/?limit=30'),
                    this.loadOptionalSummary('/devops/api/inspection-recommendations/'),
                    this.loadOptionalSummary('/devops/api/service-catalog/'),
                    this.loadOptionalSummary('/devops/api/cloud-resources/'),
                    this.loadOptionalSummary('/devops/api/cloud-costs/'),
                    this.loadOptionalSummary('/devops/api/ci-deliveries/'),
                ]);
                this.incidents = incidents.results;
                this.inspectionRecommendations = inspections.results;
                this.serviceCatalog = services.results;
                this.cloudResources = resources.results;
                this.cloudCosts = costs.results;
                this.ciDeliveries = deliveries.results;
                this.featureAccess = {
                    incidents: incidents.available || inspections.available,
                    serviceCost: services.available || resources.available || costs.available,
                    deliveryGates: deliveries.available,
                    integrationReadiness: false,
                };
            },
            async loadCommandCenter() {
                const state = this.commandCenter;
                state.loading = true;
                state.error = '';
                try {
                    const payload = await apiFetch('/devops/api/incident-command-center/');
                    state.counts = payload.counts || {};
                    state.timeline = Array.isArray(payload.timeline) ? payload.timeline.slice(0, 12) : [];
                    state.actionSummary = payload.action_items || {};
                    state.updatedAt = new Date().toLocaleTimeString('zh-CN', {
                        hour: '2-digit', minute: '2-digit', second: '2-digit', hour12: false,
                    });
                    this.featureAccess.commandCenter = true;
                } catch (error) {
                    state.counts = {};
                    state.timeline = [];
                    state.actionSummary = {};
                    state.error = error.message || '事件指挥中心加载失败';
                    this.featureAccess.commandCenter = false;
                } finally {
                    state.loading = false;
                }
            },
            async loadNotifications() {
                const state = this.notifications;
                state.loading = true; state.error = '';
                try {
                    const payload = await apiFetch('/devops/api/notifications/?limit=12');
                    state.channels = payload.channels || [];
                    state.logs = payload.logs || [];
                    state.available = true;
                } catch (error) {
                    state.channels = []; state.logs = []; state.available = false;
                    state.error = error.message || '通知摘要加载失败';
                } finally { state.loading = false; }
            },
            async loadIntegrationReadiness() {
                const state = this.integrationReadiness;
                state.loading = true; state.error = '';
                try {
                    const [readiness, connectors, blueprints, worker] = await Promise.all([
                        apiFetch('/devops/api/integration-readiness/'),
                        apiFetch('/devops/api/integration-connectors/'),
                        apiFetch('/devops/api/infrastructure-blueprints/'),
                        apiFetch('/devops/api/worker/'),
                    ]);
                    state.worker = readiness.worker || worker.worker || null;
                    state.connectors = connectors.results || readiness.connectors || [];
                    state.collections = readiness.collections || [];
                    state.blueprints = blueprints.results || [];
                    state.plans = readiness.blueprint_plans || [];
                    this.featureAccess.integrationReadiness = true;
                } catch (error) {
                    state.error = error.message || '集成就绪度加载失败';
                    this.featureAccess.integrationReadiness = false;
                } finally { state.loading = false; }
            },
            async collectIntegration(connector) {
                if (!connector || !connector.enabled || !connector.read_only || this.integrationReadiness.collecting) return;
                this.integrationReadiness.collecting = connector.id; this.error = '';
                try {
                    const result = await apiFetch('/devops/api/integration-connectors/' + encodeURIComponent(connector.id) + '/collect/', { method: 'POST', body: '{}' });
                    this.notice = '连接器采集请求已提交';
                    Object.assign(connector, { status: result.run && result.run.status || 'pending' });
                    await this.loadIntegrationReadiness();
                } catch (error) { this.error = error.message || '连接器采集失败'; }
                finally { this.integrationReadiness.collecting = null; }
            },
            async planIntegration(blueprint) {
                if (!blueprint || !blueprint.enabled || !blueprint.read_only || this.integrationReadiness.planning) return;
                this.integrationReadiness.planning = blueprint.id; this.error = '';
                try {
                    await apiFetch('/devops/api/infrastructure-blueprints/' + encodeURIComponent(blueprint.id) + '/plans/', { method: 'POST', body: '{}' });
                    this.notice = '基础设施计划已创建';
                    await this.loadIntegrationReadiness();
                } catch (error) { this.error = error.message || '创建计划失败'; }
                finally { this.integrationReadiness.planning = null; }
            },
            scheduleStatusRefresh() {
                if (this.refreshTimer) {
                    clearTimeout(this.refreshTimer);
                    this.refreshTimer = null;
                }
                if (!this.hasRunningWork) return;
                this.refreshTimer = setTimeout(async () => {
                    this.refreshTimer = null;
                    await this.refresh();
                }, 5000);
            },
            async submitCommand() {
                this.error = '';
                this.notice = '';
                if (!this.commandForm.host_id || !this.commandForm.command.trim()) {
                    this.error = '请选择主机并输入命令';
                    return;
                }
                try {
                    const payload = await apiFetch('/devops/api/commands/', {
                        method: 'POST',
                        body: JSON.stringify({
                            host_id: Number(this.commandForm.host_id),
                            command: this.commandForm.command.trim(),
                        }),
                    });
                    this.notice = payload.requires_approval ? `命令已转入审批：${payload.approval.title}` : `命令已提交：#${payload.record.id}`;
                    this.commandForm.command = '';
                    await this.reloadCommands();
                } catch (error) {
                    this.error = error.message;
                }
            },
            async submitTask() {
                this.error = '';
                this.notice = '';
                if (!this.taskForm.name.trim() || !this.taskForm.command.trim() || !this.taskForm.host_ids.length) {
                    this.error = '请填写任务名称、目标主机和命令';
                    return;
                }
                try {
                    const payload = await apiFetch('/devops/api/tasks/', {
                        method: 'POST',
                        body: JSON.stringify({
                            name: this.taskForm.name.trim(),
                            host_ids: this.taskForm.host_ids.map(Number),
                            command: this.taskForm.command.trim(),
                        }),
                    });
                    this.notice = `批量任务已提交：#${payload.task.id}`;
                    this.taskForm.name = '';
                    this.taskForm.command = '';
                    await this.reloadTasks();
                } catch (error) {
                    this.error = error.message;
                }
            },
            async reloadCommands() {
                const payload = await apiFetch('/devops/api/commands/?limit=20');
                this.commands = payload.results || [];
            },
            async reloadTasks() {
                const payload = await apiFetch('/devops/api/tasks/?limit=20');
                this.tasks = payload.results || [];
            },
            syncApprovalComments() {
                const comments = {};
                (this.approvals || []).forEach((item) => {
                    comments[item.id] = this.approvalComments[item.id] || item.comment || '';
                });
                this.approvalComments = comments;
            },
            async reloadApprovals() {
                const [bootstrap, approvals] = await Promise.all([
                    apiFetch('/devops/api/bootstrap/'),
                    apiFetch('/devops/api/approvals/?limit=50'),
                ]);
                this.bootstrap = bootstrap;
                this.approvals = approvals.results || [];
                this.syncApprovalComments();
            },
            async decideApproval(item, action) {
                if (!item || !item.id || this.approvalBusy) return;
                this.error = '';
                this.notice = '';
                this.approvalBusy = item.id;
                try {
                    const payload = await apiFetch(`/devops/api/approvals/${item.id}/decide/`, {
                        method: 'POST',
                        body: JSON.stringify({
                            action,
                            comment: this.approvalComments[item.id] || '',
                        }),
                    });
                    this.notice = `${action === 'approve' ? '已批准' : '已拒绝'}：${payload.approval.title}`;
                    await this.reloadApprovals();
                } catch (error) {
                    this.error = error.message;
                } finally {
                    this.approvalBusy = null;
                }
            },
            async loadAuditLogs() {
                const query = new URLSearchParams({ limit: '50' });
                Object.keys(this.auditFilters).forEach((key) => {
                    const value = (this.auditFilters[key] || '').trim();
                    if (value) query.set(key, value);
                });
                const payload = await apiFetch(`/devops/api/audit-logs/?${query.toString()}`);
                this.auditLogs = payload.results || [];
            },
            setActiveTab(key, event) {
                this.activeTab = key;
                this.$nextTick(() => {
                    if (event && event.currentTarget && event.currentTarget.scrollIntoView) {
                        event.currentTarget.scrollIntoView({ behavior: 'smooth', inline: 'center', block: 'nearest' });
                    }
                });
            },
            onTabKeydown(event, index) {
                const tabs = this.visibleTabs;
                let target = index;
                if (event.key === 'ArrowRight') target = (index + 1) % tabs.length;
                else if (event.key === 'ArrowLeft') target = (index - 1 + tabs.length) % tabs.length;
                else if (event.key === 'Home') target = 0;
                else if (event.key === 'End') target = tabs.length - 1;
                else return;
                event.preventDefault();
                this.setActiveTab(tabs[target].key, event);
            },
            statusClass(status) {
                return status || '';
            },
            statusIcon(status) {
                const iconMap = {
                    pending: 'fas fa-clock',
                    running: 'fas fa-spinner fa-spin',
                    success: 'fas fa-check-circle',
                    partial: 'fas fa-adjust',
                    failed: 'fas fa-times-circle',
                    blocked: 'fas fa-ban',
                    approved: 'fas fa-check',
                    rejected: 'fas fa-xmark',
                    executed: 'fas fa-bolt',
                    rolled_back: 'fas fa-rotate-left',
                };
                return iconMap[status] || 'fas fa-circle';
            },
            tabCount(key) {
                const countMap = {
                    hosts: this.hosts.length,
                    commands: this.commands.length,
                    tasks: this.tasks.length,
                    approvals: this.approvals.length,
                    deployments: this.deployments.length,
                    incidents: this.incidents.length,
                    'command-center': this.commandCenter.timeline.length + (this.commandCenterActionSummary.open || 0) + (this.commandCenterActionSummary.in_progress || 0),
                    'incident-hub': this.incidentHubItems.length,
                    'service-cost': this.serviceCatalog.length,
                    'delivery-gates': this.ciDeliveries.length,
                    files: this.files.length,
                    audit: this.auditLogs.length,
                };
                return countMap[key] || '';
            },
            metricForHost(hostId) {
                return this.hostMetrics.find((item) => item.host && item.host.id === hostId) || {};
            },
            metricWidth(value) {
                if (value === null || value === undefined) return '0%';
                return `${Math.max(0, Math.min(100, Number(value))).toFixed(1)}%`;
            },
            metricTone(value) {
                if (value === null || value === undefined) return 'muted';
                const number = Number(value);
                if (number >= 90) return 'danger';
                if (number >= 75) return 'warning';
                return 'success';
            },
            hostHealthStatus(item) {
                const values = [item.cpu, item.memory, item.disk].filter((value) => value !== null && value !== undefined);
                if (!values.length) return { key: 'muted', label: '未采集' };
                const highest = Math.max.apply(null, values.map(Number));
                if (highest >= 90) return { key: 'failed', label: '需处理' };
                if (highest >= 75) return { key: 'pending', label: '需关注' };
                return { key: 'success', label: '正常' };
            },
            percent(value) {
                if (value === null || value === undefined) return '-';
                return `${Number(value).toFixed(1)}%`;
            },
            shortText(value, length) {
                value = value || '-';
                return value.length > length ? `${value.slice(0, length)}...` : value;
            },
            workItemHref(item) {
                if (!item) return '';
                if (item.type === '命令') return `/devops/commands/${item.id}/`;
                if (item.type === '任务') return `/devops/tasks/${item.id}/`;
                if (item.type === '发布') return `/devops/deployments/${item.id}/`;
                return '';
            },
            priorityItemHref(item) {
                if (!item) return '';
                if (item.type === '告警') return '/devops/alerts/';
                if (item.type === '审批') return '/devops/approvals/';
                return '';
            },
        },
        mounted() {
            this.globalSearchHandler = (event) => {
                if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 'k') {
                    event.preventDefault(); this.openGlobalSearch();
                }
            };
            window.addEventListener('keydown', this.globalSearchHandler);
            this.loadAll();
        },
        beforeUnmount() {
            if (this.globalSearchHandler) window.removeEventListener('keydown', this.globalSearchHandler);
            if (this.refreshTimer) clearTimeout(this.refreshTimer);
        },
        template: `
            <div v-if="loading" class="vue-loading">
                <div class="spinner-border text-primary" role="status"></div>
                <span>加载 DevOps 控制台...</span>
            </div>
            <div v-else class="devops-vue-shell">
                <div class="vue-topbar">
                    <div>
                        <h1 class="vue-title">DevOps 控制台</h1>
                        <p class="vue-subtitle">[[ hosts.length ]] 台主机 · [[ commands.length ]] 条命令 · [[ approvals.length ]] 条审批</p>
                        <div class="vue-user-line">
                            <span class="vue-avatar">[[ (bootstrap.user.name || '-').slice(0, 1).toUpperCase() ]]</span>
                            <span>[[ bootstrap.user.name ]]</span>
                            <span class="vue-role-pill">[[ bootstrap.user.role ]]</span>
                        </div>
                    </div>
                    <div class="vue-topbar-actions">
                        <button class="btn btn-outline-primary global-search-trigger" type="button" @click="openGlobalSearch" aria-label="打开全局搜索"><i class="fas fa-search me-1"></i>全局搜索 <kbd>Ctrl K</kbd></button>
                        <span v-if="lastLoadedAt" class="vue-workbench-load-time">更新时间 [[ lastLoadedAt ]]</span>
                        <a class="btn btn-outline-primary" href="/devops/audit/"><i class="fas fa-clipboard-list me-1"></i>查看运行记录</a>
                        <a class="btn btn-outline-primary" href="/devops/legacy/"><i class="fas fa-table-columns me-1"></i>旧版入口</a>
                        <button class="btn btn-primary" type="button" :disabled="refreshing" @click="refresh">
                            <i class="fas fa-sync-alt me-1"></i>刷新
                        </button>
                    </div>
                </div>

                <div v-if="globalSearch.open" class="global-search-backdrop" role="presentation" @click.self="closeGlobalSearch">
                    <section class="global-search-dialog" role="dialog" aria-modal="true" aria-labelledby="global-search-title" @keydown="onGlobalSearchKeydown">
                        <div class="global-search-header"><div><h2 id="global-search-title">全局搜索</h2><p>仅显示当前账号有权访问的安全摘要</p></div><button class="btn btn-sm btn-outline-secondary" type="button" @click="closeGlobalSearch">关闭 <kbd>Esc</kbd></button></div>
                        <div class="global-search-input-row"><i class="fas fa-search" aria-hidden="true"></i><input ref="globalSearchInput" class="form-control" type="search" v-model="globalSearch.query" @input="runGlobalSearch" placeholder="搜索主机、IP、任务、告警、服务或知识库" autocomplete="off"><span v-if="globalSearch.loading" class="spinner-border spinner-border-sm" role="status" aria-label="搜索中"></span></div>
                        <div v-if="globalSearch.loading" class="global-search-state" role="status">正在搜索当前授权范围...</div>
                        <div v-else-if="globalSearch.error" class="global-search-state global-search-error" role="alert">[[ globalSearch.error ]]</div>
                        <div v-else-if="globalSearch.query.trim() && !globalSearch.total" class="global-search-state">没有找到当前授权范围内的结果。</div>
                        <div v-else-if="!globalSearch.query.trim()" class="global-search-state">输入关键词开始搜索，结果会按类型分组显示。</div>
                        <div v-else class="global-search-results"><template v-for="group in [{key:'hosts', label:'主机'}, {key:'tasks', label:'任务'}, {key:'alerts', label:'告警'}, {key:'services', label:'服务'}, {key:'knowledge', label:'知识库'}]" :key="group.key"><section v-if="globalSearch.results[group.key] && globalSearch.results[group.key].length" class="global-search-group" :aria-label="group.label"><h3>[[ group.label ]]</h3><a v-for="item in globalSearch.results[group.key]" :key="group.key + '-' + item.id" class="global-search-result" :href="item.href"><span class="global-search-result-icon"><i class="fas fa-arrow-up-right-from-square" aria-hidden="true"></i></span><span><strong>[[ item.title ]]</strong><small>[[ item.type ]] · [[ item.subtitle ]]</small></span></a></section></template></div>
                    </section>
                </div>

                <div v-if="error" class="vue-error" role="alert"><span>[[ error ]]</span><button class="btn btn-sm btn-outline-danger ms-2" type="button" @click="loadAll">重试</button></div>
                <div v-if="notice" class="alert alert-info py-2 mb-0">[[ notice ]]</div>

                <div class="vue-tabs" role="tablist" aria-label="DevOps 工作区">
                    <div v-for="group in tabGroups" :key="group.key" class="vue-tab-group">
                        <div class="vue-tab-group-label">
                            <i :class="group.icon" aria-hidden="true"></i>
                            <span>[[ group.label ]]</span>
                            <small>[[ group.hint ]]</small>
                        </div>
                        <div class="vue-tab-group-items">
                            <button v-for="tab in group.tabs" :key="tab.key" class="vue-tab" type="button" role="tab" :id="'devops-tab-' + tab.key" :aria-selected="activeTab === tab.key" :tabindex="activeTab === tab.key ? 0 : -1" :class="{active: activeTab === tab.key}" @click="setActiveTab(tab.key, $event)" @keydown="onTabKeydown($event, visibleTabs.indexOf(tab))">
                                <i :class="tab.icon" aria-hidden="true"></i>
                                <span>[[ tab.label ]]</span>
                                <em v-if="tabCount(tab.key)">[[ tabCount(tab.key) ]]</em>
                            </button>
                        </div>
                    </div>
                </div>

                <section v-if="activeTab === 'dashboard'" class="ops-workbench-dashboard" aria-label="DevOps 概览">
                    <div v-if="!specialDirectory.available" class="vue-error ops-special-directory-warning" role="status">[[ specialDirectory.label ]]缺失，相关专用能力暂不可用。</div>
                    <div class="vue-stat-grid ops-workbench-stats">
                        <div class="vue-stat-card"><div class="vue-stat-icon"><i class="fas fa-server"></i></div><div><div class="vue-stat-label">受管主机</div><div class="vue-stat-value">[[ counts.hosts || 0 ]]</div><div class="vue-stat-note">当前授权范围</div></div></div>
                        <div class="vue-stat-card"><div class="vue-stat-icon danger"><i class="fas fa-bell"></i></div><div><div class="vue-stat-label">未处理告警</div><div class="vue-stat-value">[[ counts.open_alerts || 0 ]]</div><div class="vue-stat-note">优先确认影响</div></div></div>
                        <div class="vue-stat-card"><div class="vue-stat-icon info"><i class="fas fa-shield-alt"></i></div><div><div class="vue-stat-label">待审批</div><div class="vue-stat-value">[[ pendingApprovals.length ]]</div><div class="vue-stat-note">需要决策</div></div></div>
                        <div class="vue-stat-card"><div class="vue-stat-icon success"><i class="fas fa-spinner"></i></div><div><div class="vue-stat-label">运行中工作</div><div class="vue-stat-value">[[ activeWorkCount ]]</div><div class="vue-stat-note">命令、任务和发布</div></div></div>
                    </div>
                    <div class="ops-workbench-queues">
                        <section class="vue-panel ops-priority-panel" aria-labelledby="ops-priority-title">
                            <div class="vue-panel-header"><h2 id="ops-priority-title" class="vue-panel-title"><i class="fas fa-triangle-exclamation"></i>需要处理</h2><span class="vue-panel-count">[[ priorityItems.length ]] 项</span></div>
                            <div class="vue-panel-body">
                                <div class="ops-work-queue" v-if="priorityItems.length">
                                    <div class="ops-work-item" :class="'ops-rail-' + item.status" v-for="item in priorityItems" :key="item.key">
                                        <a v-if="priorityItemHref(item)" class="ops-work-item-main ops-work-item-link" :href="priorityItemHref(item)"><div class="ops-work-item-type">[[ item.type ]]</div><div class="vue-row-title">[[ item.title ]]</div><div class="vue-row-meta"><span v-for="(value, index) in item.meta" :key="index">[[ value ]]</span></div></a>
                                        <div v-else class="ops-work-item-main"><div class="ops-work-item-type">[[ item.type ]]</div><div class="vue-row-title">[[ item.title ]]</div><div class="vue-row-meta"><span v-for="(value, index) in item.meta" :key="index">[[ value ]]</span></div></div>
                                        <span class="vue-status" :class="statusClass(item.status)">[[ item.statusLabel ]]</span>
                                    </div>
                                </div>
                                <div class="vue-empty" v-else>当前没有需要处理的告警或审批。</div>
                            </div>
                        </section>
                        <section class="vue-panel" aria-labelledby="ops-active-work-title">
                            <div class="vue-panel-header"><h2 id="ops-active-work-title" class="vue-panel-title"><i class="fas fa-spinner"></i>运行中工作</h2><span class="vue-panel-count">[[ activeWorkCount ]] 项</span></div>
                            <div class="vue-panel-body">
                                <div class="ops-work-queue" v-if="activeWorkItems.length">
                                    <div class="ops-work-item" :class="'ops-rail-' + item.status" v-for="item in activeWorkItems" :key="item.key">
                                        <a class="ops-work-item-main ops-work-item-link" :href="workItemHref(item)"><div class="ops-work-item-type">[[ item.type ]]</div><div class="vue-row-title">[[ item.title ]]</div><div class="vue-row-meta"><span v-for="(value, index) in item.meta" :key="index">[[ value ]]</span></div></a>
                                        <span class="vue-status" :class="statusClass(item.status)">[[ item.statusLabel ]]</span>
                                    </div>
                                </div>
                                <div class="vue-empty" v-else>当前没有运行中工作。</div>
                            </div>
                        </section>
                    </div>
                    <section class="vue-panel ops-host-health-panel" aria-labelledby="ops-host-health-title">
                        <div class="vue-panel-header"><h2 id="ops-host-health-title" class="vue-panel-title"><i class="fas fa-heart-pulse"></i>主机健康概览</h2><span class="vue-panel-count">[[ hostMetrics.length ]] 台</span></div>
                        <div class="ops-table-scroll" v-if="hostMetrics.length">
                            <table class="ops-host-health-table"><thead><tr><th>主机</th><th>IP</th><th>CPU</th><th>内存</th><th>磁盘</th><th>状态</th></tr></thead><tbody><tr v-for="item in hostMetrics" :key="item.host.id"><td>[[ item.host.name ]]</td><td>[[ item.host.ip || '-' ]]</td><td>[[ percent(item.cpu) ]]</td><td>[[ percent(item.memory) ]]</td><td>[[ percent(item.disk) ]]</td><td><span class="vue-status" :class="hostHealthStatus(item).key">[[ hostHealthStatus(item).label ]]</span></td></tr></tbody></table>
                        </div>
                        <div class="vue-empty" v-else>暂无可显示的主机指标；刷新数据或进入指标页查看采集状态。</div>
                    </section>
                </section>

                <section v-if="activeTab === 'hosts'" class="vue-panel">
                    <div class="vue-panel-header"><h2 class="vue-panel-title"><i class="fas fa-server"></i>主机列表</h2><span class="vue-panel-count">[[ hosts.length ]] 台</span></div>
                    <div class="vue-panel-body">
                        <div class="vue-host-card-grid" v-if="hosts.length">
                            <div class="vue-host-card" v-for="host in hosts" :key="host.id">
                                <div class="vue-host-card-head">
                                    <div class="vue-host-avatar"><i class="fas fa-server"></i></div>
                                    <div><div class="vue-row-title">[[ host.name ]]</div><div class="vue-row-meta">[[ host.hostname || '未采集主机名' ]]</div></div>
                                </div>
                                <div class="vue-host-kv"><span>IP</span><strong>[[ host.ip ]]</strong></div>
                                <div class="vue-host-kv"><span>端口</span><strong>[[ host.port || '-' ]]</strong></div>
                                <div class="vue-host-kv"><span>用户</span><strong>[[ host.user || '-' ]]</strong></div>
                                <div class="vue-host-kv"><span>应用</span><strong>[[ host.app || '-' ]]</strong></div>
                                <div class="vue-host-meter">
                                    <div><span>CPU</span><strong>[[ percent(metricForHost(host.id).cpu) ]]</strong></div>
                                    <div class="vue-progress-line"><span :class="metricTone(metricForHost(host.id).cpu)" :style="{width: metricWidth(metricForHost(host.id).cpu)}"></span></div>
                                </div>
                                <a class="btn btn-sm btn-outline-primary vue-card-action" :href="'/devops/hosts/' + host.id + '/'"><i class="fas fa-arrow-up-right-from-square me-1"></i>详情</a>
                            </div>
                        </div>
                        <div class="vue-empty" v-else>暂无可访问主机</div>
                    </div>
                </section>

                <section v-if="activeTab === 'commands'" class="vue-grid">
                    <div class="vue-panel">
                        <div class="vue-panel-header"><h2 class="vue-panel-title"><i class="fas fa-terminal"></i>提交命令</h2></div>
                        <div class="vue-panel-body">
                            <form class="vue-form-grid" @submit.prevent="submitCommand">
                                <div><label class="form-label">目标主机</label><select class="form-control" v-model="commandForm.host_id" :disabled="!canRunCommand"><option v-for="host in hosts" :key="host.id" :value="host.id">[[ host.name ]] · [[ host.ip ]]</option></select></div>
                                <div><label class="form-label">命令</label><textarea class="form-control" rows="4" v-model="commandForm.command" :disabled="!canRunCommand" placeholder="例如：uptime"></textarea></div>
                                <button class="btn btn-primary" type="submit" :disabled="!canRunCommand"><i class="fas fa-play me-1"></i>提交执行</button>
                                <div v-if="!canRunCommand" class="text-muted small">当前用户没有命令执行权限。</div>
                            </form>
                        </div>
                    </div>
                    <div class="vue-panel">
                        <div class="vue-panel-header"><h2 class="vue-panel-title"><i class="fas fa-list-check"></i>命令记录</h2><span class="vue-panel-count">[[ commands.length ]] 条</span></div>
                        <div class="vue-panel-body">
                            <div class="vue-command-list" v-if="commands.length">
                                <div class="vue-command-row" v-for="item in commands" :key="item.id">
                                    <div class="vue-row-main"><div class="vue-row-title"># [[ item.id ]] · [[ item.host ? item.host.name : '-' ]]</div><div class="vue-row-meta"><span>[[ item.created_at || '-' ]]</span><span>耗时 [[ item.duration_ms || 0 ]] ms</span></div><code>[[ shortText(item.command, 80) ]]</code></div>
                                    <span class="vue-status" :class="statusClass(item.status)"><i :class="statusIcon(item.status)"></i>[[ item.status_label ]]</span>
                                </div>
                            </div>
                            <div class="vue-empty" v-else>暂无命令记录</div>
                        </div>
                    </div>
                </section>

                <section v-if="activeTab === 'tasks'" class="vue-grid">
                    <div class="vue-panel">
                        <div class="vue-panel-header"><h2 class="vue-panel-title"><i class="fas fa-layer-group"></i>提交批量任务</h2></div>
                        <div class="vue-panel-body">
                            <form class="vue-form-grid" @submit.prevent="submitTask">
                                <div><label class="form-label">任务名称</label><input class="form-control" v-model="taskForm.name" :disabled="!canRunTask" placeholder="例如：检查 uptime"></div>
                                <div><label class="form-label">目标主机</label><select class="form-control" multiple v-model="taskForm.host_ids" :disabled="!canRunTask"><option v-for="host in hosts" :key="host.id" :value="host.id">[[ host.name ]] · [[ host.ip ]]</option></select></div>
                                <div><label class="form-label">命令</label><textarea class="form-control" rows="4" v-model="taskForm.command" :disabled="!canRunTask" placeholder="例如：uptime"></textarea></div>
                                <button class="btn btn-primary" type="submit" :disabled="!canRunTask"><i class="fas fa-paper-plane me-1"></i>提交任务</button>
                            </form>
                        </div>
                    </div>
                    <div class="vue-panel">
                        <div class="vue-panel-header"><h2 class="vue-panel-title"><i class="fas fa-bars-progress"></i>任务记录</h2><div><select class="form-select form-select-sm d-inline-block" style="width:auto" v-model="taskFilters.status" @change="filterTasks"><option value="">全部状态</option><option value="pending">等待执行</option><option value="running">执行中</option><option value="success">全部成功</option><option value="partial">部分成功</option><option value="failed">全部失败</option><option value="blocked">已拦截</option><option value="unknown">结果未知</option></select><span class="vue-panel-count ms-2">[[ taskFilters.total ]] 条</span></div></div>
                        <div class="vue-panel-body">
                            <div class="vue-command-list" v-if="tasks.length">
                                <div class="vue-command-row" v-for="task in tasks" :key="task.id">
                                    <div class="vue-row-main"><div class="vue-row-title"># [[ task.id ]] · [[ task.name ]]</div><div class="vue-row-meta"><span>[[ task.completed_host_count ]]/[[ task.host_count ]] 台主机</span><span>[[ task.progress_percent ]]%</span><span>[[ task.created_at || '-' ]]</span></div><div class="progress mt-1" style="height:6px"><div class="progress-bar" role="progressbar" :style="{width: task.progress_percent + '%'}" :aria-valuenow="task.progress_percent" aria-valuemin="0" aria-valuemax="100"></div></div><code>[[ shortText(task.command, 70) ]]</code><div class="vue-row-note">[[ task.summary || '等待执行结果回写' ]]</div></div>
                                    <a class="btn btn-sm btn-outline-primary vue-row-action" :href="'/devops/tasks/' + task.id + '/'">查看详情</a>
                                    <span class="vue-status" :class="statusClass(task.status)"><i :class="statusIcon(task.status)"></i>[[ task.status_label ]]</span>
                                </div>
                            </div>
                            <div class="vue-empty" v-else>暂无批量任务</div><div class="d-flex justify-content-between mt-2"><button class="btn btn-sm btn-outline-secondary" type="button" @click="previousTaskPage" :disabled="taskFilters.page <= 1">上一页</button><span class="text-muted small align-self-center">第 [[ taskFilters.page ]] 页</span><button class="btn btn-sm btn-outline-secondary" type="button" @click="nextTaskPage" :disabled="!taskFilters.hasNext">下一页</button></div>
                        </div>
                    </div>
                </section>

                <section v-if="activeTab === 'metrics'" class="vue-panel">
                    <div class="vue-panel-header">
                        <h2 class="vue-panel-title"><i class="fas fa-chart-line"></i>监控指标</h2>
                        <div class="vue-filter-row">
                            <select class="form-control form-control-sm" v-model="metricFilters.host" @change="loadMetrics">
                                <option v-for="host in hosts" :key="host.id" :value="host.id">[[ host.name ]]</option>
                            </select>
                            <select class="form-control form-control-sm" v-model="metricFilters.range" @change="loadMetrics">
                                <option value="6h">最近 6 小时</option><option value="24h">最近 24 小时</option><option value="7d">最近 7 天</option><option value="30d">最近 30 天</option>
                            </select>
                        </div>
                    </div>
                    <div class="vue-panel-body">
                        <div class="vue-metric-summary">
                            <div><span>CPU</span><strong>[[ percent(selectedMetricSummary.cpu) ]]</strong><div class="vue-progress-line"><span :class="metricTone(selectedMetricSummary.cpu)" :style="{width: metricWidth(selectedMetricSummary.cpu)}"></span></div></div>
                            <div><span>内存</span><strong>[[ percent(selectedMetricSummary.memory) ]]</strong><div class="vue-progress-line"><span :class="metricTone(selectedMetricSummary.memory)" :style="{width: metricWidth(selectedMetricSummary.memory)}"></span></div></div>
                            <div><span>磁盘</span><strong>[[ percent(selectedMetricSummary.disk) ]]</strong><div class="vue-progress-line"><span :class="metricTone(selectedMetricSummary.disk)" :style="{width: metricWidth(selectedMetricSummary.disk)}"></span></div></div>
                        </div>
                        <div class="vue-chart-wrap">
                            <svg class="vue-metric-chart" viewBox="0 0 720 220" role="img" aria-label="CPU趋势图">
                                <line x1="24" y1="196" x2="696" y2="196" stroke="#e2e8f0"></line>
                                <line x1="24" y1="110" x2="696" y2="110" stroke="#e2e8f0"></line>
                                <line x1="24" y1="24" x2="696" y2="24" stroke="#e2e8f0"></line>
                                <polyline v-if="metricPolyline" :points="metricPolyline" fill="none" stroke="#2563eb" stroke-width="3" stroke-linecap="round" stroke-linejoin="round"></polyline>
                                <text v-if="!metricPolyline" x="360" y="112" text-anchor="middle" fill="#64748b">当前范围暂无 CPU 趋势数据</text>
                            </svg>
                        </div>
                        <div class="vue-row-meta mt-2">当前主机：[[ metrics && metrics.host ? metrics.host.name : '-' ]] · 样本数：[[ metrics ? metrics.labels.length : 0 ]]</div>
                    </div>
                </section>

                <section v-if="activeTab === 'approvals'" class="vue-panel">
                    <div class="vue-panel-header"><h2 class="vue-panel-title"><i class="fas fa-shield-alt"></i>审批列表</h2><span class="vue-panel-count">[[ approvals.length ]] 条</span></div>
                    <div class="vue-panel-body">
                        <div class="vue-command-list" v-if="approvals.length">
                            <div class="vue-command-row" v-for="item in approvals" :key="item.id">
                                <div class="vue-row-main">
                                    <div class="vue-row-title"># [[ item.id ]] · [[ item.title ]]</div>
                                    <div class="vue-row-meta">
                                        <span>[[ item.request_type_label ]]</span>
                                        <span>申请人 [[ item.requester || '-' ]]</span>
                                        <span>[[ item.created_at || '-' ]]</span>
                                        <span v-if="item.approver">审批人 [[ item.approver ]]</span>
                                    </div>
                                    <div class="vue-row-note">[[ item.reason || item.comment || '-' ]]</div>
                                    <div class="vue-approval-actions" v-if="item.status === 'pending' && canDecideApproval">
                                        <input class="form-control form-control-sm" maxlength="500" v-model="approvalComments[item.id]" placeholder="审批意见">
                                        <button class="btn btn-sm btn-success" type="button" :disabled="approvalBusy === item.id" @click="decideApproval(item, 'approve')"><i class="fas fa-check me-1"></i>批准</button>
                                        <button class="btn btn-sm btn-outline-danger" type="button" :disabled="approvalBusy === item.id" @click="decideApproval(item, 'reject')"><i class="fas fa-xmark me-1"></i>拒绝</button>
                                    </div>
                                </div>
                                <span class="vue-status" :class="statusClass(item.status)"><i :class="statusIcon(item.status)"></i>[[ item.status_label ]]</span>
                            </div>
                        </div>
                        <div class="vue-empty" v-else>暂无审批</div>
                    </div>
                </section>

                <section v-if="activeTab === 'deployments'" class="vue-panel">
                    <div class="vue-panel-header"><h2 class="vue-panel-title"><i class="fas fa-rocket"></i>发布记录</h2><span class="vue-panel-count">[[ deployments.length ]] 条</span></div>
                    <div class="vue-panel-body">
                        <div class="vue-command-list" v-if="deployments.length">
                            <div class="vue-command-row" v-for="item in deployments" :key="item.id">
                                <div class="vue-row-main"><div class="vue-row-title"># [[ item.id ]] · [[ item.app.name ]] [[ item.version ]]</div><div class="vue-row-meta"><span>[[ item.host_count ]] 台主机</span><span>[[ item.created_by || '-' ]]</span><span>[[ item.created_at || '-' ]]</span></div><div class="vue-row-note">[[ item.summary || item.description || '-' ]]</div></div>
                                <span class="vue-status" :class="statusClass(item.status)"><i :class="statusIcon(item.status)"></i>[[ item.status_label ]]</span>
                            </div>
                        </div>
                        <div class="vue-empty" v-else>暂无发布记录</div>
                    </div>
                </section>

                <section v-if="activeTab === 'command-center'" class="ops-command-center" aria-label="统一事件指挥中心">
                    <div class="ops-command-center-heading">
                        <div>
                            <div class="ops-command-center-kicker">统一事件指挥中心</div>
                            <h2>风险与协同状态</h2>
                            <p>汇总当前授权范围内的告警、事件、发布、SLO、CI、审批与行动项。</p>
                        </div>
                        <div class="ops-command-center-actions">
                            <small v-if="commandCenter.updatedAt" class="vue-row-meta">更新于 [[ commandCenter.updatedAt ]]</small>
                            <button class="btn btn-sm btn-outline-primary" type="button" :disabled="commandCenter.loading" @click="loadCommandCenter">[[ commandCenter.loading ? '刷新中' : '刷新摘要' ]]</button>
                            <span class="vue-status ops-command-center-risk" :class="statusClass(commandCenterRisk)"><i :class="statusIcon(commandCenterRisk)"></i>[[ commandCenterRiskLabel ]]</span>
                        </div>
                    </div>
                    <div v-if="commandCenter.loading" class="vue-panel"><div class="vue-empty">正在加载事件指挥摘要...</div></div>
                    <div v-else-if="commandCenter.error" class="vue-error" role="alert">[[ commandCenter.error ]]</div>
                    <template v-else>
                        <div class="ops-command-center-counts" aria-label="风险计数">
                            <div class="ops-command-center-count" :class="{'is-danger': commandCenterCounts.critical_incidents}"><span>紧急事件</span><strong>[[ commandCenterCounts.critical_incidents || 0 ]]</strong></div>
                            <div class="ops-command-center-count" :class="{'is-danger': commandCenterCounts.open_incidents}"><span>开放事件</span><strong>[[ commandCenterCounts.open_incidents || 0 ]]</strong></div>
                            <div class="ops-command-center-count" :class="{'is-warning': commandCenterCounts.unhealthy_releases}"><span>异常发布</span><strong>[[ commandCenterCounts.unhealthy_releases || 0 ]]</strong></div>
                            <div class="ops-command-center-count" :class="{'is-warning': commandCenterCounts.exhausted_slos}"><span>SLO 耗尽</span><strong>[[ commandCenterCounts.exhausted_slos || 0 ]]</strong></div>
                            <div class="ops-command-center-count" :class="{'is-danger': commandCenterCounts.failed_ci_deliveries}"><span>失败 CI</span><strong>[[ commandCenterCounts.failed_ci_deliveries || 0 ]]</strong></div>
                            <div class="ops-command-center-count" :class="{'is-warning': commandCenterCounts.pending_approvals}"><span>待审批</span><strong>[[ commandCenterCounts.pending_approvals || 0 ]]</strong></div>
                            <div class="ops-command-center-count"><span>活跃告警</span><strong>[[ commandCenterCounts.active_alerts || 0 ]]</strong></div>
                        </div>
                        <div class="ops-command-center-grid">
                            <section class="vue-panel" aria-labelledby="command-center-timeline-title">
                                <div class="vue-panel-header"><h3 id="command-center-timeline-title" class="vue-panel-title"><i class="fas fa-stream"></i>事件时间线</h3><span class="vue-panel-count">[[ commandCenter.timeline.length ]] 条</span></div>
                                <div class="vue-panel-body">
                                    <div class="ops-command-timeline" v-if="commandCenter.timeline.length">
                                        <div v-for="(item, index) in commandCenter.timeline" :key="item.kind + '-' + item.id + '-' + index" class="ops-command-timeline-item">
                                            <span class="ops-command-timeline-dot" :class="statusClass(item.severity || item.status)"></span>
                                            <div><div class="vue-row-title">[[ item.kind || '事件' ]] <span v-if="item.id"># [[ item.id ]]</span></div><div class="vue-row-meta"><span>[[ item.occurred_at || '-' ]]</span><span v-if="item.status">[[ item.status ]]</span></div></div>
                                        </div>
                                    </div>
                                    <div class="vue-empty" v-else>当前授权范围内没有需要展示的事件记录。</div>
                                </div>
                            </section>
                            <section class="vue-panel" aria-labelledby="command-center-actions-title">
                                <div class="vue-panel-header"><h3 id="command-center-actions-title" class="vue-panel-title"><i class="fas fa-list-check"></i>行动项</h3><span class="vue-panel-count">[[ (commandCenterActionSummary.open || 0) + (commandCenterActionSummary.in_progress || 0) ]] 项</span></div>
                                <div class="vue-panel-body">
                                    <div class="ops-command-action-summary" v-if="commandCenterActionSummary.open || commandCenterActionSummary.in_progress || commandCenterActionSummary.overdue">
                                        <div><span>待处理</span><strong>[[ commandCenterActionSummary.open || 0 ]]</strong></div><div><span>处理中</span><strong>[[ commandCenterActionSummary.in_progress || 0 ]]</strong></div><div><span>已逾期</span><strong>[[ commandCenterActionSummary.overdue || 0 ]]</strong></div>
                                    </div>
                                    <div class="vue-empty" v-else>当前没有待跟进的行动项。</div>
                                </div>
                            </section>
                        </div>
                    </template>
                </section>

                <section v-if="activeTab === 'incident-hub'" class="ops-incident-hub" aria-label="事件闭环工作台">
                    <div class="ops-incident-hub-heading">
                        <div><div class="ops-command-center-kicker">P0 · 事件闭环</div><h2>从信号到行动</h2><p>统一查看告警、事件、审批和通知状态，明确当前最该做的下一步。</p></div>
                        <div class="ops-command-center-actions"><small class="vue-row-meta" v-if="lastLoadedAt">数据更新于 [[ lastLoadedAt ]]</small><button class="btn btn-sm btn-outline-primary" type="button" :disabled="refreshing" @click="refresh"><i class="fas fa-rotate" :class="{'fa-spin': refreshing}" aria-hidden="true"></i>刷新闭环</button></div>
                    </div>
                    <div class="ops-incident-hub-stats">
                        <div class="ops-incident-hub-stat is-danger"><span>待处理信号</span><strong>[[ incidentHubItems.length ]]</strong><small>告警、事件、审批</small></div>
                        <div class="ops-incident-hub-stat"><span>开放事件</span><strong>[[ commandCenterCounts.open_incidents || incidents.length || 0 ]]</strong><small>当前授权范围</small></div>
                        <div class="ops-incident-hub-stat is-warning"><span>待审批</span><strong>[[ pendingApprovals.length ]]</strong><small>需人工确认</small></div>
                        <div class="ops-incident-hub-stat"><span>通知渠道</span><strong>[[ notifications.channels.length ]]</strong><small>[[ notifications.available ? '已接入' : '未授权/未配置' ]]</small></div>
                    </div>
                    <div class="ops-incident-hub-grid">
                        <section class="vue-panel" aria-labelledby="incident-hub-signals-title"><div class="vue-panel-header"><h3 id="incident-hub-signals-title" class="vue-panel-title"><i class="fas fa-wave-square"></i>待处理信号</h3><span class="vue-panel-count">[[ incidentHubItems.length ]] 条</span></div><div class="vue-panel-body"><div class="ops-incident-signal-list" v-if="incidentHubItems.length"><div class="ops-incident-signal" v-for="item in incidentHubItems" :key="item.key"><span class="ops-incident-signal-icon" :class="item.tone"><i :class="item.icon" aria-hidden="true"></i></span><div class="ops-incident-signal-main"><div class="vue-row-title">[[ item.title ]]</div><div class="vue-row-meta"><span>[[ item.kind ]]</span><span v-for="meta in item.meta" :key="meta">[[ meta ]]</span></div></div><span class="vue-status" :class="statusClass(item.status)">[[ item.statusLabel ]]</span></div></div><div class="vue-empty" v-else>当前没有待处理的告警、事件或审批。</div></div></section>
                        <section class="vue-panel" aria-labelledby="incident-hub-actions-title"><div class="vue-panel-header"><h3 id="incident-hub-actions-title" class="vue-panel-title"><i class="fas fa-list-check"></i>下一步动作</h3><span class="vue-panel-count">[[ incidentHubNextActions.length ]] 项</span></div><div class="vue-panel-body"><div class="ops-incident-next-list" v-if="incidentHubNextActions.length"><div class="ops-incident-next" v-for="(item, index) in incidentHubNextActions" :key="item.key"><span class="ops-incident-next-index">[[ index + 1 ]]</span><div><div class="vue-row-title">[[ item.title ]]</div><div class="vue-row-meta"><span v-for="meta in item.meta" :key="meta">[[ meta ]]</span></div></div><span class="ops-incident-next-arrow" :class="item.tone"><i class="fas fa-arrow-right" aria-hidden="true"></i></span></div></div><div class="vue-empty" v-else>暂无待跟进动作，系统处于稳定状态。</div></div></section>
                    </div>
                    <section class="vue-panel" aria-labelledby="incident-hub-notifications-title"><div class="vue-panel-header"><h3 id="incident-hub-notifications-title" class="vue-panel-title"><i class="fas fa-paper-plane"></i>通知摘要</h3><span class="vue-panel-count">[[ notifications.logs.length ]] 条记录</span></div><div class="vue-panel-body"><div v-if="notifications.loading" class="vue-empty">正在加载通知摘要...</div><div v-else-if="notifications.error" class="vue-empty">[[ notifications.error ]]</div><div v-else-if="notifications.logs.length" class="ops-incident-notification-list"><div class="ops-incident-notification" v-for="log in notifications.logs.slice(0, 6)" :key="log.id"><div><div class="vue-row-title">[[ log.event_type_label || log.event_type || '通知事件' ]]</div><div class="vue-row-meta"><span>[[ log.channel_name || log.channel || '-' ]]</span><span>[[ log.created_at || '-' ]]</span></div></div><span class="vue-status" :class="statusClass(log.status)">[[ log.status_label || log.status || '-' ]]</span></div></div><div v-else class="vue-empty">暂无通知记录或当前账号无通知权限。</div></div></section>
                </section>

                <section v-if="activeTab === 'incidents'" class="vue-grid">
                    <div class="vue-panel">
                        <div class="vue-panel-header"><h2 class="vue-panel-title"><i class="fas fa-triangle-exclamation"></i>事件工单</h2><span class="vue-panel-count">[[ incidents.length ]] 条</span></div>
                        <div class="vue-panel-body"><div class="vue-command-list" v-if="incidents.length"><div class="vue-command-row" v-for="item in incidents" :key="item.id"><div class="vue-row-main"><div class="vue-row-title"># [[ item.id ]] · [[ item.title ]]</div><div class="vue-row-meta"><span>[[ item.severity_label || item.severity ]]</span><span>负责人 [[ item.owner || '-' ]]</span><span>SLA [[ item.sla_due_at || '-' ]]</span></div><div class="vue-row-note">[[ shortText(item.description, 120) ]]</div></div><span class="vue-status" :class="statusClass(item.status)"><i :class="statusIcon(item.status)"></i>[[ item.status_label || item.status ]]</span></div></div><div class="vue-empty" v-else>当前授权范围内暂无事件</div></div>
                    </div>
                    <div class="vue-panel">
                        <div class="vue-panel-header"><h2 class="vue-panel-title"><i class="fas fa-clipboard-check"></i>巡检建议</h2><span class="vue-panel-count">[[ inspectionRecommendations.length ]] 条</span></div>
                        <div class="vue-panel-body"><div class="vue-command-list" v-if="inspectionRecommendations.length"><div class="vue-command-row" v-for="item in inspectionRecommendations" :key="item.id"><div class="vue-row-main"><div class="vue-row-title">运行手册 # [[ item.runbook_id ]]</div><div class="vue-row-meta"><span>主机 # [[ item.host_id ]]</span><span>检查结果 # [[ item.compliance_result_id ]]</span><span>[[ item.created_at || '-' ]]</span></div><div class="vue-row-note">[[ item.summary || '-' ]]</div></div><span class="vue-status" :class="statusClass(item.status)"><i :class="statusIcon(item.status)"></i>[[ item.status ]]</span></div></div><div class="vue-empty" v-else>暂无可见巡检建议</div></div>
                    </div>
                </section>

                <section v-if="activeTab === 'service-cost'" class="vue-grid">
                    <div class="vue-panel">
                        <div class="vue-panel-header"><h2 class="vue-panel-title"><i class="fas fa-sitemap"></i>服务目录</h2><span class="vue-panel-count">[[ serviceCatalog.length ]] 项</span></div>
                        <div class="vue-panel-body"><div class="vue-command-list" v-if="serviceCatalog.length"><div class="vue-command-row" v-for="item in serviceCatalog" :key="item.id"><div class="vue-row-main"><div class="vue-row-title">[[ item.name ]]</div><div class="vue-row-meta"><span>负责人 [[ item.owner || '-' ]]</span><span>[[ item.environment_label || item.environment ]]</span><span>[[ item.lifecycle_label || item.lifecycle ]]</span><span>[[ item.criticality_label || item.criticality ]]</span></div><div class="vue-row-note">[[ item.description || '-' ]]</div></div></div></div><div class="vue-empty" v-else>暂无可见服务目录记录</div></div>
                    </div>
                    <div class="vue-panel">
                        <div class="vue-panel-header"><h2 class="vue-panel-title"><i class="fas fa-cloud"></i>云资源与日成本</h2><span class="vue-panel-count">[[ cloudResources.length ]] 个资源</span></div>
                        <div class="vue-panel-body"><div class="vue-command-list" v-if="cloudResources.length || cloudCosts.length"><div class="vue-command-row" v-for="item in cloudResources" :key="'resource-' + item.id"><div class="vue-row-main"><div class="vue-row-title">[[ item.provider ]] · [[ item.resource_identifier ]]</div><div class="vue-row-meta"><span>[[ item.resource_type ]]</span><span>[[ item.region ]]</span><span>服务 [[ item.service.name ]]</span></div></div></div><div class="vue-command-row" v-for="item in cloudCosts" :key="'cost-' + item.resource_id + '-' + item.cost_date"><div class="vue-row-main"><div class="vue-row-title">[[ item.service.name ]] · [[ item.provider ]]</div><div class="vue-row-meta"><span>[[ item.cost_date ]]</span><span>资源 # [[ item.resource_id ]]</span></div></div><strong>[[ item.amount ]] [[ item.currency ]]</strong></div></div><div class="vue-empty" v-else>暂无授权范围内的云资源或成本摘要</div></div>
                    </div>
                </section>

                <section v-if="activeTab === 'delivery-gates'" class="vue-panel">
                    <div class="vue-panel-header"><h2 class="vue-panel-title"><i class="fas fa-code-branch"></i>CI 发布门禁</h2><span class="vue-panel-count">[[ ciDeliveries.length ]] 条</span></div>
                    <div class="vue-panel-body"><div class="vue-command-list" v-if="ciDeliveries.length"><div class="vue-command-row" v-for="item in ciDeliveries" :key="item.id"><div class="vue-row-main"><div class="vue-row-title">[[ item.provider_label || item.provider ]] · [[ item.repository ]]</div><div class="vue-row-meta"><span>修订 [[ item.revision || '-' ]]</span><span>发布 # [[ item.release_id || '-' ]]</span><span>[[ item.received_at || '-' ]]</span></div><div class="vue-row-note">[[ item.summary || '-' ]]</div></div><span class="vue-status" :class="statusClass(item.status)"><i :class="statusIcon(item.status)"></i>[[ item.status_label || item.status ]]</span></div></div><div class="vue-empty" v-else>CI 摘要接口尚未启用或当前账号无访问权限。</div></div>
                </section>

                <section v-if="activeTab === 'integration-readiness'" class="vue-grid">
                    <div class="vue-panel vue-grid-span-2">
                        <div class="vue-panel-header"><h2 class="vue-panel-title"><i class="fas fa-heart-pulse"></i>集成就绪度</h2><button class="btn btn-sm btn-outline-primary" type="button" :disabled="integrationReadiness.loading" @click="loadIntegrationReadiness">刷新</button></div>
                        <div class="vue-panel-body">
                            <div v-if="integrationReadiness.error" class="vue-empty vue-error">[[ integrationReadiness.error ]]</div>
                            <div v-else-if="integrationReadiness.loading" class="vue-empty">正在加载集成状态...</div>
                            <div v-else class="ops-readiness-grid">
                                <div class="vue-command-row"><div class="vue-row-main"><div class="vue-row-title">Worker / Scheduler</div><div class="vue-row-meta"><span>待处理 [[ integrationReadiness.worker && integrationReadiness.worker.summary ? integrationReadiness.worker.summary.pending : 0 ]]</span><span>超时 [[ integrationReadiness.worker && integrationReadiness.worker.summary ? integrationReadiness.worker.summary.timed_out : 0 ]]</span></div></div><span class="vue-status success">状态摘要</span></div>
                                <div class="vue-command-row" v-for="connector in integrationReadiness.connectors" :key="'connector-' + connector.id"><div class="vue-row-main"><div class="vue-row-title">连接器 · [[ connector.name ]]</div><div class="vue-row-meta"><span>[[ connector.connector_type ]]</span><span>[[ connector.status || 'blocked' ]]</span></div></div><button class="btn btn-sm btn-outline-primary" type="button" :disabled="!connector.enabled || !connector.read_only || integrationReadiness.collecting === connector.id" @click="collectIntegration(connector)">[[ integrationReadiness.collecting === connector.id ? '提交中' : (connector.enabled && connector.read_only ? '触发采集' : '不可触发') ]]</button></div>
                                <div class="vue-command-row" v-for="blueprint in integrationReadiness.blueprints" :key="'blueprint-' + blueprint.id"><div class="vue-row-main"><div class="vue-row-title">蓝图 · [[ blueprint.name ]]</div><div class="vue-row-meta"><span>[[ blueprint.provider_type ]]</span><span>[[ blueprint.enabled ? '启用' : '停用' ]] · [[ blueprint.read_only ? '只读' : '受控' ]]</span></div><div class="vue-row-note">[[ blueprint.summary || '无摘要' ]]</div></div><button class="btn btn-sm btn-outline-primary" type="button" :disabled="!blueprint.enabled || !blueprint.read_only || integrationReadiness.planning === blueprint.id" @click="planIntegration(blueprint)">[[ integrationReadiness.planning === blueprint.id ? '创建中' : (blueprint.enabled && blueprint.read_only ? '创建计划' : '不可计划') ]]</button></div>
                                <div class="vue-command-row" v-for="run in integrationReadiness.collections" :key="'collection-' + run.id"><div class="vue-row-main"><div class="vue-row-title">采集运行 # [[ run.id ]]</div><div class="vue-row-meta"><span>连接器 # [[ run.connector_id ]]</span><span>[[ run.status ]]</span><span>发现 [[ run.finding_count ]]</span><span>[[ run.finished_at || run.started_at || '-' ]]</span></div></div></div>
                                <div class="vue-command-row" v-for="plan in integrationReadiness.plans" :key="'plan-' + plan.id"><div class="vue-row-main"><div class="vue-row-title">基础设施计划 # [[ plan.id ]]</div><div class="vue-row-meta"><span>蓝图 # [[ plan.blueprint_id ]]</span><span>[[ plan.status ]]</span><span>资源 [[ plan.resource_count ]]</span><span>[[ plan.created_at || '-' ]]</span></div><div class="vue-row-note">[[ plan.summary || '无摘要' ]]</div></div></div>
                                <div v-if="!integrationReadiness.connectors.length && !integrationReadiness.blueprints.length && !integrationReadiness.collections.length && !integrationReadiness.plans.length" class="vue-empty">暂无集成就绪记录</div>
                            </div>
                        </div>
                    </div>
                </section>

                <section v-if="activeTab === 'files'" class="vue-panel">
                    <div class="vue-panel-header"><h2 class="vue-panel-title"><i class="fas fa-file-arrow-up"></i>文件分发</h2><span class="vue-panel-count">[[ files.length ]] 条</span></div>
                    <div class="vue-panel-body">
                        <div class="vue-command-list" v-if="files.length">
                            <div class="vue-command-row" v-for="item in files" :key="item.id">
                                <div class="vue-row-main"><div class="vue-row-title"># [[ item.id ]] · [[ item.name ]]</div><div class="vue-row-meta"><span>[[ item.host_count ]] 台主机</span><span>[[ item.created_by || '-' ]]</span><span>[[ item.created_at || '-' ]]</span></div><code>[[ item.remote_path || '-' ]]</code><div class="vue-row-note">[[ item.summary || '等待执行结果回写' ]]</div></div>
                                <span class="vue-status" :class="statusClass(item.status)"><i :class="statusIcon(item.status)"></i>[[ item.status_label ]]</span>
                            </div>
                        </div>
                        <div class="vue-empty" v-else>暂无文件分发记录</div>
                    </div>
                </section>

                <section v-if="activeTab === 'audit'" class="vue-panel">
                    <div class="vue-panel-header">
                        <h2 class="vue-panel-title"><i class="fas fa-clipboard-list"></i>审计日志</h2>
                        <span class="vue-panel-count">[[ auditLogs.length ]] 条</span>
                    </div>
                    <div class="vue-panel-body">
                        <form class="vue-filter-row vue-audit-filter" @submit.prevent="loadAuditLogs">
                            <input class="form-control form-control-sm" v-model="auditFilters.q" placeholder="关键字">
                            <input class="form-control form-control-sm" v-model="auditFilters.user" placeholder="用户">
                            <input class="form-control form-control-sm" v-model="auditFilters.action" placeholder="动作">
                            <input class="form-control form-control-sm" v-model="auditFilters.target_type" placeholder="对象类型">
                            <button class="btn btn-sm btn-primary" type="submit"><i class="fas fa-search me-1"></i>查询</button>
                        </form>
                        <div class="vue-command-list mt-3" v-if="auditLogs.length">
                            <div class="vue-command-row vue-audit-row" v-for="log in auditLogs" :key="log.id">
                                <div class="vue-row-main">
                                    <div class="vue-row-title">[[ log.action || '-' ]]</div>
                                    <div class="vue-row-meta">
                                        <span>用户 [[ log.user || '-' ]]</span>
                                        <span>对象 [[ log.target_type || '-' ]]# [[ log.target_id || '-' ]]</span>
                                        <span>[[ log.created_at || '-' ]]</span>
                                        <span>IP [[ log.ip_address || '-' ]]</span>
                                    </div>
                                    <div class="vue-row-note vue-audit-detail">[[ log.detail || '-' ]]</div>
                                </div>
                            </div>
                        </div>
                        <div class="vue-empty" v-else>暂无审计日志</div>
                    </div>
                </section>
            </div>
        `,
    }).mount('#devops-vue-root');
})();
