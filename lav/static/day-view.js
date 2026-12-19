class DayView {
    static palette = ['var(--deep-sky-blue)', 'var(--yellow)', 'var(--spring-green)',
        'var(--light-pink)', 'var(--lilla)', 'var(--orange)', 'var(--dodger-blue)', 'var(--dark-gray)'];
    static states = {
        execution: ['Agent Execution Time', 'var(--dodger-blue)',
            'Time the agent or its subagents spent working on a request, including tool calls. Overlapping work within the group counts once.'],
        return: ['User Response Time', 'var(--yellow)',
            'From the agent’s reply to your next message in the same session. This can include breaks or work elsewhere. If you never return, no yellow bar appears.'],
        elsewhere: ['Input elsewhere', 'var(--dv-yellow-muted)',
            'Before returning, the same person interacted with another session during the displayed day. The pale yellow band covers the gap, not time spent on that other task.'],
        deferred: ['Long pause', 'var(--dim-gray)',
            'Time from the reply to the next human request reached the selected threshold. This display setting keeps the full duration and does not measure inactivity.'],
        blocked: ['Agent Waiting for User', 'var(--orange)',
            'The agent paused for an answer or permission. The log shows when it asked and when the wait ended. A subagent may still be working.'],
        unknown: ['Unknown', 'var(--dim-gray)',
            'The log has too little information to measure this turn. A hollow dot marks the request and its duration stays out of averages.'],
        child: ['Subagent Execution Time', 'var(--lilla)',
            'Work delegated by a parent agent. A subagent can keep running after the parent replies.'],
        parallel1: ['1 active group', 'var(--dv-parallel-one)',
            'One independent group is working. It can include multiple subagents.'],
        parallel2: ['2 active groups', 'var(--dv-parallel-two)',
            'Two independent sessions were working at the same time. Each parent and its subagents count as one group.'],
        parallel3: ['3 active groups', 'var(--dv-parallel-three)',
            'Three independent sessions were working at the same time. Each parent and its subagents count as one group.'],
        parallel4: ['4+ active groups', 'var(--dodger-blue)',
            'Four or more independent sessions were working at once. Check the concurrency chart for the exact count.'],
        noInput: ['Execution without other inputs', 'var(--dark-gray)',
            'LAV saw no input from you in another session during this interval. You may have been reading or working outside LAV.'],
        withInput: ['Execution with other inputs', 'var(--dodger-blue)',
            'You sent at least one request, answer or interruption in another session while this agent worked. The bar covers the whole execution interval.'],
    };
    static series = {
        groups: ['Active groups', 'var(--dodger-blue)',
            'How many independent sessions are working at each moment. A parent and its running subagents count as one group.'],
        subagents: ['Active subagents', 'var(--lilla)',
            'How many individual subagents are working at each moment. A single group can have several.'],
        open: ['Open session spans', 'var(--deep-sky-blue)',
            'How many top-level sessions span this moment, from first to last activity. This includes pauses between requests.'],
        blocked: ['Blocked groups', 'var(--orange)',
            'How many parent agents are waiting for an explicit answer or permission. Their subagents may still be active.'],
    };
    static interventionLabels = { request: 'Request', approval: 'Approval', interrupt: 'Interrupt' };

    constructor(apiBase) {
        this.apiBase = apiBase;
        this.zone = Intl.DateTimeFormat().resolvedOptions().timeZone || 'UTC';
        this.expanded = new Set();
        this.visibleSeries = new Set(['groups']);
        this.elements = {};
        for (const element of document.querySelectorAll('#dayview [id]')) {
            this.elements[element.id.slice(2)] = element;
        }
        const ui = this.elements;
        ui.Prev.onclick = () => this.load(this.shiftDate(this.date, -1));
        ui.Next.onclick = () => this.load(this.shiftDate(this.date, 1));
        ui.Today.onclick = () => this.load(this.localDate());
        ui.Date.onchange = () => this.load(ui.Date.value || this.date);
        ui.Retry.onclick = () => this.load(this.date);
        try {
            const savedMode = localStorage.getItem('dvMode');
            if (Array.from(ui.Mode.options).some(option => option.value === savedMode)) ui.Mode.value = savedMode;
            const pause = localStorage.getItem('lav.day.longPauseMinutes');
            if (Array.from(ui.Pause.options).some(option => option.value === pause)) ui.Pause.value = pause;
        } catch { /* the view still works when storage is disabled */ }
        ui.Mode.onchange = () => {
            try { localStorage.setItem('dvMode', ui.Mode.value); } catch { /* optional preference */ }
            this.clearSelection();
            this.render();
        };
        ui.ShowSubagents.onchange = () => this.render();
        ui.Pause.onchange = () => {
            try { localStorage.setItem('lav.day.longPauseMinutes', ui.Pause.value); } catch { /* session only */ }
            this.clearSelection();
            this.renderLegend();
            this.renderCharts();
        };
        const privacyKey = 'lav.day.privacy';
        this.activityNames = new Map();
        this.subagentNames = new Map();
        try { ui.Privacy.checked = localStorage.getItem(privacyKey) !== 'off'; } catch { /* default on */ }
        const updatePrivacy = () => {
            // Discard any old titles, even while the tab is hidden or loading.
            this.clearSelection();
            ui.ChartHost.replaceChildren();
            this.renderCharts();
        };
        ui.Privacy.onchange = () => {
            updatePrivacy();
            try { localStorage.setItem(privacyKey, ui.Privacy.checked ? 'on' : 'off'); } catch { /* session only */ }
        };
        window.addEventListener('storage', event => {
            if (event.key !== privacyKey && event.key !== null) return;
            ui.Privacy.checked = event.newValue !== 'off';
            updatePrivacy();
        });
        ui.ZoomOut.onclick = () => this.zoom(2);
        ui.ZoomIn.onclick = () => this.zoom(.5);
        ui.ZoomReset.onclick = () => this.setRange(null);
        ui.ClearDetails.onclick = () => this.clearSelection(true);

        document.addEventListener('keydown', event => {
            if (event.key === 'Escape') this.hideTip();
        });
        document.addEventListener('pointerdown', event => {
            if (!this.tip?.parentElement.contains(event.target)) this.hideTip();
        });
        for (const [key, [label, color, explanation]] of Object.entries(DayView.series)) {
            const item = this.html('label');
            const input = this.html('input');
            input.type = 'checkbox';
            input.checked = this.visibleSeries.has(key);
            input.onchange = () => {
                if (input.checked) this.visibleSeries.add(key);
                else this.visibleSeries.delete(key);
                this.renderCharts();
            };
            const swatch = this.html('i', '', 'dv-swatch');
            swatch.style.background = color;
            item.append(input, swatch, document.createTextNode(label));
            ui.Series.append(this.explain(item, 'dv-series-' + key, explanation));
        }

        let resizeTimer;
        new ResizeObserver(() => {
            clearTimeout(resizeTimer);
            resizeTimer = setTimeout(() => {
                if (this.bundle && ui.ChartHost.clientWidth) this.renderCharts();
            }, 100);
        }).observe(ui.ChartHost);

        ui.ChartHost.onscroll = () => { ui.ConcHost.scrollLeft = ui.ChartHost.scrollLeft; };
        ui.ConcHost.onscroll = () => { ui.ChartHost.scrollLeft = ui.ConcHost.scrollLeft; };
    }

    localDate() {
        const d = new Date();
        return [d.getFullYear(), d.getMonth() + 1, d.getDate()]
            .map(value => String(value).padStart(2, '0')).join('-');
    }

    shiftDate(date, days) {
        const d = new Date(date + 'T12:00:00Z');
        d.setUTCDate(d.getUTCDate() + days);
        return d.toISOString().slice(0, 10);
    }

    open(filters) {
        this.filters = filters;
        this.load(this.date || this.shiftDate(this.localDate(), -1));
    }

    async load(date) {
        const ui = this.elements;
        this.request?.abort();
        const request = new AbortController();
        this.request = request;
        if (date !== this.date) {
            this.range = null;
            this.expanded.clear();
        }
        this.date = date;
        this.bundle = null;
        this.clearSelection();
        ui.Date.value = date;
        ui.Content.hidden = true;
        ui.Retry.hidden = true;
        ui.Status.hidden = false;
        ui.Status.textContent = 'Loading day activity…';
        const params = new URLSearchParams({ date, analysis: 'activity', tz: this.zone });
        for (const [key, value] of Object.entries(this.filters)) {
            if (value) params.set(key, value);
        }
        try {
            const response = await fetch(`${this.apiBase}/api/day?${params}`, {
                cache: 'no-store', signal: request.signal,
            });
            if (!response.ok) throw new Error(`HTTP ${response.status}`);
            const bundle = await response.json();
            if (request !== this.request) return;
            if (!bundle.analysis || !Array.isArray(bundle.rows)) {
                throw new Error('incomplete server response');
            }
            this.bundle = bundle;
            this.fullRange = [Date.parse(bundle.analysis.start), Date.parse(bundle.analysis.end)];
            if (!(this.fullRange[0] < this.fullRange[1])) throw new Error('invalid day boundaries');
            const options = { timeZone: bundle.analysis.tz, hour: '2-digit', minute: '2-digit', hourCycle: 'h23' };
            this.clock = new Intl.DateTimeFormat(undefined, options);
            this.detailClock = new Intl.DateTimeFormat(undefined, {
                ...options, second: '2-digit', timeZoneName: 'shortOffset',
            });
            this.rowsByKey = new Map(bundle.rows.map(row => [this.key(row), row]));
            this.points = (bundle.analysis.concurrency || []).map(point => ({ ...point, time: Date.parse(point.t) }));
            ui.Content.hidden = false;
            ui.Status.hidden = true;
            this.render();
        } catch (error) {
            if (request !== this.request || error.name === 'AbortError') return;
            this.bundle = null;
            ui.Content.hidden = true;
            ui.Status.hidden = false;
            ui.Status.textContent = `Day View couldn’t load (${error.message}).`;
            ui.Retry.hidden = false;
        }
    }

    html(tag, text = '', className = '') {
        const element = document.createElement(tag);
        element.textContent = text;
        if (className) element.className = className;
        return element;
    }

    svg(parent, tag, attributes = {}, text = '') {
        const element = document.createElementNS('http://www.w3.org/2000/svg', tag);
        for (const [key, value] of Object.entries(attributes)) element.setAttribute(key, value);
        if (text) element.textContent = text;
        parent.append(element);
        return element;
    }

    get classic() { return this.elements.Mode.value === 'classic'; }
    key(row, sessionId = row.session_id) { return JSON.stringify([row.project_id, sessionId]); }
    rowTitle(row) {
        if (!this.elements.Privacy.checked) return row.title || row.summary || row.display || 'Untitled session';
        const aliases = row.is_subagent ? this.subagentNames : this.activityNames;
        const key = this.key(row);
        if (!aliases.has(key)) aliases.set(key, aliases.size + 1);
        return (row.is_subagent ? 'Subagent ' : 'Activity ') + aliases.get(key);
    }
    time(value, detailed = false) {
        if (value == null) return '—';
        const date = new Date(value);
        return (detailed ? this.detailClock : this.clock).format(date);
    }

    duration(value, precise = false) {
        if (value == null || !Number.isFinite(value)) return '—';
        if (value === 0) return '0s';
        if (value < 1) return '<1s';
        const seconds = Math.round(value);
        const hours = Math.floor(seconds / 3600);
        const minutes = Math.floor(seconds % 3600 / 60);
        return hours ? `${hours}h ${minutes}m` + (precise ? ` ${seconds % 60}s` : '') : seconds >= 60
            ? `${minutes}m ${seconds % 60}s` : `${seconds}s`;
    }

    render() {
        if (!this.bundle) return;
        const ui = this.elements;
        const { rows, analysis, worktime } = this.bundle;
        const metrics = analysis.metrics;
        const showChildren = ui.ShowSubagents.checked;
        const visible = rows.filter(row => !row.is_subagent || showChildren
            || (!this.classic && this.expanded.has(this.key(row, row.parent_session_id))));
        this.visibleRows = this.classic ? visible.map(row => ({
            ...row, start: row.span_start ?? row.start, end: row.span_end ?? row.end,
        })) : visible;
        const legacy = [
            ['Sessions', visible.length,
                'Each visible row is one conversation. Expanding subagents adds their conversations to this count.'],
            ['Projects', new Set(visible.map(row => row.project_name)).size,
                'The number of distinct projects in the visible rows. Three conversations in one project count as one project.'],
            ['Messages', visible.reduce((count, row) => count + row.msg_count, 0).toLocaleString(),
                'All message records in the visible sessions, including tool results and automatic instructions. One request can generate many records.'],
            ['Active wall-clock', this.duration(worktime.active_wallclock_sec),
                'An estimate of time with conversation activity. LAV joins messages up to five minutes apart in each session and counts overlapping time once.'],
            ['Assistant wall-clock', this.duration(worktime.assistant_wallclock_sec),
                'A legacy estimate from each user-role message to the next assistant message. Each interval is capped at ten minutes. Overlaps count once.'],
        ];
        this.cards(ui.Cards, this.classic ? legacy : [
            ['Human inputs', metrics.human_inputs,
                'How many times you sent a request, answered a question, made an approval decision or interrupted an agent within these filters. Automatic tool results are excluded.'],
            ['Autonomy per input', this.duration(metrics.autonomy_sec),
                'Average agent work per human input. Two independent agents working for 10 minutes each contribute 20 minutes of work. With 2 inputs, that averages 10 minutes per input.\n\n' +
                (metrics.autonomy_inputs
                    ? this.autonomyFormula(metrics) + 'Only measurable turns started by a person on this day count, including work past midnight. Explicit waits and interruption markers are excluded.'
                    : 'No human-initiated turn starting on this day has a measurable duration yet.')],
            ['Agent wall-clock', this.duration(metrics.agent_wallclock_sec),
                'Elapsed time with at least one agent working. If two independent agents both work from 9:00 to 9:10, the clock records 10 minutes.'],
            ['Agent work', this.duration(metrics.agent_work_sec),
                'Total work across independent agent groups on this day. Two groups working from 9:00 to 9:10 contribute 20 minutes. Overlaps within a parent and its subagents count once. Automated runs are included.'],
            ['Parallelism', metrics.parallelism == null ? '—' : `${metrics.parallelism.toFixed(2)}×`,
                'Average number of agent groups working at once during active time. Two groups working together for 10 minutes contribute 20 minutes of work in 10 minutes, or 2×. A parent and its subagents form one group.'],
            ['Session switches', metrics.session_switches,
                'How often two consecutive inputs from the same person went to different conversations. Moving from A to B and back to A counts as two switches. Filters count switches into visible sessions.'],
        ]);
        if (!this.classic) this.cards(ui.LegacyCards, legacy);
        ui.Legacy.hidden = this.classic;
        ui.Series.hidden = this.classic;
        ui.PauseControl.hidden = this.classic;
        const { estimated, unknown } = analysis.coverage;
        ui.Meta.textContent = `${analysis.tz.replaceAll('_', ' ')} · ${visible.length} of ${rows.length} sessions shown`
            + (this.classic ? '' : ` · ${estimated} estimated turns · ${unknown} unresolved`);
        const hints = {
            activity: 'Select a marker or interval for details. Drag across the chart to zoom.',
            waiting: 'Response intervals end at your next request. Orange marks an explicit wait for your input.',
            parallelism: 'Highlights execution while multiple session groups are active.',
            classic: 'Session spans and overlap use legacy message-based statistics.',
        };
        ui.Hint.textContent = hints[ui.Mode.value];
        this.renderDayTotals(metrics);
        this.renderCoverage(analysis);
        this.renderLegend();
        this.renderCharts();
    }

    autonomyFormula(metrics) {
        const inputs = metrics.autonomy_inputs;
        const label = inputs === 1 ? 'input' : 'inputs';
        if (metrics.autonomy_work_sec == null) return `Based on ${inputs} eligible ${label}. `;
        return `${this.duration(metrics.autonomy_work_sec)} of eligible work ÷ ${inputs} ${label} ≈ ${this.duration(metrics.autonomy_sec)} per input.\n\n`;
    }

    infoButton(label, id, explanation) {
        const info = this.html('button', 'i', 'dv-info');
        info.type = 'button';
        info.setAttribute('aria-label', 'About ' + label);
        return this.explain(info, id, explanation);
    }

    cards(host, values) {
        host.replaceChildren(...values.map(([label, value, explanation], index) => {
            const card = this.html('dl', '', 'stat-card dv-card');
            const heading = this.html('dt', label, 'label');
            heading.append(this.infoButton(label, host.id + '-info-' + index, explanation));
            card.append(heading, this.html('dd', String(value ?? '—'), 'number'));
            return card;
        }));
    }

    definitions(values, idPrefix = 'dv-detail') {
        const list = this.html('dl', '', 'dv-definitions');
        for (const [label, value, explanation] of values) {
            const item = this.html('div');
            const heading = this.html('dt', label);
            if (explanation) heading.append(this.infoButton(label, idPrefix + '-' + list.childElementCount, explanation));
            item.append(heading, this.html('dd', String(value ?? '—')));
            list.append(item);
        }
        return list;
    }

    renderDayTotals(metrics) {
        const host = this.elements.DayTotals;
        const duration = seconds => this.duration(seconds, true);
        host.replaceChildren(this.definitions([
            ['Agent Waiting for User', metrics.wait_episodes === 0 ? 'None logged' : duration(metrics.agent_waiting_for_user_sec),
                'Time today when at least one parent agent was blocked on a question or approval. Two agents waiting through the same ten minutes count as ten minutes. Yellow response gaps are excluded.'],
            ['Wait episodes', metrics.wait_episodes,
                'Continuous waits per parent agent during the selected day. If two agents wait at once, each contributes one episode. Only waits with timing evidence count.'],
            ['Work during waits', duration(metrics.work_during_wait_sec),
                'Part of the waiting time when at least one agent was still working. This can include a subagent of the waiting parent. Overlaps count once.'],
            ['Parallel execution', duration(metrics.parallel_execution_sec),
                'Time with at least two independent groups working simultaneously. A parent and its subagents form one group. All four figures use the full selected day, even when zoomed in.'],
        ], 'dv-total'));
    }

    renderCoverage({ coverage, metrics }) {
        this.elements.CoverageBody.replaceChildren(
            this.definitions([
                ['Recorded turns', coverage.recorded],
                ['Estimated turns', coverage.estimated],
                ['Unknown turns', coverage.unknown],
            ]),
            this.definitions([
                ['Human inputs', 'Requests, approvals and interruptions for the selected filters.'],
                ['Autonomy per input', 'Agent work for measurable turns started by a person on the selected day, divided by the inputs for those turns.'],
                ['Agent wall-clock', 'Elapsed execution time, counting overlapping work once.'],
                ['Agent work', 'Sum of execution time across independent groups, including simultaneous work.'],
                ['Parallelism', 'Agent work divided by agent wall-clock.'],
                ['Session switches', 'Consecutive human inputs that switch sessions.'],
                ['Open session spans', 'Sessions between the first and last observed activity.'],
                ['Waiting', 'An input elsewhere is a point in time. A gap does not establish that a person was idle.'],
                ['Legacy time', 'Active time joins message gaps up to 5 minutes. Assistant time runs to the next assistant message, capped at 10 minutes per request.'],
            ]),
            this.definitions([
                ['Project switches', metrics.project_switches],
                ['Inputs used for autonomy', metrics.autonomy_inputs],
                ['Execution with input elsewhere', this.duration(metrics.execution_with_other_input_sec)],
                ['Remaining execution time', this.duration(metrics.execution_without_other_input_sec)],
                ['Interruptions', metrics.interruptions],
                ['Completions', metrics.completions],
                ...(metrics.autonomy_work_sec == null ? [] : [['Work used for autonomy', this.duration(metrics.autonomy_work_sec)]]),
                ['Subagent work', this.duration(metrics.subagent_work_sec)],
                ...Object.entries(metrics.concurrency_seconds || {}).map(([count, seconds]) =>
                    [`${count} active ${count === '1' ? 'group' : 'groups'}`, this.duration(seconds)]),
            ]),
        );
    }

    hideTip() {
        if (this.tip) this.tip.hidden = true;
        this.tip = null;
    }

    explain(control, id, explanation) {
        const wrapper = this.html('span', '', 'dv-help-item');
        const tip = this.html('span', explanation, 'dv-explanation');
        tip.id = id;
        tip.hidden = true;
        tip.setAttribute('role', 'tooltip');
        const target = control.querySelector('input') || control;
        target.setAttribute('aria-describedby', id);
        wrapper.append(control, tip);
        const show = () => {
            this.hideTip();
            this.tip = tip;
            tip.hidden = false;
            const rect = wrapper.getBoundingClientRect();
            const edge = document.documentElement.clientWidth - tip.offsetWidth - 10;
            const left = Math.max(10, Math.min(edge, rect.left + (rect.width - tip.offsetWidth) / 2));
            tip.style.left = (left - rect.left) + 'px';
            tip.classList.toggle('dv-below', rect.top < tip.offsetHeight + 10);
        };
        wrapper.onpointerenter = event => { if (event.pointerType === 'mouse') show(); };
        wrapper.onpointerleave = event => {
            if (event.pointerType === 'mouse' && this.tip === tip) this.hideTip();
        };
        target.onfocus = show;
        target.onclick = show;
        target.onblur = () => { if (this.tip === tip) this.hideTip(); };
        return wrapper;
    }

    returnStyle(segment) {
        const minutes = Number(this.elements.Pause.value);
        if (!minutes) return 'return';
        // Use the entire interval even when midnight or zoom cuts the visible bar.
        if (segment.return_sec >= minutes * 60) return 'deferred';
        return segment.other_inputs > 0 ? 'elsewhere' : 'return';
    }

    renderLegend() {
        this.hideTip();
        const host = this.elements.Legend;
        const entries = this.classic ? [
            ['Session span', 'var(--deep-sky-blue)', 'From the first to the last message of the day in this session, including breaks. The color identifies the project.'],
            ['Subagent', 'var(--lilla)', 'A session started by another agent. Its bar covers the time between its first and last messages, including pauses.'],
        ] : [
            ...Object.entries(DayView.states)
                .filter(([key]) => !['deferred', 'elsewhere'].includes(key) || this.elements.Pause.value !== '0')
                .filter(([key]) => !key.startsWith('parallel') || this.elements.Mode.value === 'parallelism')
                .filter(([key]) => !['noInput', 'withInput'].includes(key) || this.elements.Mode.value === 'waiting')
                .filter(([key]) => key !== 'execution' || this.elements.Mode.value === 'activity')
                .map(([key, value]) => key === 'deferred'
                    ? [`Long pause ≥ ${this.elements.Pause.value} min`, null, value[2]] : value),
            ['Estimated', 'repeating-linear-gradient(135deg,var(--dim-gray) 0 2px,var(--light-gray) 2px 4px)',
                'Diagonal stripes mean LAV inferred timing from messages or related subagent activity. The exact start or end may differ.'],
            ['Recorded', 'var(--dim-gray)', 'A solid bar means the log supplied the start and end of the turn. The bar color shows the activity.'],
            ['In filter', 'var(--dv-human)', 'A human input in a session matching your filters. A numbered badge groups nearby inputs. Select it to see each one.', '◆'],
            ['Outside filter', 'var(--dv-human)', 'The same person interacted with a session outside the selected project, host or source. Its details stay hidden until you widen the filters.', '◇'],
            ['Completion', 'var(--black)', 'The turn ended here, including any associated subagents. The marker gives the end time, regardless of the quality of the result.', '▪'],
            ['Interruption', 'var(--red)', 'The log reports that the turn stopped before normal completion. Open the interaction to check what happened.', '×'],
        ];
        host.replaceChildren(...entries.map(([label, color, explanation, symbol], index) => {
            const item = this.html('button', '', 'dv-legend-label');
            item.type = 'button';
            const swatch = this.html('i', symbol, symbol ? 'dv-symbol' : 'dv-swatch');
            swatch.setAttribute('aria-hidden', 'true');
            if (color) swatch.style[symbol ? 'color' : 'background'] = color;
            else swatch.classList.add('dv-long-pause');
            item.append(swatch);
            item.append(document.createTextNode(label));
            return this.explain(item, 'dv-legend-' + index, explanation);
        }));
    }

    zoom(factor) {
        if (!this.bundle) return;
        const [start, end] = this.range || this.fullRange;
        const center = this.cursorTime >= start && this.cursorTime <= end ? this.cursorTime : (start + end) / 2;
        const width = Math.min(this.fullRange[1] - this.fullRange[0], Math.max(60_000, (end - start) * factor));
        this.setRange([center - width / 2, center + width / 2]);
    }

    setRange(range) {
        if (range) {
            const [dayStart, dayEnd] = this.fullRange;
            const width = Math.min(dayEnd - dayStart, range[1] - range[0]);
            const start = Math.min(Math.max(range[0], dayStart), dayEnd - width);
            this.range = width >= dayEnd - dayStart ? null : [start, start + width];
        } else {
            this.range = null;
        }
        this.renderCharts();
    }

    layout() {
        const width = Math.max(670, this.elements.ChartHost.clientWidth);
        const [start, end] = this.range || this.fullRange;
        const left = Math.min(252, Math.max(168, Math.round(width * .21)));
        const right = width - 18;
        return {
            width, left, right, start, end,
            x: time => left + (time - start) * (right - left) / (end - start),
            date: x => start + (x - left) * (end - start) / (right - left),
        };
    }

    renderCharts() {
        if (!this.bundle || !this.elements.ChartHost.clientWidth) return;
        const ui = this.elements;
        const layout = this.layout();
        const span = layout.end - layout.start;
        ui.ZoomIn.disabled = span <= 60_000;
        ui.ZoomOut.disabled = ui.ZoomReset.disabled = !this.range;
        this.cursors = [];
        this.renderTimeline(layout);
        this.renderConcurrency(layout);
        this.updateCursor(this.cursorTime, layout);
    }

    chart(host, layout, height, label) {
        const scroll = host.scrollLeft;
        host.replaceChildren();
        const svg = this.svg(host, 'svg', {
            width: layout.width, height, viewBox: `0 0 ${layout.width} ${height}`,
            role: 'group', 'aria-label': label,
        });
        host.scrollLeft = scroll;
        return svg;
    }

    axes(svg, layout, bottom) {
        const { start, end, left, right, x } = layout;
        const axis = this.svg(svg, 'g', { class: 'dv-axis', 'aria-hidden': 'true' });
        const minStep = (end - start) / Math.max(1, Math.floor((right - left) / 65));
        const minutes = [1, 2, 5, 10, 15, 20, 30, 60, 120, 180, 240, 360].find(m => m * 60_000 >= minStep) || 720;
        const step = minutes * 60_000;
        // Anchor to the local day start so half-hour timezones have local round ticks.
        const origin = this.fullRange[0];
        const ticks = [];
        for (let t = origin + Math.ceil((start - origin) / step) * step; t <= end; t += step) {
            ticks.push([t, this.time(t)]);
        }
        const repeated = new Set();
        const seen = new Set();
        for (const [, label] of ticks) {
            if (seen.has(label)) repeated.add(label);
            seen.add(label);
        }
        // A 23/25-hour day is rendered on a continuous elapsed-time scale.
        const dstDay = this.fullRange[1] - origin !== 86_400_000;
        for (const [t, label] of ticks) {
            const cx = x(t);
            const edge = cx - left < 35 ? 'start' : right - cx < 35 ? 'end' : 'middle';
            this.svg(axis, 'line', { x1: cx, x2: cx, y1: 20, y2: bottom });
            const offset = dstDay
                ? this.detailClock.formatToParts(t).find(part => part.type === 'timeZoneName')?.value : '';
            this.svg(axis, 'text', { x: cx, y: 13, 'text-anchor': edge },
                offset && (repeated.has(label) || end - start < 14_400_000) ? `${label} ${offset}` : label);
        }
    }

    plot(svg, layout, bottom, id) {
        const defs = this.svg(svg, 'defs');
        const clip = this.svg(defs, 'clipPath', { id });
        this.svg(clip, 'rect', { x: layout.left, y: 19, width: layout.right - layout.left, height: bottom - 19 });
        if (id === 'dv-timeline-clip') {
            const pattern = this.svg(defs, 'pattern', {
                id: 'dv-estimated', patternUnits: 'userSpaceOnUse', width: 5, height: 5, patternTransform: 'rotate(35)',
            });
            this.svg(pattern, 'rect', { width: 1.5, height: 5, fill: 'var(--white)', opacity: .55 });
        }
        return this.svg(svg, 'g', { 'clip-path': `url(#${id})` });
    }

    projectGroups() {
        const projects = new Map();
        const children = new Map();
        for (const row of this.bundle.rows) {
            if (!row.parent_session_id) continue;
            const key = this.key(row, row.parent_session_id);
            if (!children.has(key)) children.set(key, []);
            children.get(key).push(row);
        }
        const visible = new Set(this.visibleRows.map(row => this.key(row)));
        for (const row of this.visibleRows) {
            const name = row.project_name || 'Unknown project';
            if (!projects.has(name)) {
                projects.set(name, { name, rows: [], color: DayView.palette[projects.size % DayView.palette.length] });
            }
            projects.get(name).rows.push(row);
        }
        for (const project of projects.values()) {
            const ordered = [];
            const seen = new Set();
            const sorted = project.rows.sort((a, b) => Date.parse(a.start) - Date.parse(b.start));
            const add = row => {
                const key = this.key(row);
                if (seen.has(key)) return;
                seen.add(key);
                ordered.push({ row, children: children.get(key) || [] });
                for (const child of children.get(key) || []) {
                    if (visible.has(this.key(child))) add(child);
                }
            };
            for (const row of sorted) {
                if (!row.parent_session_id || !visible.has(this.key(row, row.parent_session_id))) add(row);
            }
            for (const row of sorted) add(row);
            project.rows = ordered;
        }
        return [...projects.values()];
    }

    renderTimeline(layout) {
        const host = this.elements.ChartHost;
        const projects = this.projectGroups();
        const inputs = this.classic ? [] : this.bundle.analysis.interventions || [];
        if (!projects.length && !inputs.length) {
            host.replaceChildren(this.html('p', 'No sessions on this date for these filters.', 'dv-empty'));
            return;
        }
        const step = 28;
        const lane = this.classic ? 27 : 60;
        const bottom = lane + projects.reduce((total, project) => total + step * (project.rows.length + 1), 0);
        const chart = this.chart(host, layout, bottom + 7, 'Session timeline');
        this.axes(chart, layout, bottom);
        const backgrounds = this.svg(chart, 'g', { 'aria-hidden': 'true', 'pointer-events': 'none' });
        const plot = this.plot(chart, layout, bottom, 'dv-timeline-clip');
        if (!this.classic) this.renderInputs(chart, plot, layout, inputs);

        let top = lane;
        for (const project of projects) {
            this.svg(backgrounds, 'rect', { x: 0, y: top, width: layout.width, height: step - 1,
                rx: 4, fill: project.color, opacity: .10 });
            this.svg(backgrounds, 'rect', { x: 0, y: top + 2, width: 5, height: step - 5, rx: 1.5, fill: project.color });
            const params = new URLSearchParams({ project: project.name });
            this.timelineLabel(chart, layout, 13, top, project.name, 'dv-project', params);
            const count = project.rows.length;
            this.svg(chart, 'text', { x: layout.right, y: top + 18, 'text-anchor': 'end',
                class: 'dv-count' }, `${count} ${count === 1 ? 'session' : 'sessions'}`);
            top += step;
            for (const entry of project.rows) {
                this.renderRow(chart, plot, layout, entry, project.color, top);
                top += step;
            }
        }
        this.wirePlot(chart, layout, bottom);
    }

    timelineLabel(chart, layout, left, top, title, className, params) {
        const name = String(title).trim().replace(/\s+/g, ' ');
        const group = this.svg(chart, 'g', { class: 'dv-timeline-label' });
        const arrowX = layout.left - 29;
        // Keep hover continuous from the title to the separate arrow link.
        this.svg(group, 'rect', { x: left, y: top + 1, width: arrowX - left, height: 25, fill: 'transparent' });
        const label = this.svg(group, 'text', { x: left, y: top + 18, class: className });
        // Measure with the same font as the SVG, without forcing a layout per character.
        if (!this.measure) this.measure = document.createElement('canvas').getContext('2d');
        const style = getComputedStyle(label);
        this.measure.font = `${style.fontWeight} ${style.fontSize} ${style.fontFamily}`;
        const chars = Array.from(name).slice(0, 100);
        let low = 0, high = chars.length;
        while (low < high) {
            const mid = Math.ceil((low + high) / 2);
            if (this.measure.measureText(chars.slice(0, mid).join('') + '…').width <= arrowX - left - 3) low = mid;
            else high = mid - 1;
        }
        const short = chars.slice(0, low).join('');
        label.textContent = short === name ? name : short + '…';
        if (short !== name) this.svg(label, 'title', {}, name);

        const caption = `Open ${name} in Interactions in a new tab`;
        const link = this.svg(group, 'a', {
            href: `/interactions.html?${params}`, target: '_blank', rel: 'noopener',
            class: 'dv-timeline-link', 'aria-label': caption,
        });
        this.svg(link, 'title', {}, caption);
        this.svg(link, 'rect', { x: arrowX, y: top + 1, width: 24, height: 25, rx: 5, fill: 'transparent' });
        const icon = this.svg(link, 'g', { class: 'dv-launch', transform: `translate(${arrowX + 4} ${top + 6})` });
        this.svg(icon, 'path', { d: 'M 3 13 L 13 3 M 4 3 H 13 V 12', fill: 'none',
            stroke: 'currentColor', 'stroke-width': 1.8, 'stroke-linecap': 'round', 'stroke-linejoin': 'round' });
    }

    renderRow(chart, plot, layout, { row, children }, projectColor, y) {
        const isChild = row.is_subagent;
        const expandable = children.length && !this.classic && !this.elements.ShowSubagents.checked;
        const expanded = this.expanded.has(this.key(row));
        const title = this.rowTitle(row);
        if (expandable) {
            const label = this.svg(chart, 'g', { class: 'dv-expand' });
            this.svg(label, 'rect', { x: 0, y, width: 22, height: 26, fill: 'transparent' });
            this.svg(label, 'text', { x: 6, y: y + 18 }, expanded ? '▾' : '▸');
            const toggle = () => {
                const key = this.key(row);
                if (expanded) this.expanded.delete(key);
                else this.expanded.add(key);
                this.render();
                Array.from(this.elements.ChartHost.querySelectorAll('[data-disclosure]'))
                    .find(element => element.dataset.disclosure === key)?.focus();
            };
            label.setAttribute('aria-expanded', expanded);
            label.dataset.disclosure = this.key(row);
            this.action(label, `${expanded ? 'Hide' : 'Show'} subagents for ${title}`, toggle);
        } else if (isChild) {
            this.svg(chart, 'text', { x: 14, y: y + 18, class: 'dv-row-title' }, '↳');
        }
        this.timelineLabel(chart, layout, isChild ? 32 : 24, y, title, 'dv-row-title',
            new URLSearchParams({ session: row.session_id, project_id: row.project_id }));
        const color = isChild ? DayView.states.child[1] : projectColor;
        const start = Date.parse(row.start);
        const end = Date.parse(row.end);
        if (end >= layout.start && start <= layout.end) {
            const background = this.bar(plot, layout, start, end, y + 4, 17, color, this.classic ? .88 : .20);
            if (isChild) background.setAttribute('stroke-dasharray', '3 2');
            if (this.classic || !row.segments?.length) {
                const key = `row-${this.key(row)}`;
                this.action(background, title, () => this.showRow(row, key), key);
            }
        }
        if (this.classic) return;
        const terminals = new Map();
        for (const [index, segment] of (row.segments || []).entries()) {
            this.renderSegment(plot, layout, row, segment, y, `segment-${this.key(row)}-${index}`);
            if (segment.terminal_kind) {
                const turn = JSON.stringify([segment.turn_start, segment.message_id]);
                terminals.set(turn, segment);
            }
        }
        for (const [turn, segment] of terminals) {
            this.renderTerminal(plot, layout, row, segment, y, `terminal-${this.key(row)}-${turn}`);
        }
    }

    bar(plot, layout, start, end, y, height, fill, opacity = 1) {
        const x = layout.x(Math.max(layout.start, start));
        const right = layout.x(Math.min(layout.end, end));
        return this.svg(plot, 'rect', { x, y, width: Math.max(2, right - x), height, rx: 3, fill, opacity });
    }

    renderSegment(plot, layout, row, segment, y, key) {
        const from = Date.parse(segment.start);
        const to = Date.parse(segment.end);
        if (!Number.isFinite(from) || !Number.isFinite(to) || to < from || from >= layout.end || to < layout.start) return;
        if (to === layout.start && from < layout.start) return;
        const start = Math.max(layout.start, from);
        const end = Math.min(layout.end, to);
        const mode = this.elements.Mode.value;
        const state = Object.hasOwn(DayView.states, segment.state) ? segment.state : 'unknown';
        if (state === 'return' && (row.is_subagent || segment.human_return === false)) return;
        const base = state === 'return' ? this.returnStyle(segment)
            : row.is_subagent && state === 'execution' ? 'child' : state;
        const execution = state === 'execution';
        const parallel = mode === 'parallelism' && execution;
        const pieces = parallel ? this.parallelPieces(start, end) : [{ start, end, groups: 0 }];
        const group = this.svg(plot, 'g');
        if (execution) {
            group.dataset.executionStart = from;
            group.dataset.executionEnd = to;
        }
        if (to === from) {
            const color = DayView.states[base][1];
            const cx = Math.max(layout.left + 5, layout.x(start));
            this.svg(group, 'circle', { cx, cy: y + 12, r: 4, stroke: color,
                'stroke-width': 1.5, fill: state === 'unknown' ? 'var(--white)' : color });
        }
        for (const piece of start < end ? pieces : []) {
            if (base === 'deferred') {
                // Preserve a touch target around the thin connector.
                this.bar(group, layout, piece.start, piece.end, y + 17, 10, 'transparent', 1);
                this.svg(group, 'line', {
                    x1: layout.x(piece.start), x2: layout.x(piece.end), y1: y + 20, y2: y + 20,
                    stroke: DayView.states.deferred[1], 'stroke-width': 1.5, 'stroke-dasharray': '5 4',
                });
                continue;
            }
            const parallelState = `parallel${Math.max(1, Math.min(4, piece.groups))}`;
            let paint = parallel && base !== 'child' ? parallelState : base;
            if (mode === 'waiting' && execution && base !== 'child') {
                paint = segment.other_inputs > 0 ? 'withInput' : 'noInput';
            }
            const fade = mode === 'waiting' && base === 'child' && !segment.other_inputs ? .48 : 1;
            // Keep the return band visible even while a trailing child is still executing.
            const barY = state === 'return' ? y + 17 : y + 6;
            const height = state === 'return' ? 5 : 11;
            const bar = this.bar(group, layout, piece.start, piece.end, barY, height, DayView.states[paint][1], fade);
            if (state === 'blocked') {
                bar.setAttribute('stroke', 'var(--black)');
                bar.setAttribute('stroke-dasharray', '2 2');
            }
            if (parallel && piece.groups > 1 && base === 'child') {
                bar.setAttribute('stroke', DayView.states[parallelState][1]);
                bar.setAttribute('stroke-width', 2);
            }
            if (segment.confidence === 'estimated') {
                const stripes = this.bar(group, layout, piece.start, piece.end, barY, height, 'url(#dv-estimated)', fade);
                stripes.setAttribute('pointer-events', 'none');
            }
        }
        this.action(group, `${DayView.states[base][0]} · ${segment.confidence} · ${this.rowTitle(row)}`,
            () => this.showSegment(row, segment, base, key), key);
    }

    renderTerminal(plot, layout, row, segment, y, key) {
        const time = Date.parse(segment.terminal_at || segment.completion);
        if (!Number.isFinite(time) || time < layout.start || time >= layout.end) return;
        const x = Math.max(layout.left + 5, Math.min(layout.right - 5, layout.x(time)));
        const interrupted = segment.terminal_kind === 'interrupted';
        const title = interrupted ? 'Interruption' : 'Completion';
        const color = interrupted ? 'var(--red)' : 'var(--black)';
        const marker = this.svg(plot, 'g');
        this.svg(marker, 'rect', { x: x - 5, y, width: 10, height: 10, fill: 'transparent' });
        if (interrupted) {
            this.svg(marker, 'circle', { cx: x, cy: y + 6, r: 5, fill: 'var(--white)' });
            this.svg(marker, 'path', {
                d: `M ${x - 2.5} ${y + 4.5} l 5 5 m -5 0 l 5 -5`, stroke: color, 'stroke-width': 1.5,
            });
        } else {
            this.svg(marker, 'rect', { x: x - 2.5, y: y + 1, width: 5, height: 5, rx: 1, fill: color, stroke: 'var(--white)', 'stroke-width': 1 });
        }
        this.action(marker, `${title} · ${this.rowTitle(row)}`, () => {
            this.showDetails(key, title, this.rowTitle(row), [
                ['Project', row.project_name, 'The project containing this session.'],
                ['Time', this.time(time, true), 'When this turn ended or was interrupted, in the selected time zone.'],
            ], this.interactionLink(row, segment.message_id));
        }, key);
    }

    parallelPieces(start, end) {
        const merged = [];
        for (const interval of this.intervals(start, end, this.points)) {
            const groups = Math.min(interval.groups || 0, 4);
            const previous = merged.at(-1);
            if (previous?.groups === groups) previous.end = interval.end;
            else merged.push({ start: interval.start, end: interval.end, groups });
        }
        return merged;
    }

    renderInputs(chart, plot, layout, interventions) {
        this.svg(chart, 'text', { x: 11, y: 40, class: 'dv-project dv-human' }, 'Human activity');
        this.svg(plot, 'line', { x1: layout.left, x2: layout.right, y1: 36, y2: 36, stroke: 'var(--dv-grid)' });
        const clusters = [];
        for (const [index, input] of interventions.entries()) {
            const time = Date.parse(input.time);
            if (time < layout.start || time >= layout.end) continue;
            const x = layout.x(time);
            const previous = clusters.at(-1);
            if (previous && x - previous.x <= 25) previous.entries.push({ input, index });
            else clusters.push({ x, entries: [{ input, index }] });
        }
        for (const { x, entries } of clusters) {
            const long = entries.length > 1;
            const external = entries.every(({ input }) => input.external);
            const cx = Math.max(layout.left + 11, Math.min(layout.right - 11, x));
            const marker = this.svg(plot, 'g');
            if (long) {
                const mixed = !external && entries.some(({ input }) => input.external);
                this.svg(marker, 'rect', { x: cx - 10, y: 28, width: 20, height: 16, rx: 7,
                    fill: external ? 'var(--white)' : 'var(--dv-human)', stroke: 'var(--dv-human)', 'stroke-dasharray': mixed ? '3 2' : 'none' });
                this.svg(marker, 'text', { x: cx, y: 39, 'text-anchor': 'middle', 'font-size': 9,
                    'font-weight': 700, fill: external ? 'var(--dv-human)' : 'var(--white)', 'pointer-events': 'none' },
                    entries.length > 99 ? '99+' : String(entries.length));
                const key = `input-${entries[0].index}`;
                this.action(marker, `${entries.length} human interventions`, () => this.showCluster(entries, key), key);
            } else {
                const { input, index } = entries[0];
                const key = `input-${index}`;
                const symbol = input.kind === 'interrupt' ? `M ${cx-5} 31 l 10 10 m -10 0 l 10 -10`
                    : input.kind === 'approval' ? `M ${cx-5} 31 h 10 v 10 h -10 Z`
                    : `M ${cx} 30 l 6 6 -6 6 -6 -6 Z`;
                this.svg(marker, 'path', { d: symbol,
                    fill: external ? 'var(--white)' : 'var(--dv-human)', stroke: 'var(--dv-human)', 'stroke-width': 1.5 });
                this.action(marker, this.inputTitle(input), () => this.showInput(input, key), key);
            }
        }
    }

    intervals(start, end, points) {
        let low = 0;
        let high = points.length;
        while (low < high) {
            const middle = Math.floor((low + high) / 2);
            if (points[middle].time <= start) low = middle + 1;
            else high = middle;
        }
        const intervals = [];
        let time = start;
        let active = points[low - 1] || {};
        for (let i = low; i < points.length && points[i].time < end; i++) {
            intervals.push({ ...active, start: time, end: points[i].time });
            active = points[i];
            time = active.time;
        }
        intervals.push({ ...active, start: time, end });
        return intervals;
    }

    classicPoints() {
        const events = new Map();
        for (const row of this.visibleRows) {
            const start = Date.parse(row.start);
            const end = Date.parse(row.end);
            if (!(start < end)) continue;
            events.set(start, (events.get(start) || 0) + 1);
            events.set(end, (events.get(end) || 0) - 1);
        }
        let current = 0;
        return [...events].sort((a, b) => a[0] - b[0]).map(([time, change]) => {
            current += change;
            return { time, groups: current };
        });
    }

    renderConcurrency(layout) {
        const host = this.elements.ConcHost;
        const points = this.classic ? this.classicPoints() : this.points;
        const keys = this.classic ? ['groups'] : Object.keys(DayView.series).filter(key => this.visibleSeries.has(key));
        const maxPoint = points.reduce((peak, point) => point.groups > (peak?.groups ?? 0) ? point : peak, null);
        const metrics = this.bundle.analysis.metrics;
        const peak = this.classic ? maxPoint?.groups ?? 0 : metrics.peak;
        const peakAt = this.classic ? maxPoint?.time : metrics.peak_at;
        this.elements.PeakPill.textContent = peak > 0
            ? `Day peak ${peak} ${this.classic ? 'sessions' : 'groups'} · ${this.time(peakAt, true)}`
            : `No ${this.classic ? 'session spans' : 'active groups'} recorded`;
        if (!keys.length) {
            host.replaceChildren(this.html('p', 'Select a concurrency series to display it.', 'dv-empty'));
            return;
        }
        if (!points.some(point => keys.some(key => point[key] > 0))) {
            host.replaceChildren(this.html('p', 'No intervals for the selected concurrency series.', 'dv-empty'));
            return;
        }

        const plotTop = 24;
        const bottom = 117;
        const chart = this.chart(host, layout, bottom + 5, 'Concurrent groups, subagents, open turns and blocks');
        this.axes(chart, layout, bottom);
        const plot = this.plot(chart, layout, bottom, 'dv-concurrency-clip');
        const intervals = this.intervals(layout.start, layout.end, points);
        const maximum = intervals.reduce((max, point) => Math.max(max, ...keys.map(key => point[key] || 0)), 1);
        const tick = Math.max(1, Math.ceil(maximum / 4));
        const ceiling = Math.ceil(maximum / tick) * tick;
        const y = count => bottom - count * (bottom - plotTop) / ceiling;
        const axis = this.svg(chart, 'g', { class: 'dv-axis', 'aria-hidden': 'true' });
        for (let count = 0; count <= ceiling; count += tick) {
            this.svg(plot, 'line', { x1: layout.left, x2: layout.right, y1: y(count), y2: y(count), stroke: 'var(--dv-grid)' });
            this.svg(axis, 'text', { x: layout.left - 10, y: y(count), 'dominant-baseline': 'middle',
                'text-anchor': 'end' }, String(count));
        }
        for (const key of keys) {
            const color = this.classic ? 'var(--yellow)' : DayView.series[key][1];
            let line = `M ${layout.left} ${y(intervals[0][key] || 0)}`;
            for (const step of intervals) line += ` V ${y(step[key] || 0)} H ${layout.x(step.end)}`;
            if (this.classic || key === 'groups') {
                this.svg(plot, 'path', { d: `${line} V ${bottom} H ${layout.left} Z`, fill: color, opacity: .09 });
            }
            this.svg(plot, 'path', { d: line, fill: 'none', stroke: color, 'stroke-width': 1.8 });
        }
        this.wirePlot(chart, layout, bottom);
    }

    action(element, label, handler, key) {
        element.classList.add('dv-interactive');
        element.setAttribute('role', 'button');
        element.setAttribute('tabindex', '0');
        element.setAttribute('aria-label', label);
        this.svg(element, 'title', {}, label);
        if (key) {
            element.dataset.selection = key;
            element.setAttribute('aria-pressed', String(this.selectionKey === key));
            element.classList.toggle('dv-selected', this.selectionKey === key);
        }
        element.onclick = handler;
        element.onkeydown = event => {
            if (event.key === 'Enter' || event.key === ' ') {
                event.preventDefault();
                handler();
            }
        };
    }

    interactionLink(row, messageId) {
        if (row?.session_id == null || row.project_id == null) return null;
        const params = new URLSearchParams({ session: row.session_id, project_id: row.project_id });
        if (messageId != null) params.set('message_id', messageId);
        const link = this.html('a', 'Open interaction');
        link.href = `/interactions.html?${params}`;
        return link;
    }

    showDetails(key, title, caption, values, link, note) {
        const ui = this.elements;
        this.hideTip();
        if (!key.startsWith('segment-') && !key.startsWith('input-')) this.highlightRange = null;
        this.selectionKey = key;
        ui.DetailsBody.replaceChildren(this.html('h4', title), this.html('p', caption));
        if (note) ui.DetailsBody.append(this.html('p', note, 'dv-evidence'));
        if (values.length) ui.DetailsBody.append(this.definitions(values));
        if (link) ui.DetailsBody.append(link);
        ui.Details.hidden = false;
        this.updateSelection();
        ui.Details.scrollIntoView({ block: 'nearest', inline: 'nearest' });
    }

    updateSelection() {
        for (const element of this.elements.ChartHost.querySelectorAll('[data-selection]')) {
            const selected = element.dataset.selection === this.selectionKey;
            element.setAttribute('aria-pressed', String(selected));
            element.classList.toggle('dv-selected', selected);
            const { executionStart, executionEnd } = element.dataset;
            const overlaps = this.highlightRange && +executionStart < this.highlightRange[1]
                && +executionEnd > this.highlightRange[0];
            element.classList.toggle('dv-overlap', Boolean(overlaps));
        }
    }

    clearSelection(restoreFocus = false) {
        if (restoreFocus) {
            const selected = this.elements.ChartHost.querySelector('.dv-selected');
            (selected || this.elements.Mode).focus();
        }
        this.selectionKey = null;
        this.highlightRange = null;
        this.elements.Details.hidden = true;
        this.elements.DetailsBody.replaceChildren();
        this.updateSelection();
    }

    showRow(row, key) {
        this.showDetails(key, this.rowTitle(row), `${row.project_name} · ${row.source}`, [
            ['Start', this.time(row.start, true), 'First activity shown for this session on the selected day.'],
            ['End', this.time(row.end, true), 'Last activity shown on the selected day. The span can include long breaks.'],
            ['Messages', row.msg_count, 'Message records from this session on this day, including tool results and automatic instructions.'],
        ], this.interactionLink(row));
    }

    showSegment(row, segment, state, key) {
        this.highlightRange = [Date.parse(segment.start), Date.parse(segment.end)];
        const title = DayView.states[state][0];
        const duration = value => this.duration(value, true);
        const gap = segment.human_return === false;
        const note = segment.confidence === 'estimated'
            ? 'Timing reconstructed from log entries. Gaps can include unrecorded waits.'
            : segment.confidence === 'unknown' ? 'The log does not establish a complete interval.' : '';
        this.showDetails(key, `${title} · ${segment.confidence}`, this.rowTitle(row), [
            ['Project', row.project_name, 'The project containing the selected session.'],
            ['Selected interval', `${this.time(segment.start, true)} → ${this.time(segment.end, true)}`,
                'The segment you selected, limited to this day. A turn can contain several execution and waiting intervals.'],
            ['Interval duration', state === 'unknown' || (state === 'blocked' && segment.wait_sec == null)
                ? '—' : duration((Date.parse(segment.end) - Date.parse(segment.start)) / 1000),
                'Length of the selected segment. The other durations below describe the whole turn.'],
            ...(state === 'deferred' ? [['Long pause threshold', this.elements.Pause.value + ' min',
                'The display threshold applies to the complete gap, including any time across midnight.']] : []),
            ['Turn start', this.time(segment.turn_start, true), 'When a request or a background message started this turn.'],
            ['Trigger', row.is_subagent ? 'Delegation' : segment.human_start ? 'User input' : 'Background',
                'Whether a user request, delegated task or background event started the turn. Older transcripts can only provide an estimate.'],
            ['Reply sent', this.time(segment.response, true), 'When the agent gave its final reply for this turn. Progress updates do not count as final replies.'],
            ['Group finished', this.time(segment.completion, true), 'When the agent and its associated subagents finished or stopped. A child can keep working after the reply.'],
            ['Time to reply', duration(segment.response_sec), 'From turn start to the final reply, including time spent waiting for input.'],
            ['Group elapsed time', duration(segment.lead_sec), 'From turn start until the whole group stopped. This includes waits and any work after the reply.'],
            ['Agent work', duration(segment.autonomy_sec), 'Execution time for this turn, including tools and subagents. Overlaps count once. Known waits are excluded unless a child kept working. This is not a measure of continuous computation.'],
            ['Wait for input', segment.wait_sec === 0 ? 'None logged' : duration(segment.wait_sec),
                'Time the agent was blocked on a question or approval. A child can work during this wait, so work and wait can overlap.'],
            [gap ? 'Gap to next turn' : 'User response time', duration(segment.return_sec),
                gap ? 'From the reply to the next turn, which may have started automatically.' : 'From this reply to the next human request in this session. This can include breaks or work elsewhere.'],
            ['Start to next start', duration(segment.cycle_sec), 'From this turn’s start to the next turn’s start in this session. A dash means no next start was found.'],
            ['Inputs elsewhere', segment.other_inputs, 'Inputs by the same person in other sessions during the selected interval, including sessions outside the filters.'],
            ['Other projects', segment.other_projects, 'Distinct projects other than this one that received those inputs. Other sessions in the same project do not increase this count.'],
            ['Peak active groups', segment.peak, 'Most independent groups working simultaneously within the selected interval and filters. Each agent and its children count as one group.'],
            ['Subagents', segment.subagents, 'Distinct child sessions with measurable work attributed to this turn. Missing end events can leave children out of this count.'],
        ], this.interactionLink(row, segment.message_id), note);
    }

    inputTitle(input) {
        return input.external ? 'Intervention outside filters' : DayView.interventionLabels[input.kind] || 'Human input';
    }

    showInput(input, key, back = null) {
        this.highlightRange = [Date.parse(input.time), Date.parse(input.time) + 1];
        const row = input.external ? null : this.rowsByKey.get(this.key(input));
        const values = input.external ? [] : [
            ['Project', row?.project_name, 'The project where this input was sent.'],
            ['Since previous input', this.duration(input.previous_sec), 'Time since the same person’s previous input on this day, including sessions outside the filters.'],
            ['Session switch', this.yesNo(input.session_switch), 'The previous input went to a different conversation.'],
            ['Project switch', this.yesNo(input.project_switch), 'The previous input went to a different project.'],
            ['Active groups', input.active_groups, 'Independent agent groups running when this input was sent, within the current filters.'],
        ];
        const caption = [this.time(input.time, true), row ? this.rowTitle(row) : null].filter(Boolean).join(' · ');
        this.showDetails(key, this.inputTitle(input), caption, values,
            input.external ? null : this.interactionLink(row || input, input.message_id));
        if (input.external) {
            const expand = this.html('button', 'Show all projects, hosts and sources', 'dv-btn');
            expand.type = 'button';
            expand.onclick = () => this.expandContext();
            this.elements.DetailsBody.append(expand);
        }
        if (back) {
            const button = this.html('button', 'Back to cluster', 'dv-btn');
            button.type = 'button';
            button.onclick = back;
            const paragraph = this.html('p');
            paragraph.append(button);
            this.elements.DetailsBody.append(paragraph);
            button.focus({ preventScroll: true });
        }
    }

    yesNo(value) { return value == null ? '—' : value ? 'Yes' : 'No'; }

    showCluster(entries, key, refocus = false) {
        this.highlightRange = null;
        this.showDetails(key, `${entries.length} human interventions`,
            `${this.time(entries[0].input.time, true)} → ${this.time(entries.at(-1).input.time, true)}`, []);
        const list = this.html('ul');
        for (const { input } of entries) {
            const item = this.html('li');
            const button = this.html('button', `${this.time(input.time, true)} · ${this.inputTitle(input)}`, 'dv-btn');
            button.type = 'button';
            button.onclick = () => this.showInput(input, key, () => this.showCluster(entries, key, true));
            item.append(button);
            list.append(item);
        }
        this.elements.DetailsBody.append(list);
        if (refocus) list.querySelector('button')?.focus({ preventScroll: true });
    }

    updateCursor(time, layout) {
        this.cursorTime = time;
        const visible = time != null && time >= layout.start && time <= layout.end;
        for (const { line, label, box } of this.cursors) {
            line.setAttribute('visibility', visible ? 'visible' : 'hidden');
            label.setAttribute('visibility', visible ? 'visible' : 'hidden');
            box.setAttribute('visibility', visible ? 'visible' : 'hidden');
            if (!visible) continue;
            const x = layout.x(time);
            const center = Math.max(layout.left + 43, Math.min(layout.right - 43, x));
            line.setAttribute('x1', x);
            line.setAttribute('x2', x);
            label.setAttribute('x', center);
            label.textContent = this.time(time, true);
            box.setAttribute('x', center - 43);
        }
    }

    wirePlot(chart, layout, bottom) {
        const layer = this.svg(chart, 'g', { 'pointer-events': 'none', 'aria-hidden': 'true' });
        const brush = this.svg(layer, 'rect', { x: 0, y: 20, width: 0, height: bottom - 20,
            fill: 'var(--dodger-blue)', opacity: .16, visibility: 'hidden' });
        const line = this.svg(layer, 'line', { y1: 20, y2: bottom, stroke: 'var(--dim-gray)', visibility: 'hidden',
            'stroke-dasharray': '3 3' });
        const box = this.svg(layer, 'rect', { y: 0, width: 86, height: 18, rx: 4, fill: 'var(--black)', visibility: 'hidden' });
        const label = this.svg(layer, 'text', { y: 12, 'text-anchor': 'middle', 'font-size': 10, fill: 'var(--white)',
            visibility: 'hidden' });
        this.cursors.push({ line, label, box });
        let drag = null;
        const xAt = event => event.clientX - chart.getBoundingClientRect().left;
        const clipped = x => Math.max(layout.left, Math.min(layout.right, x));
        chart.onpointerdown = event => {
            const x = xAt(event);
            if (event.button !== 0 || x < layout.left || x > layout.right) return;
            if (event.target.closest('.dv-interactive')) return;
            drag = { start: x, id: event.pointerId };
            chart.setPointerCapture(event.pointerId);
        };
        chart.onpointermove = event => {
            const raw = xAt(event);
            const x = clipped(raw);
            this.updateCursor(raw === x ? layout.date(x) : null, layout);
            if (!drag || drag.id !== event.pointerId) return;
            brush.setAttribute('x', Math.min(x, drag.start));
            brush.setAttribute('width', Math.abs(x - drag.start));
            brush.setAttribute('visibility', 'visible');
        };
        chart.onpointerup = event => {
            if (!drag || drag.id !== event.pointerId) return;
            const x = clipped(xAt(event));
            const start = drag.start;
            drag = null;
            brush.setAttribute('visibility', 'hidden');
            if (Math.abs(x - start) < 9) return;
            const from = layout.date(Math.min(x, start));
            const to = layout.date(Math.max(x, start));
            if (to - from >= 60_000) this.setRange([from, to]);
        };
        chart.onlostpointercapture = chart.onpointercancel = () => {
            drag = null;
            brush.setAttribute('visibility', 'hidden');
        };
        chart.onpointerleave = () => this.updateCursor(null, layout);
    }
}
