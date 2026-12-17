// Shared calendar control. Keep draft custom dates separate from applied filters.
function createDatePicker(container, initial, onChange, options = {}) {
    container.innerHTML = `<button type="button" class="date-picker-toggle" id="datePickerToggle" aria-controls="datePickerDropdown" aria-expanded="false">
        <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
            <rect x="3" y="4" width="18" height="18" rx="2" ry="2"></rect>
            <line x1="16" y1="2" x2="16" y2="6"></line>
            <line x1="8" y1="2" x2="8" y2="6"></line>
            <line x1="3" y1="10" x2="21" y2="10"></line>
        </svg>
        <span id="dateRangeLabel">Last 7 days</span>
        <svg xmlns="http://www.w3.org/2000/svg" width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
            <polyline points="6 9 12 15 18 9"></polyline>
        </svg>
    </button>
    <div class="date-picker-dropdown" id="datePickerDropdown">
        <div class="date-presets">
            <button type="button" class="date-preset" data-preset="today">Today</button>
            <button type="button" class="date-preset" data-preset="7">Last 7 days</button>
            <button type="button" class="date-preset" data-preset="30">Last 30 days</button>
            <button type="button" class="date-preset" data-preset="90">Last 90 days</button>
            <button type="button" class="date-preset" data-preset="month">This month</button>
            <button type="button" class="date-preset" data-preset="all">All time</button>
            <button type="button" class="date-preset" data-preset="custom">Custom range</button>
        </div>
        <div class="custom-date-range" id="customDateRange" style="display: none;">
            <div class="date-input-group">
                <label for="startDate">From</label>
                <input type="date" id="startDate">
            </div>
            <div class="date-input-group">
                <label for="endDate">To</label>
                <input type="date" id="endDate">
            </div>
            <button type="button" class="apply-date-btn" id="applyDateBtn">Apply</button>
        </div>
    </div>`;
    const get = id => container.querySelector('#' + id);
    const toggle = get('datePickerToggle'), menu = get('datePickerDropdown');
    const custom = get('customDateRange'), from = get('startDate'), to = get('endDate');
    const presets = [...menu.querySelectorAll('[data-preset]')];
    let selected, value;

    function today() {
        return new Intl.DateTimeFormat('sv-SE', {timeZone:options.timeZone}).format(new Date());
    }
    function close() {
        menu.classList.remove('active');
        toggle.setAttribute('aria-expanded', 'false');
    }
    function position() {
        if (!menu.classList.contains('active')) return;
        const rect = toggle.getBoundingClientRect();
        const x = Math.max(12, Math.min(rect.right - menu.offsetWidth, innerWidth - menu.offsetWidth - 12));
        menu.style.left = (x - container.getBoundingClientRect().left) + 'px';
        menu.style.right = 'auto';
        const above = rect.top - 20, below = innerHeight - rect.bottom - 20;
        const up = below < menu.scrollHeight && above > below;
        menu.style.top = up ? 'auto' : 'calc(100% + 8px)';
        menu.style.bottom = up ? 'calc(100% + 8px)' : 'auto';
        menu.style.maxHeight = Math.max(130, up ? above : below) + 'px';
    }
    function highlight(preset) {
        for (const button of presets) {
            button.classList.toggle('active', button.dataset.preset === preset);
            button.setAttribute('aria-pressed', String(button.dataset.preset === preset));
        }
        custom.style.display = preset === 'custom' ? 'flex' : 'none';
        position();
    }
    function set(preset, notify = true, start = null, end = null) {
        const last = today();
        if (preset === 'month') {
            start = last.slice(0, 8) + '01';
            end = last;
        } else if (preset !== 'custom' && preset !== 'all') {
            // The end day is included. Work on date keys to avoid DST shifts.
            const d = new Date(last + 'T00:00:00Z');
            d.setUTCDate(d.getUTCDate() - (preset === 'today' ? 0 : Number(preset) - 1));
            start = d.toISOString().slice(0, 10);
            end = last;
        }
        if (!start && !end) preset = 'all';
        selected = preset;
        value = {startDate:start, endDate:end};
        const label = preset === 'custom'
            ? (start && end ? start + ' – ' + end : start ? 'From ' + start : 'To ' + end)
            : presets.find(b => b.dataset.preset === preset).textContent;
        get('dateRangeLabel').textContent = label;
        toggle.title = label;
        close();
        highlight(preset);
        if (notify) onChange(value);
    }
    function apply() {
        to.setCustomValidity(from.value && to.value && from.value > to.value ? 'To must be on or after From.' : '');
        if (!from.reportValidity() || !to.reportValidity()) return;
        set('custom', true, from.value || null, to.value || null);
        toggle.focus();
    }
    toggle.onclick = () => {
        if (menu.classList.contains('active')) { close(); return; }
        from.value = value.startDate || '';
        to.value = value.endDate || '';
        to.setCustomValidity('');
        if (options.maxToday) from.max = to.max = today();
        highlight(selected);
        menu.classList.add('active');
        toggle.setAttribute('aria-expanded','true');
        position();
        menu.scrollTop = 0;
    };
    for (const button of presets) button.onclick = () => {
        const preset = button.dataset.preset;
        if (preset === 'custom') {
            highlight('custom');
            from.focus();
            menu.scrollTop = menu.scrollHeight;
        } else {
            set(preset);
            toggle.focus();
        }
    };
    get('applyDateBtn').onclick = apply;
    menu.addEventListener('change', event => event.stopPropagation());
    menu.addEventListener('input', () => to.setCustomValidity(''));
    container.addEventListener('keydown', event => {
        if (event.key === 'Escape') { close(); toggle.focus(); }
        if (event.key === 'Enter' && event.target.type === 'date') { event.preventDefault(); apply(); }
    });
    document.addEventListener('click', event => { if (!container.contains(event.target)) close(); });
    window.addEventListener('resize', position);
    set(initial, false);
    return {get value(){return value}, get preset(){return selected}, set, close};
}
