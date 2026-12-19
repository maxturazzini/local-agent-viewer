class DayView {
    static palette = ['#3574bf', '#118164', '#a46b11', '#aa5187', '#4d62a5', '#a35b36'];
    static states = {
        execution: ['Execution', '#256fba',
            'Time the agent or its subagents spent working on a request, including tool calls. Overlapping work within the group counts once.'],
        return: ['Response to return', '#e7ac24',
            'From the agent’s reply to your next message in the same session. This can include breaks or work elsewhere. If you never return, no yellow bar appears.'],
        blocked: ['Explicitly blocked', '#c83b48',
            'The agent paused for an answer or permission. The log shows when it asked and when the wait ended. A subagent may still be working.'],
        unknown: ['Unknown', '#718098',
            'The log has too little information to measure this turn. A hollow dot marks the request and its duration stays out of averages.'],
        child: ['Subagent execution', '#8054b4',
            'Work delegated by a parent agent. A subagent can keep running after the parent replies.'],
        parallel2: ['2 active groups', '#158982',
            'Two independent sessions were working at the same time. Each parent and its subagents count as one group.'],
        parallel3: ['3 active groups', '#187294',
            'Three independent sessions were working at the same time. Each parent and its subagents count as one group.'],
        parallel4: ['4+ active groups', '#1d4278',
            'Four or more independent sessions were working at once. Check the concurrency chart for the exact count.'],
        noInput: ['Execution without other inputs', '#7897ba',
            'LAV saw no input from you in another session during this interval. You may have been reading or working outside LAV.'],
        withInput: ['Execution with other inputs', '#256fba',
            'You sent at least one request, answer or interruption in another session while this agent worked. The bar covers the whole execution interval.'],
    };
    static series = {
        groups: ['Active groups', '#256fba',
            'How many independent sessions are working at each moment. A parent and its running subagents count as one group.'],
        subagents: ['Active subagents', '#8054b4',
            'How many individual subagents are working at each moment. A single group can have several.'],
        open: ['Open session spans', '#087f78',
            'How many top-level sessions span this moment, from first to last activity. This includes pauses between requests.'],
        blocked: ['Blocked groups', '#c83b48',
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
        } catch { /* the view still works when storage is disabled */ }
        ui.Mode.onchange = () => {
            try { localStorage.setItem('dvMode', ui.Mode.value); } catch { /* optional preference */ }
            this.clearSelection();
            this.render();
        };
        ui.ShowSubagents.onchange = () => this.render();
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
    rowTitle(row) { return row?.title || row?.summary || row?.display || 'Untitled session'; }
    time(value, detailed = false) {
        if (value == null) return '—';
        const date = new Date(value);
        return (detailed ? this.detailClock : this.clock).format(date);
    }

    duration(value) {
        if (value == null || !Number.isFinite(value)) return '—';
        if (value === 0) return '0s';
        if (value < 1) return '<1s';
        const seconds = Math.round(value);
        const hours = Math.floor(seconds / 3600);
        const minutes = Math.floor(seconds % 3600 / 60);
        return hours ? `${hours}h ${minutes}m` : seconds >= 60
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
        const { estimated, unknown } = analysis.coverage;
        ui.Meta.textContent = `${analysis.tz.replaceAll('_', ' ')} · ${visible.length} of ${rows.length} sessions shown`
            + (this.classic ? '' : ` · ${estimated} estimated turns · ${unknown} unresolved`);
        const hints = {
            activity: 'Select a marker or interval for details. Drag across the chart to zoom.',
            waiting: 'Highlights response-to-return time and explicit blocks.',
            parallelism: 'Highlights execution while multiple session groups are active.',
            classic: 'Session spans and overlap use legacy message-based statistics.',
        };
        ui.Hint.textContent = hints[ui.Mode.value];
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

    cards(host, values) {
        host.replaceChildren(...values.map(([label, value, explanation], index) => {
            const card = this.html('dl', '', 'dv-card');
            const heading = this.html('dt', label);
            const info = this.html('button', 'i', 'dv-info');
            info.type = 'button';
            info.setAttribute('aria-label', 'About ' + label);
            heading.append(this.explain(info, host.id + '-info-' + index, explanation));
            card.append(heading, this.html('dd', String(value ?? '—')));
            return card;
        }));
    }

    definitions(values) {
        const list = this.html('dl', '', 'dv-definitions');
        for (const [label, value] of values) {
            const item = this.html('div');
            item.append(this.html('dt', label), this.html('dd', String(value ?? '—')));
            list.append(item);
        }
        return list;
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

    renderLegend() {
        this.hideTip();
        const host = this.elements.Legend;
        const entries = this.classic ? [
            ['Session span', '#5082bd', 'From the first to the last message of the day in this session, including breaks. The color identifies the project.'],
            ['Subagent', '#8054b4', 'A session started by another agent. Its bar covers the time between its first and last messages, including pauses.'],
        ] : [
            ...Object.entries(DayView.states)
                .filter(([key]) => !key.startsWith('parallel') || this.elements.Mode.value === 'parallelism')
                .filter(([key]) => !['noInput', 'withInput'].includes(key) || this.elements.Mode.value === 'waiting')
                .filter(([key]) => key !== 'execution' || this.elements.Mode.value !== 'waiting')
                .map(([, value]) => value),
            ['Estimated', 'repeating-linear-gradient(135deg,#596f91 0 2px,#e6edf7 2px 4px)',
                'Diagonal stripes mean LAV inferred timing from messages or related subagent activity. The exact start or end may differ.'],
            ['Recorded', '#596f91', 'A solid bar means the log supplied the start and end of the turn. The bar color shows the activity.'],
            ['◆ In filter', null, 'A human input in a session matching your filters. A numbered badge groups nearby inputs. Select it to see each one.'],
            ['◇ Outside filter', null, 'The same person interacted with a session outside the selected project, host or source. Its details stay hidden until you widen the filters.'],
            ['■ Completion', null, 'The turn ended here, including any associated subagents. The marker gives the end time, regardless of the quality of the result.'],
            ['× Interruption', null, 'The log reports that the turn stopped before normal completion. Open the interaction to check what happened.'],
        ];
        host.replaceChildren(...entries.map(([label, color, explanation], index) => {
            const item = this.html('button', '', 'dv-legend-label');
            item.type = 'button';
            if (color) {
                const swatch = this.html('i', '', 'dv-swatch');
                swatch.style.background = color;
                item.append(swatch);
            }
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
        const left = this.classic ? 182 : 218;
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
            this.svg(pattern, 'rect', { width: 2, height: 5, fill: '#fff', opacity: .63 });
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
        const step = 25;
        const lane = this.classic ? 24 : 56;
        const bottom = lane + projects.reduce((total, project) => total + step * (project.rows.length + 1), 0);
        const chart = this.chart(host, layout, bottom + 7, 'Session timeline');
        this.axes(chart, layout, bottom);
        const backgrounds = this.svg(chart, 'g', { 'aria-hidden': 'true', 'pointer-events': 'none' });
        const plot = this.plot(chart, layout, bottom, 'dv-timeline-clip');
        if (!this.classic) this.renderInputs(chart, plot, layout, inputs);

        let top = lane;
        for (const project of projects) {
            this.svg(backgrounds, 'rect', { x: 0, y: top, width: layout.width, height: step - 1,
                rx: 4, fill: project.color, opacity: .09 });
            this.svg(backgrounds, 'rect', { x: 0, y: top + 2, width: 3, height: step - 5, rx: 1.5, fill: project.color });
            const label = this.svg(chart, 'text', { x: 11, y: top + 16, class: 'dv-project' },
                this.shortText(project.name, 28));
            this.svg(label, 'title', {}, `${project.name} · ${project.rows.length} sessions`);
            top += step;
            for (const entry of project.rows) {
                this.renderRow(chart, plot, layout, entry, project.color, top);
                top += step;
            }
        }
        this.wirePlot(chart, layout, bottom);
    }

    shortText(value, limit) {
        const text = String(value).trim().replace(/\s+/g, ' ');
        const chars = Array.from(text);
        return chars.length > limit ? chars.slice(0, limit - 1).join('') + '…' : text;
    }

    renderRow(chart, plot, layout, { row, children }, projectColor, y) {
        const isChild = row.is_subagent;
        const expandable = children.length && !this.classic && !this.elements.ShowSubagents.checked;
        const expanded = this.expanded.has(this.key(row));
        const icon = expandable ? (expanded ? '▾ ' : '▸ ') : isChild ? '↳ ' : '';
        const title = this.rowTitle(row);
        const label = this.svg(chart, 'text', { x: isChild ? 26 : 12, y: y + 16, class: 'dv-row-title' },
            icon + this.shortText(title, this.classic ? 22 : isChild ? 26 : 28));
        if (expandable) {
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
        } else {
            this.svg(label, 'title', {}, title);
        }
        const color = isChild ? DayView.states.child[1] : projectColor;
        const start = Date.parse(row.start);
        const end = Date.parse(row.end);
        if (end >= layout.start && start <= layout.end) {
            const background = this.bar(plot, layout, start, end, y + 4, 17, color, this.classic ? .78 : .21);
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
        const base = row.is_subagent && state === 'execution' ? 'child' : state;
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
                'stroke-width': 1.5, fill: state === 'unknown' ? '#fff' : color });
        }
        for (const piece of start < end ? pieces : []) {
            const parallelState = piece.groups > 1 ? `parallel${Math.min(4, piece.groups)}` : base;
            let paint = parallel && base !== 'child' ? parallelState : base;
            if (mode === 'waiting' && execution && base !== 'child') {
                paint = segment.other_inputs > 0 ? 'withInput' : 'noInput';
            }
            const fade = mode === 'waiting' && base === 'child' && !segment.other_inputs ? .48 : 1;
            // Keep the return band visible even while a trailing child is still executing.
            const barY = state === 'return' ? y + 17 : y + 6;
            const height = state === 'return' ? 5 : 10;
            const bar = this.bar(group, layout, piece.start, piece.end, barY, height, DayView.states[paint][1], fade);
            if (state === 'blocked') {
                bar.setAttribute('stroke', '#862632');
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
        const color = interrupted ? '#ae2838' : '#116d60';
        const marker = this.svg(plot, 'g');
        this.svg(marker, 'circle', { cx: x, cy: y + 7, r: 6, fill: '#fff', stroke: color });
        if (interrupted) {
            this.svg(marker, 'path', {
                d: `M ${x - 2.5} ${y + 4.5} l 5 5 m -5 0 l 5 -5`, stroke: color, 'stroke-width': 1.5,
            });
        } else {
            this.svg(marker, 'rect', { x: x - 2.5, y: y + 4.5, width: 5, height: 5, fill: color });
        }
        this.action(marker, `${title} · ${this.rowTitle(row)}`, () => {
            this.showDetails(key, title, this.rowTitle(row), [
                ['Project', row.project_name], ['Time', this.time(time, true)],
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
        this.svg(chart, 'text', { x: 11, y: 40, class: 'dv-project' }, 'Human activity');
        this.svg(plot, 'line', { x1: layout.left, x2: layout.right, y1: 36, y2: 36, stroke: '#c4d2e7' });
        const clusters = [];
        for (const [index, input] of interventions.entries()) {
            const time = Date.parse(input.time);
            if (time < layout.start || time >= layout.end) continue;
            const x = layout.x(time);
            const previous = clusters.at(-1);
            if (previous && x - previous.x <= 18) previous.entries.push({ input, index });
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
                    fill: external ? '#fff' : '#187454', stroke: '#187454', 'stroke-dasharray': mixed ? '3 2' : 'none' });
                this.svg(marker, 'text', { x: cx, y: 39, 'text-anchor': 'middle', 'font-size': 9,
                    'font-weight': 700, fill: external ? '#187454' : 'white', 'pointer-events': 'none' },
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
                    fill: external ? '#fff' : '#187454', stroke: '#187454', 'stroke-width': 1.5 });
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
            this.svg(plot, 'line', { x1: layout.left, x2: layout.right, y1: y(count), y2: y(count), stroke: '#e3eaf4' });
            this.svg(axis, 'text', { x: layout.left - 10, y: y(count), 'dominant-baseline': 'middle',
                'text-anchor': 'end' }, String(count));
        }
        for (const key of keys) {
            const color = this.classic ? '#b17b13' : DayView.series[key][1];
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

    showDetails(key, title, caption, values, link) {
        const ui = this.elements;
        if (!key.startsWith('segment-') && !key.startsWith('input-')) this.highlightRange = null;
        this.selectionKey = key;
        ui.DetailsBody.replaceChildren(this.html('h4', title), this.html('p', caption));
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
            ['Start', this.time(row.start, true)],
            ['End', this.time(row.end, true)],
            ['Messages', row.msg_count],
        ], this.interactionLink(row));
    }

    showSegment(row, segment, state, key) {
        this.highlightRange = [Date.parse(segment.start), Date.parse(segment.end)];
        const title = DayView.states[state][0];
        const fields = [
            ['Lead time', 'lead_sec'], ['Response time', 'response_sec'], ['Return time', 'return_sec'],
            ['Cycle time', 'cycle_sec'], ['Autonomy', 'autonomy_sec'],
        ];
        this.showDetails(key, `${title} · ${segment.confidence}`, this.rowTitle(row), [
            ['Project', row.project_name],
            ['Interval', `${this.time(segment.start, true)} → ${this.time(segment.end, true)}`],
            ['Turn start', this.time(segment.turn_start, true)],
            ['Terminal response', this.time(segment.response, true)],
            ['Completion', this.time(segment.completion, true)],
            ...fields.map(([label, field]) => [label, this.duration(segment[field])]),
            ['Other inputs', segment.other_inputs], ['Other projects', segment.other_projects],
            ['Peak groups', segment.peak], ['Subagents', segment.subagents],
        ], this.interactionLink(row, segment.message_id));
    }

    inputTitle(input) {
        return input.external ? 'Intervention outside filters' : DayView.interventionLabels[input.kind] || 'Human input';
    }

    showInput(input, key, back = null) {
        this.highlightRange = [Date.parse(input.time), Date.parse(input.time) + 1];
        const row = input.external ? null : this.rowsByKey.get(this.key(input));
        const values = input.external ? [] : [
            ['Project', row?.project_name],
            ['Since previous input', this.duration(input.previous_sec)],
            ['Session switch', this.yesNo(input.session_switch)],
            ['Project switch', this.yesNo(input.project_switch)],
            ['Active groups', input.active_groups],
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
            fill: '#3e74cf', opacity: .16, visibility: 'hidden' });
        const line = this.svg(layer, 'line', { y1: 20, y2: bottom, stroke: '#40567c', visibility: 'hidden',
            'stroke-dasharray': '3 3' });
        const box = this.svg(layer, 'rect', { y: 0, width: 86, height: 18, rx: 4, fill: '#233e66', visibility: 'hidden' });
        const label = this.svg(layer, 'text', { y: 12, 'text-anchor': 'middle', 'font-size': 10, fill: '#fff',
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
