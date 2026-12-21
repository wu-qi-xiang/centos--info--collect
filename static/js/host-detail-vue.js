(function () {
    const root = document.getElementById('host-detail-vue-root');
    if (!root) return;
    if (!window.Vue) {
        root.innerHTML = '<div class="vue-error">Vue 加载失败，请检查本地 Vue 静态文件。</div>';
        return;
    }
    const hostId = encodeURIComponent(root.dataset.hostId || '');
    const blocks = ['overview', 'metrics', 'alerts', 'tasks', 'audit'];
    async function fetchBlock(block) {
        const response = await fetch(`/devops/api/hosts/${hostId}/detail/?block=${block}`, { credentials: 'same-origin' });
        const payload = await response.json();
        if (!response.ok || payload.ok === false) throw new Error(payload.message || '数据暂不可用');
        return payload;
    }
    window.Vue.createApp({
        delimiters: ['[[', ']]'],
        data() {
            return { host: null, blocks: Object.fromEntries(blocks.map((key) => [key, { loading: true, error: '', data: null, results: [] }])) };
        },
        computed: {
            title() { return this.host && (this.host.name || this.host.hostname || this.host.ip) || '主机详情'; },
            metricRows() { return (this.blocks.metrics.data && this.blocks.metrics.data.series) || []; },
        },
        methods: {
            async loadBlock(block) {
                const state = this.blocks[block];
                state.loading = true; state.error = '';
                try {
                    const payload = await fetchBlock(block);
                    state.data = payload.data || null; state.results = payload.results || [];
                    if (block === 'overview') this.host = payload.data;
                } catch (error) { state.error = error.message || '数据暂不可用'; }
                finally { state.loading = false; }
            },
            loadAll() { blocks.forEach((block) => this.loadBlock(block)); },
            reload(block) { this.loadBlock(block); },
            value(value) { return value === null || value === undefined || value === '' ? '-' : value; },
            blockLabel(block) { return { metrics: '监控指标', alerts: '活动告警', tasks: '任务历史', audit: '审计记录' }[block] || block; },
        },
        mounted() { this.loadAll(); },
        template: `
            <div class="vue-topbar">
                <div><a class="btn btn-sm btn-outline-secondary mb-2" href="/devops/vue/"><i class="fas fa-arrow-left me-1"></i>返回工作台</a><h1 class="vue-title">[[ title ]]</h1><p class="vue-subtitle">主机 360°详情 · 仅显示当前账号授权范围内的数据</p></div>
                <div class="vue-topbar-actions"><button class="btn btn-primary" type="button" @click="loadAll"><i class="fas fa-sync-alt me-1"></i>刷新全部</button></div>
            </div>
            <section class="vue-panel host-detail-overview"><div class="vue-panel-header"><h2 class="vue-panel-title"><i class="fas fa-server"></i>主机概览</h2></div><div class="vue-panel-body" v-if="host"><div class="vue-host-kv"><span>主机名</span><strong>[[ value(host.hostname) ]]</strong></div><div class="vue-host-kv"><span>IP</span><strong>[[ value(host.ip) ]]</strong></div><div class="vue-host-kv"><span>端口</span><strong>[[ value(host.port) ]]</strong></div><div class="vue-host-kv"><span>登录用户</span><strong>[[ value(host.user) ]]</strong></div><div class="vue-host-kv"><span>应用</span><strong>[[ value(host.app) ]]</strong></div></div><div class="vue-loading" v-else-if="blocks.overview.loading">正在加载主机概览...</div><div class="vue-error" v-else>[[ blocks.overview.error || '主机概览不可用' ]]</div></section>
            <div class="host-detail-grid">
                <section v-for="block in ['metrics','alerts','tasks','audit']" :key="block" class="vue-panel host-detail-block"><div class="vue-panel-header"><h2 class="vue-panel-title"><i class="fas" :class="{ 'fa-chart-line': block === 'metrics', 'fa-bell': block === 'alerts', 'fa-layer-group': block === 'tasks', 'fa-clipboard-list': block === 'audit' }"></i>[[ blockLabel(block) ]]</h2><button class="btn btn-sm btn-outline-secondary" type="button" @click="reload(block)">重试</button></div><div class="vue-panel-body"><div v-if="blocks[block].loading" class="vue-loading" role="status">正在加载[[ blockLabel(block) ]]...</div><div v-else-if="blocks[block].error" class="vue-error" role="alert">[[ blocks[block].error ]]</div><div v-else-if="block === 'metrics' && metricRows.length" class="host-detail-list"><div v-for="row in metricRows" :key="row.collected_at + row.metric" class="vue-row"><strong>[[ row.metric ]]</strong><span>[[ value(row.value) ]]%</span><small>[[ row.collected_at ]]</small></div></div><div v-else-if="blocks[block].results.length" class="host-detail-list"><div v-for="item in blocks[block].results" :key="block + '-' + item.id" class="vue-row"><div><strong>[[ item.name || item.action || item.metric || ('#' + item.id) ]]</strong><small>[[ item.status_label || item.status || item.created_at || '-' ]]</small></div><span v-if="item.level_label" class="vue-status">[[ item.level_label ]]</span><span v-else>[[ item.created_at || '-' ]]</span></div></div><div v-else class="vue-empty">暂无[[ blockLabel(block) ]]数据</div></div></section>
            </div>`
    }).mount('#host-detail-vue-root');
})();
