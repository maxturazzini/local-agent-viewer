/* LAV-121: one token scale for every page.
   999 · 1k · 12k · 1,27m · 1M · 2,35M — k thousands, m millions, M billions
   (case-sensitive), at most three significant digits, the browser's decimal
   separator. Format only for display: sums, sorting and filters keep the raw
   value. The exact count goes in the tooltip and the accessible name. */
(function (global) {
    'use strict';
    // 'always': it-IT would otherwise print 1000 but 12.000 (minimum grouping digits)
    var exactFormat = new Intl.NumberFormat(undefined, { maximumFractionDigits: 0, useGrouping: 'always' });
    var compactFormat = new Intl.NumberFormat(undefined, { maximumSignificantDigits: 3, useGrouping: false });

    function toNumber(value) {
        if (value === null || value === undefined || value === '') return null;
        var n = Number(value);
        return Number.isFinite(n) ? n : null;
    }

    /* Rounded to three significant digits BEFORE choosing the unit, so that
       999.500 becomes 1m and never 1.000k. */
    function formatTokens(value) {
        var n = toNumber(value);
        if (n === null) return '\u2014';
        n = Math.round(n);
        var abs = Math.abs(n);
        if (abs < 1000) return exactFormat.format(n);
        var rounded = Number(abs.toPrecision(3));
        var scale = rounded >= 1e9 ? [1e9, 'M'] : rounded >= 1e6 ? [1e6, 'm'] : [1e3, 'k'];
        return (n < 0 ? '-' : '') + compactFormat.format(rounded / scale[0]) + scale[1];
    }

    function formatTokensExact(value) {
        var n = toNumber(value);
        if (n === null) return 'Not available';
        n = Math.round(n);
        return exactFormat.format(n) + (n === 1 ? ' token' : ' tokens');
    }

    function escapeText(s) {
        return String(s).replace(/[&<>"']/g, function (c) {
            return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
        });
    }

    /* Exact count as read by assistive technology: the number, plus the unit only
       when the visible text carries it, so "1,27m tokens" is not read "... tokens tokens". */
    function spokenTokens(value, unit) {
        var n = toNumber(value);
        if (n === null) return 'Not available';
        return exactFormat.format(Math.round(n)) + (unit ? (Math.round(n) === 1 ? ' token' : ' tokens') : '');
    }

    /* HTML for a token count: compact text on screen, the exact count in the tooltip
       and, for screen readers, in place of the compact text (aria-label is not
       allowed on a plain span). opts.unit appends " tokens" to the visible text. */
    function tokenHtml(value, opts) {
        var unit = !!(opts && opts.unit);
        var text = formatTokens(value) + (unit ? ' tokens' : '');
        return '<span class="tok" title="' + escapeText(formatTokensExact(value)) + '">' +
            '<span aria-hidden="true">' + escapeText(text) + '</span>' +
            '<span class="sr-only">' + escapeText(spokenTokens(value, unit)) + '</span></span>';
    }

    /* Same, as a DOM node. */
    function tokenNode(value, opts) {
        var unit = !!(opts && opts.unit);
        var node = document.createElement('span');
        node.className = 'tok';
        node.title = formatTokensExact(value);
        var shown = document.createElement('span');
        shown.setAttribute('aria-hidden', 'true');
        shown.textContent = formatTokens(value) + (unit ? ' tokens' : '');
        var spoken = document.createElement('span');
        spoken.className = 'sr-only';
        spoken.textContent = spokenTokens(value, unit);
        node.append(shown, spoken);
        return node;
    }

    global.formatTokens = formatTokens;
    global.formatTokensExact = formatTokensExact;
    global.tokenHtml = tokenHtml;
    global.tokenNode = tokenNode;
})(window);
