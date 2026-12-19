class TimeIntelligence {
    static metrics = {
        human_inputs: ['Human inputs', 'count',
            'A request followed by an approval counts as two inputs. Automatic messages and tool results are excluded.'],
        autonomy_sec: ['Autonomy per input', 'duration',
            'LAV definition. Full working time of measurable human-initiated turns divided by eligible inputs, including in-turn approvals. Interruptions and scheduled starts are excluded. Work after midnight belongs to the turn’s start day for this measure.'],
        agent_wallclock_sec: ['Agent wall-clock', 'duration',
            'Elapsed time with at least one group working. Two groups working together for ten minutes contribute ten minutes to the clock.'],
        agent_work_sec: ['Agent work', 'duration',
            'Work summed across independent groups, including automated runs. Two groups working together for ten minutes contribute twenty minutes. Overlap between a parent and its children counts once.'],
        parallelism: ['Parallelism', 'ratio',
            'Total agent work divided by elapsed time with at least one group working. Two groups working together for ten minutes give 20 ÷ 10 = 2×. A parent and its children count as one group.'],
        session_switches: ['Session switches', 'count',
            'LAV definition. Going from session A to B and back to A counts as two switches. The sequence follows each person within each day, including sessions outside the filters. Only switches arriving in a matching session count.'],
        agent_waiting_for_user_sec: ['Agent waiting for user', 'duration',
            'Time spent waiting for an explicit answer or approval. A child can keep working during this wait.'],
    };

    static distributions = {
        work: ['Agent work', 'Execution time for a root turn and its children, with overlap within the group counted once.'],
        lead: ['Group elapsed time', 'From the turn’s start until the group stops, including waits and work after the reply.'],
        reply: ['Time to reply', 'From the turn’s start to its terminal reply, including time spent waiting for input.'],
        return: ['User response time', 'From a visible terminal reply to the next human request in the same session. A reply with no subsequent human request has no measured return time.'],
        cycle: ['Human cycle time', 'LAV definition. Time between consecutive human-initiated turns in the same session. Automatic restarts and in-turn approvals are skipped. A start without a next human turn has no measured cycle time.'],
    };

    static daysPerPage = 93;
    static number = new Intl.NumberFormat(undefined, { maximumFractionDigits: 2 });
    static percent = new Intl.NumberFormat(undefined, { style: 'percent', maximumFractionDigits: 1 });
    static currency = new Intl.NumberFormat(undefined, {
        style: 'currency', currency: 'USD', maximumFractionDigits: 4,
    });
    static date = new Intl.DateTimeFormat(undefined, { dateStyle: 'medium', timeZone: 'UTC' });
    static shortDate = new Intl.DateTimeFormat(undefined, {
        month: 'short', day: 'numeric', timeZone: 'UTC',
    });

    constructor(apiBase, dayView, openDay) {
        this.apiBase = apiBase;
        this.dayView = dayView;
        this.openDay = openDay;
        this.zone = Intl.DateTimeFormat().resolvedOptions().timeZone || 'UTC';
        this.elements = {};
        for (const element of document.querySelectorAll('#timeintel [id^="ti"]')) {
            this.elements[element.id.slice(2)] = element;
        }
        const ui = this.elements;
        this.addOptions(ui.DailyMetric, TimeIntelligence.metrics);
        ui.DailyMetric.value = 'agent_work_sec';
        this.addOptions(ui.DistributionMetric, TimeIntelligence.distributions);
        ui.DailyMetric.onchange = () => this.renderTrend();
        for (const control of [ui.DistributionMetric, ui.Recorded, ui.Bounded, ui.BandScale]) {
            control.onchange = () => this.renderDistribution();
        }
        for (const [control, key, label, description] of [
            [ui.RecordedHelp, 'recorded-only', 'Recorded only', 'Use durations supported by recorded timing evidence. Estimated durations are excluded.'],
            [ui.BoundedHelp, 'duration-limit', '24-hour limit', 'Remove durations strictly greater than 24 hours. Durations of exactly 24 hours stay in the distribution.'],
            [ui.ScaleHelp, 'bar-scale', 'Bar scale', 'Observation share divides each band’s count by the included count. Duration share divides each band’s time by total included duration.'],
        ]) {
            control.append(this.explanation(key, label, description));
        }
        for (const [key, description] of [
            ['Recorded', 'The log contains sufficient explicit timing evidence for the root turn.'],
            ['Estimated', 'LAV inferred timing from logged activity. Gaps can include unrecorded waits.'],
            ['Unknown', 'The log cannot establish complete timing for the turn. Unknown durations are excluded from duration statistics.'],
        ]) {
            const tier = this.node('li', key);
            tier.append(this.explanation(`coverage-${key.toLowerCase()}`, key, description));
            ui.CoverageDefinitions.append(tier);
        }
        ui.Retry.onclick = () => this.load(this.query);
        window.addEventListener('scroll', () => this.positionTableTip(this.dayView.tip), { passive: true });
    }

    node(tag, value = '', className = '') {
        const element = document.createElement(tag);
        element.textContent = value;
        element.className = className;
        return element;
    }

    button(text, handler, className = 'ti-button') {
        const button = this.node('button', text, className);
        button.type = 'button';
        button.onclick = handler;
        return button;
    }

    addOptions(select, options) {
        for (const [key, [label]] of Object.entries(options)) {
            const option = this.node('option', label);
            option.value = key;
            select.append(option);
        }
    }

    invalidate() {
        this.request?.abort();
        this.request = null;
        this.query = null;
    }

    open(query) {
        const params = new URLSearchParams(query);
        params.set('tz', this.zone);
        const key = params.toString();
        if (key !== this.query) this.load(key);
    }

    async load(query) {
        this.request?.abort();
        const request = new AbortController();
        this.request = request;
        this.query = query;
        this.data = null;
        this.dayLink = null;
        const ui = this.elements;
        ui.Content.hidden = ui.Period.hidden = ui.Retry.hidden = true;
        ui.Status.hidden = false;
        ui.Status.textContent = 'Loading time intelligence…';
        try {
            const response = await fetch(`${this.apiBase}/api/time-intelligence?${query}`, {
                cache: 'no-store', signal: request.signal,
            });
            if (!response.ok) throw new Error(`HTTP ${response.status}`);
            const data = await response.json();
            if (this.request !== request) return;
            const current = data?.current;
            if (!current?.metrics || !current.coverage || !Array.isArray(current.daily)
                || !current.distributions || !Array.isArray(current.concurrency) || !current.costs
                || !Array.isArray(current.costs.projects)) {
                throw new Error('Incomplete period response');
            }
            this.today = new Intl.DateTimeFormat('sv-SE', { timeZone: data.tz || this.zone }).format(new Date());
            this.data = data;
            this.pageEnd = current.daily.length;
            this.selectedDay = current.daily.at(-1)?.date;
            this.render();
        } catch {
            if (this.request !== request) return;
            this.data = null;
            ui.Status.textContent = 'Could not load time intelligence for these filters.';
            ui.Retry.hidden = false;
        } finally {
            if (this.request === request) this.request = null;
        }
    }

    date(value, short = false) {
        if (!value) return 'Unavailable';
        return (short ? TimeIntelligence.shortDate : TimeIntelligence.date)
            .format(new Date(value + 'T12:00:00Z'));
    }

    duration(value, compact = false) {
        if (value === 0) return '0s';
        if (value < .01) return '<0.01s';
        if (value < 1) return `${TimeIntelligence.number.format(value)}s`;
        const seconds = Math.round(value);
        const units = [[3600, 'h'], [60, 'm']];
        if (!compact || value < 3600) units.push([1, 's']);
        let remaining = seconds;
        const parts = [];
        for (const [unit, suffix] of units) {
            const count = Math.floor(remaining / unit);
            if (count) parts.push(`${TimeIntelligence.number.format(count)}${suffix}`);
            remaining %= unit;
        }
        return parts.join(' ');
    }

    format(value, kind = 'count', compact = false) {
        if (!Number.isFinite(value)) return 'Unavailable';
        if (kind === 'duration') return this.duration(value, compact);
        if (kind === 'share') {
            if (value > 0 && value < .001) return '<' + TimeIntelligence.percent.format(.001);
            if (value > .999 && value < 1) return '>' + TimeIntelligence.percent.format(.999);
            return TimeIntelligence.percent.format(value);
        }
        if (kind === 'currency') {
            return (value > 0 && value < .0001 ? '<' : '')
                + TimeIntelligence.currency.format(value > 0 && value < .0001 ? .0001 : value);
        }
        return TimeIntelligence.number.format(value) + (kind === 'ratio' ? '×' : '');
    }

    range(start, end) {
        if (!start || !end) return 'No dates with matching activity';
        return start === end ? this.date(start) : `${this.date(start)} – ${this.date(end)}`;
    }

    ongoing(date) { return date === this.today; }

    hasActivity(period) {
        return Object.values(period.metrics).some(value => Number.isFinite(value) && value !== 0)
            || Object.values(period.coverage).some(value => value > 0)
            || period.costs?.calls > 0
            || Object.values(period.distributions || {}).some(metric => metric.all.count || metric.all.excluded);
    }

    render() {
        const ui = this.elements;
        const { current, previous, tz } = this.data;
        const available = this.hasActivity(current);
        const comparison = previous && this.hasActivity(previous);
        const period = this.node('strong', this.range(current.start, current.end));
        ui.Period.replaceChildren(period, this.node('span', (tz || this.zone).replaceAll('_', ' ')));
        if (current.start && current.start <= this.today && this.today <= current.end) {
            ui.Period.append(this.node('span', 'Today is ongoing', 'ti-flag'));
        }
        const prior = previous
            ? `Previous period: ${this.range(previous.start, previous.end)}${comparison ? '' : ' · No matching activity'}`
            : 'No comparison for an open date range';
        ui.Period.append(this.node('p', prior, 'ti-comparison-period'));
        ui.Period.hidden = false;
        ui.Status.hidden = available;
        ui.Status.textContent = available ? '' : 'No measurable activity matches these filters for this period.';
        ui.Content.hidden = !available;
        if (!available) return;

        this.renderCards(current, comparison ? previous : null);
        this.renderTrend();
        this.renderDistribution();
        this.renderConcurrency();
        this.renderCosts();
    }

    closeTip() {
        if (this.dayView.tip?.closest('#timeintel')) this.dayView.hideTip();
    }

    explanation(key, label, description, inTable = false) {
        const wrapper = this.dayView.infoButton(label, `ti-help-${key}`, description);
        if (!inTable) return wrapper;
        const [button, tip] = wrapper.children;
        tip.classList.add('ti-table-tip');
        const position = () => this.positionTableTip(tip);
        wrapper.addEventListener('pointerenter', event => { if (event.pointerType === 'mouse') position(); });
        button.addEventListener('focus', position);
        button.addEventListener('click', position);
        return wrapper;
    }

    positionTableTip(tip) {
        if (!tip?.classList.contains('ti-table-tip') || tip.hidden) return;
        const rect = tip.parentElement.getBoundingClientRect();
        const region = tip.closest('.ti-table-wrap').getBoundingClientRect();
        if (rect.right < region.left || rect.left > region.right) {
            this.closeTip();
            return;
        }
        const root = document.documentElement;
        const left = Math.max(10, Math.min(root.clientWidth - tip.offsetWidth - 10,
            rect.left + (rect.width - tip.offsetWidth) / 2));
        const top = rect.top >= tip.offsetHeight + 10 ? rect.top - tip.offsetHeight : rect.bottom;
        tip.style.left = `${left}px`;
        tip.style.top = `${Math.max(10, Math.min(top, root.clientHeight - tip.offsetHeight - 10))}px`;
    }

    renderCards(current, comparison) {
        const ui = this.elements;
        this.closeTip();
        ui.Cards.replaceChildren();
        for (const [key, [label, kind, description]] of Object.entries(TimeIntelligence.metrics).slice(0, 6)) {
            const card = this.node('div', '', 'stat-card dv-card ti-card');
            const title = this.node('div', label, 'label');
            const value = current.metrics[key];
            const previous = comparison?.metrics[key];
            const baseline = Number.isFinite(previous) ? ` Previous period: ${this.format(previous, kind)}.` : '';
            const formula = key === 'autonomy_sec'
                ? (current.metrics.autonomy_inputs
                    ? ` This period: ${this.format(current.metrics.autonomy_work_sec, 'duration')} ÷ ${this.format(current.metrics.autonomy_inputs)} eligible inputs = ${this.format(value, kind)}.`
                    : ' No inputs had measurable eligible turn work in this period.') : '';
            const exact = kind === 'duration' && !formula && value >= 3600
                ? ` This period: ${this.format(value, kind)}.` : '';
            const delta = Number.isFinite(value) && Number.isFinite(previous) ? value - previous : null;
            const exactChange = kind === 'duration' && Math.abs(delta) >= 3600
                ? ` Change: ${delta > 0 ? '+' : '−'}${this.format(Math.abs(delta), kind)}.` : '';
            title.append(this.explanation(key, label, description + formula + exact + baseline + exactChange));
            const display = this.node('div', this.format(value, kind, true), 'number');
            display.classList.toggle('ti-unavailable', !Number.isFinite(value));
            card.append(display, title);
            if (delta !== null) {
                const change = delta === 0 ? `±${this.format(0, kind)}`
                    : `${delta > 0 ? '+' : '−'}${this.format(Math.abs(delta), kind, true)}`;
                const ratio = delta && previous ? delta / previous : 0;
                const percent = previous > 0
                    ? ` · ${ratio < 0 ? '−' : ratio > 0 ? '+' : ''}${this.format(Math.abs(ratio), 'share')}` : '';
                const changeLabel = this.node('p', change + percent, 'ti-delta');
                changeLabel.setAttribute('aria-label', `Change from previous period: ${change + percent}`);
                card.append(changeLabel);
            } else {
                card.append(this.node('p', comparison ? 'Comparison unavailable' : '—', 'ti-note'));
            }
            ui.Cards.append(card);
        }
        const { recorded, estimated, unknown } = current.coverage;
        ui.CoverageLabel.textContent = `${estimated || unknown ? 'Partial timing coverage' : 'Timing coverage'} · ${this.coverageText(current.coverage)}`;
        const earlier = comparison
            ? ` Previous period: ${this.coverageText(comparison.coverage)}. Periods of the same number of dates can have different elapsed hours and timing coverage.` : '';
        const eligible = current.metrics.autonomy_inputs;
        ui.CoverageNote.textContent = `Coverage counts root turns by their local start date. Current period: ${this.format(recorded)} recorded, ${this.format(estimated)} estimated and ${this.format(unknown)} unknown.${earlier} Autonomy uses ${this.format(eligible)} eligible inputs.`;
    }

    coverageText({ recorded, estimated, unknown }) {
        return `${this.format(recorded)} recorded · ${this.format(estimated)} estimated · ${this.format(unknown)} unknown`;
    }

    renderTrend() {
        if (!this.data) return;
        const ui = this.elements;
        const daily = this.data.current.daily;
        const start = Math.max(0, this.pageEnd - TimeIntelligence.daysPerPage);
        const days = daily.slice(start, this.pageEnd);
        const key = ui.DailyMetric.value;
        const [label, kind, explanation] = TimeIntelligence.metrics[key];
        ui.Trend.replaceChildren();
        this.dayLink = null;
        if (!days.length) {
            ui.Trend.append(this.node('p', 'No dates available for this period.', 'ti-note'));
            return;
        }
        const max = days.reduce((peak, day) => Math.max(peak, day.metrics[key] || 0), 0);
        const chart = this.node('div', '', 'ti-trend-chart');
        const axis = this.node('div', '', 'ti-trend-axis');
        axis.setAttribute('aria-hidden', 'true');
        axis.append(this.node('span', this.format(max, kind)));
        if (max > 0) axis.append(this.node('span', this.format(0, kind)));
        const scroll = this.node('div', '', 'ti-trend-scroll');
        const bars = this.node('div', '', 'ti-trend-bars');
        const compact = days.length > 31;
        bars.classList.toggle('ti-trend-compact', compact);
        bars.style.setProperty('--ti-days', days.length);
        bars.setAttribute('role', 'group');
        bars.setAttribute('aria-label', `${label} by date. Use the arrow keys to browse days.`);
        const detail = this.node('div', '', 'ti-day-detail');
        const detailTitle = this.node('strong');
        const detailNote = this.node('p', '', 'ti-note');
        const dayLink = this.button('Open in Day View', () => this.openDay(this.selectedDay));
        this.dayLink = dayLink;
        const text = this.node('div');
        text.append(detailTitle, detailNote);
        detail.append(text, dayLink);
        const buttons = [];
        const select = index => {
            this.selectedDay = days[index].date;
            for (const [i, button] of buttons.entries()) {
                const selected = i === index;
                button.tabIndex = selected ? 0 : -1;
                button.setAttribute('aria-pressed', String(selected));
            }
            const day = days[index];
            const episodes = day.metrics.wait_episodes;
            const waits = key === 'agent_waiting_for_user_sec' && Number.isFinite(episodes)
                ? ` · ${this.format(episodes)} ${episodes === 1 ? 'wait episode' : 'wait episodes'}` : '';
            detailTitle.textContent = `${this.date(day.date)} · ${this.format(day.metrics[key], kind)}${waits}`;
            detailNote.textContent = (this.ongoing(day.date) ? 'Today is ongoing · ' : '') + this.coverageText(day.coverage);
            dayLink.setAttribute('aria-label', `Open ${this.date(day.date)} in Day View`);
        };
        days.forEach((day, index) => {
            const value = day.metrics[key];
            const button = this.button('', () => select(index), 'ti-bar-button');
            button.setAttribute('aria-label', `${this.date(day.date)}: ${this.format(value, kind)}${this.ongoing(day.date) ? ', ongoing' : ''}`);
            const track = this.node('span', '', 'ti-bar-track');
            const bar = this.node('span', '', 'ti-bar');
            if (Number.isFinite(value)) {
                const share = max ? value / max * 100 : 0;
                bar.style.height = `max(2px, ${share}%)`;
            } else {
                bar.classList.add('ti-bar-unavailable');
            }
            track.append(bar);
            const showDate = !compact || index % 7 === 0;
            const dateLabel = this.node('span', showDate ? this.date(day.date, true) : '', 'ti-tick');
            dateLabel.setAttribute('aria-hidden', 'true');
            button.classList.toggle('ti-ongoing', this.ongoing(day.date));
            button.append(track, dateLabel);
            button.onfocus = () => select(index);
            button.onkeydown = event => {
                const offsets = { ArrowLeft: index - 1, ArrowRight: index + 1, Home: 0, End: days.length - 1 };
                const next = offsets[event.key];
                if (next === undefined) return;
                event.preventDefault();
                buttons[Math.max(0, Math.min(next, days.length - 1))].focus();
            };
            buttons.push(button);
            bars.append(button);
        });
        const selected = days.findIndex(day => day.date === this.selectedDay);
        select(selected < 0 ? days.length - 1 : selected);
        scroll.append(bars);
        chart.append(axis, scroll);
        ui.Trend.append(this.node('p', explanation, 'ti-note'), chart, detail);
        if (daily.length > days.length) {
            const pagination = this.node('div', '', 'ti-pagination');
            const move = pageEnd => {
                this.pageEnd = pageEnd;
                this.renderTrend();
                ui.Trend.querySelector('.ti-bar-button[aria-pressed="true"]').focus();
            };
            const earlier = this.button('← Earlier dates', () => move(start));
            const later = this.button('Later dates →', () => move(Math.min(daily.length, this.pageEnd + TimeIntelligence.daysPerPage)));
            earlier.disabled = start === 0;
            later.disabled = this.pageEnd >= daily.length;
            pagination.append(earlier, this.node('span', this.range(days[0].date, days.at(-1).date)), later);
            ui.Trend.append(pagination);
        }
        const activeBar = buttons[selected < 0 ? buttons.length - 1 : selected];
        const offset = activeBar.getBoundingClientRect().right - scroll.getBoundingClientRect().right;
        if (offset > 0) scroll.scrollLeft = offset;
    }

    table(key, title, columns) {
        const wrap = this.node('div', '', 'ti-table-wrap');
        wrap.tabIndex = 0;
        wrap.onscroll = () => this.positionTableTip(this.dayView.tip);
        wrap.setAttribute('role', 'region');
        wrap.setAttribute('aria-label', title);
        const table = this.node('table', '', 'ti-table');
        table.setAttribute('aria-label', title);
        const row = table.createTHead().insertRow();
        for (const [i, [label, description]] of columns.entries()) {
            const heading = this.node('th', '', i ? 'num' : '');
            const content = this.node('span', label, 'ti-table-heading');
            content.append(this.explanation(`${key}-col-${i}`, label, description, true));
            heading.append(content);
            heading.scope = 'col';
            row.append(heading);
        }
        const body = table.createTBody();
        wrap.append(table);
        return { wrap, body };
    }

    row(body, label, values) {
        const heading = this.node('th', label);
        heading.scope = 'row';
        body.insertRow().append(heading, ...values.map(value => {
            const cell = this.node('td', '', 'num');
            if (typeof value === 'string') cell.textContent = value;
            else cell.append(value);
            return cell;
        }));
    }

    barValue(share, className = '') {
        const cell = this.node('div', this.format(share, 'share'), 'ti-bar-value');
        const track = this.node('span', '', 'ti-share-track');
        track.setAttribute('aria-hidden', 'true');
        const bar = this.node('span', '', `ti-share-fill ${className}`);
        bar.style.width = `${(share || 0) * 100}%`;
        track.append(bar);
        cell.append(track);
        return cell;
    }

    renderDistribution() {
        if (!this.data) return;
        this.closeTip();
        const ui = this.elements;
        const key = ui.DistributionMetric.value;
        const variants = this.data.current.distributions[key];
        const calendarNote = key === 'work' || key === 'lead'
            ? ' Full-turn estimates can span days with no logged activity. Daily calendar totals omit estimated intervals on days without session evidence.' : '';
        ui.DistributionNote.textContent = TimeIntelligence.distributions[key][1] + calendarNote;
        const withoutLimit = ui.Recorded.checked ? variants.recorded : variants.all;
        const variant = ui.Bounded.checked
            ? (ui.Recorded.checked ? variants.recorded_bounded : variants.bounded) : withoutLimit;
        const candidateCount = variant.count + variant.excluded;
        const stats = this.node('dl', '', 'ti-facts');
        const fmt = (value, kind) => this.format(value, kind);
        for (const [label, value, help] of [
            ['Median (P50)', fmt(variant.p50_sec, 'duration'), 'Sort the included durations. P50 is the first duration that reaches 50% of observations. With an even count, this uses the lower of the two middle observations.'],
            ['90th percentile (P90)', fmt(variant.p90_sec, 'duration'), 'At least 90% of included durations are this long or shorter. Sort the durations and use the rank at 90% of the count, rounded up.'],
            ['Total duration', fmt(variant.total_sec, 'duration'), 'Full observation durations are credited to starts in this period, including time beyond it. This can differ from work on the calendar.'],
            ['Longest 10% · time share', fmt(variant.top10_share, 'share'), 'Share of total included duration from the longest tenth of observations, rounding the observation count up.'],
        ]) {
            const fact = this.node('div', '', 'ti-fact-with-tip');
            const title = this.node('dt', label);
            title.append(this.explanation(`dist-${stats.children.length}`, label, help));
            fact.append(title, this.node('dd', value));
            stats.append(fact);
        }
        const summary = this.node('p', `${fmt(variant.count)} of ${fmt(candidateCount)} observations included · ${fmt(variant.excluded)} excluded for incomplete timing or by the distribution filters.`, 'ti-note');
        const observationLabel = withoutLimit.over24_count === 1 ? 'observation' : 'observations';
        const durationScope = ui.Recorded.checked ? 'all recorded durations' : 'all measurable durations';
        const tail = withoutLimit.over24_count > 0
            ? `${fmt(withoutLimit.over24_count)} ${observationLabel} exceeded 24 hours and accounted for ${fmt(withoutLimit.over24_share, 'share')} of the time across ${durationScope} before applying the 24-hour limit.`
            : `No observations exceed 24 hours${ui.Recorded.checked ? ' among recorded observations' : ''}.`;
        const tailNote = this.node('p', tail, 'ti-tail');
        tailNote.classList.toggle('ti-tail-present', withoutLimit.over24_count > 0);
        ui.Distribution.replaceChildren(tailNote, stats, summary);
        if (!variant.count) {
            ui.Distribution.append(this.node('p', 'No measurable durations match these distribution filters.', 'ti-empty'));
            return;
        }
        const showTime = ui.BandScale.value === 'time';
        const { wrap, body } = this.table('distribution', 'Duration bands', [
            ['Duration band', 'Each duration falls in one band. A boundary belongs to the next band, except exactly 24 hours belongs to 1–24 hours.'],
            ['Observations', 'Number of included root observations within the band.'],
            ['Share of observations', 'Band count divided by the total included observation count.'],
            ['Total duration', 'Sum of included durations in this band, including portions beyond midnight.'],
            ['Share of duration', 'Total time in this band divided by total duration across all included observations.'],
        ]);
        for (const band of variant.bands) {
            this.row(body, band.label, [
                fmt(band.count), showTime ? fmt(band.count_share, 'share') : this.barValue(band.count_share),
                fmt(band.seconds, 'duration'), showTime ? this.barValue(band.time_share) : fmt(band.time_share, 'share'),
            ]);
        }
        ui.Distribution.append(wrap);
    }

    renderConcurrency() {
        const { concurrency } = this.data.current;
        const total = concurrency.reduce((sum, level) => sum + level.seconds, 0);
        const { wrap, body } = this.table('concurrency', 'Time and switches by active group count', [
            ['Active groups', 'Independent groups working at the same instant. Each parent and its children count as one group. Zero means no matching group was working.'],
            ['Elapsed time', 'Calendar time spent at this group count. Concurrent groups contribute one second per elapsed second.'],
            ['Share of time', 'Time at this group count divided by the calendar time across all displayed levels.'],
            ['Human inputs', 'Human inputs arriving when this many groups were active, measured just after simultaneous changes in activity.'],
            ['Session switches', TimeIntelligence.metrics.session_switches[2]],
            ['Project switches', 'LAV definition. Same daily input sequence as session switches. A project switch requires consecutive inputs to go to different projects.'],
            ['Session switches / hr', 'Session switches divided by elapsed hours at this group count, including zero active groups. No rate is available if no time elapsed.'],
            ['Project switches / hr', 'Project switches divided by elapsed hours at this group count, including zero active groups. No rate is available if no time elapsed.'],
        ]);
        for (const band of concurrency) {
            const rate = value => {
                if (!(band.seconds > 0)) return 'Unavailable';
                const hourly = value * 3600 / band.seconds;
                return hourly > 0 && hourly < .01 ? '<0.01' : this.format(hourly);
            };
            const share = total > 0 ? band.seconds / total : null;
            this.row(body, String(band.level), [
                this.format(band.seconds, 'duration'), this.barValue(share, band.level === '0' ? 'ti-share-zero' : ''),
                this.format(band.inputs), this.format(band.session_switches), this.format(band.project_switches),
                rate(band.session_switches), rate(band.project_switches),
            ]);
        }
        this.elements.Concurrency.replaceChildren(wrap);
    }

    renderCosts() {
        const { costs } = this.data.current;
        const money = value => this.format(value, 'currency');
        const priceCoverage = row => row.calls > 0
            ? `${this.format(row.priced_calls)} of ${this.format(row.calls)} (${this.format(row.priced_calls / row.calls, 'share')})`
            : 'No usage';
        const descriptions = {
            total: 'Estimated parent and child cost combined, using the priced usage within the selected period.',
            parent: 'Estimated cost of priced model usage from parent sessions.',
            child: 'Estimated cost of priced model usage from descendant sessions.',
            coverage: 'Priced model calls out of all recorded calls. A known zero means the price calculation returned zero. Unavailable means there was no priced usage for that total.',
        };
        const stats = this.node('dl', '', 'ti-facts');
        for (const [key, label, value, description] of [
            ['total', 'Total (USD)', money(costs.total_usd), descriptions.total],
            ['parent', 'Parent (USD)', money(costs.parent_usd), descriptions.parent],
            ['child', 'Children (USD)', money(costs.child_usd), descriptions.child],
            ['coverage', 'Priced calls', priceCoverage(costs), descriptions.coverage],
        ]) {
            const fact = this.node('div', '', 'ti-fact-with-tip');
            const title = this.node('dt', label);
            title.append(this.explanation(`cost-${key}`, label, description));
            fact.append(title, this.node('dd', value));
            stats.append(fact);
        }
        const host = this.elements.Costs;
        host.replaceChildren(stats);
        const note = !costs.calls ? 'No model usage is available for this period.'
            : !costs.priced_calls ? 'No recorded model calls could be priced.'
                : costs.priced_calls < costs.calls ? 'Coverage is partial. Estimates reflect the calls with available prices.' : '';
        if (note) host.append(this.node('p', note, 'ti-note'));
        if (!costs.projects.length) return;
        const projects = this.node('details', '', 'ti-project-costs');
        projects.append(this.node('summary', 'Cost by project'));
        const { wrap, body } = this.table('project-cost', 'Estimated costs by project', [
            ['Project', 'The parent’s project. Descendant costs without a unique parent project appear under Shared descendants.'],
            ['Parent (USD)', descriptions.parent],
            ['Children (USD)', descriptions.child],
            ['Total (USD)', descriptions.total],
            ['Priced calls', descriptions.coverage],
        ]);
        for (const project of costs.projects) {
            this.row(body, project.project, [
                money(project.parent_usd), money(project.child_usd), money(project.total_usd), priceCoverage(project),
            ]);
        }
        projects.append(wrap);
        host.append(projects);
    }
}
