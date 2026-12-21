/* LAV-121: requests and assistant text as Markdown, built node by node.
   marked (vendor/marked.min.js, served locally) supplies GFM tokens only. Its
   HTML output is never used, and no transcript text reaches innerHTML: every
   node comes from the allowlist below, with textContent. Raw HTML stays
   literal text, images are never loaded, and only explicit http(s) links are
   navigable. Any failure (no lexer, oversized or too deeply nested input)
   keeps the original text. */
(function (global) {
    'use strict';
    var MAX_SOURCE = 131072;   // characters
    var MAX_NODES = 12000;
    var MAX_DEPTH = 32;

    function webDestination(href) {
        if (!/^https?:\/\//i.test(href) || /[\u0000-\u0020\\\u007f]/.test(href)) return null;
        try {
            var url = new URL(href);
            if (!url.username && !url.password && url.hostname) return url.href;
        } catch (_) { /* malformed: stays inert */ }
        return null;
    }

    var ENTITIES = { lt: '<', gt: '>', amp: '&', quot: '"', apos: "'", nbsp: '\u00a0' };
    function readEntities(text) {
        return String(text).replace(/&(lt|gt|amp|quot|apos|nbsp|#\d{1,7}|#x[\da-f]{1,6});/gi, function (raw, key) {
            if (key[0] !== '#') return ENTITIES[key.toLowerCase()];
            var n = Number(key.slice(1).replace(/^x/i, '0x'));
            return n > 0 && n <= 0x10ffff && !(n >= 0xd800 && n <= 0xdfff) ? String.fromCodePoint(n) : raw;
        });
    }

    function plain(text, root) {
        root.className = 'tx-plain';
        root.textContent = text;
        return root;
    }

    function renderMarkdown(text) {
        var source = String(text == null ? '' : text);
        var root = document.createElement('div');
        root.className = 'tx-md';
        var lexer = global.marked && typeof global.marked.lexer === 'function' ? global.marked.lexer : null;
        if (!lexer || source.length > MAX_SOURCE) return plain(source, root);
        var budget = MAX_NODES;

        function element(parent, tag, content) {
            if (--budget < 0) throw new RangeError('markdown: too many nodes');
            var node = document.createElement(tag);
            if (content !== undefined) node.textContent = content;
            parent.appendChild(node);
            return node;
        }
        function table(parent, token, depth) {
            var wrap = element(parent, 'div');
            wrap.className = 'tx-md-table';
            wrap.tabIndex = 0;
            wrap.setAttribute('role', 'region');
            wrap.setAttribute('aria-label', 'Table');
            var grid = element(wrap, 'table');
            function row(section, cells, heading) {
                var tr = element(section, 'tr');
                cells.forEach(function (cell) {
                    var node = element(tr, heading ? 'th' : 'td');
                    if (heading) node.scope = 'col';
                    if (cell.align === 'right' || cell.align === 'center') node.className = 'tx-md-' + cell.align;
                    render(node, cell.tokens || [], depth + 1);
                });
            }
            row(element(grid, 'thead'), token.header || [], true);
            var body = element(grid, 'tbody');
            (token.rows || []).forEach(function (cells) { row(body, cells, false); });
        }
        function render(parent, tokens, depth) {
            if (depth > MAX_DEPTH) throw new RangeError('markdown: too deep');
            tokens.forEach(function (token) {
                var nested = function (node) { render(node, token.tokens || [], depth + 1); };
                switch (token.type) {
                    case 'space': case 'def': break;
                    case 'text':
                        if (token.tokens) nested(parent);
                        else parent.appendChild(document.createTextNode(readEntities(token.text)));
                        break;
                    case 'escape': parent.appendChild(document.createTextNode(token.text)); break;
                    case 'paragraph': nested(element(parent, 'p')); break;
                    case 'heading': nested(element(parent, 'h' + Math.min(6, token.depth + 3))); break;
                    case 'strong': case 'em': case 'del': case 'blockquote':
                        nested(element(parent, token.type)); break;
                    case 'hr': case 'br': element(parent, token.type); break;
                    case 'codespan': element(parent, 'code', token.text); break;
                    case 'code': element(element(parent, 'pre'), 'code', token.text); break;
                    case 'table': table(parent, token, depth); break;
                    case 'list': {
                        var list = element(parent, token.ordered ? 'ol' : 'ul');
                        var start = Number(token.start);
                        if (token.ordered && Number.isInteger(start) && start !== 1) list.start = start;
                        (token.items || []).forEach(function (item) {
                            var li = element(list, 'li');
                            if (item.task) li.appendChild(document.createTextNode(item.checked ? '\u2611 ' : '\u2610 '));
                            render(li, item.tokens || [], depth + 1);
                        });
                        break;
                    }
                    case 'link': {
                        var href = readEntities(token.href || '');
                        var safe = webDestination(href);
                        if (safe) {
                            var a = element(parent, 'a');
                            a.href = safe;
                            a.target = '_blank';
                            a.rel = 'noopener noreferrer';
                            a.referrerPolicy = 'no-referrer';
                            a.title = href;
                            nested(a);
                        } else {
                            // A local path or anchor has no base in the viewer: readable, never requested.
                            var ref = element(parent, 'code');
                            ref.className = 'tx-md-ref';
                            ref.title = href;
                            nested(ref);
                        }
                        break;
                    }
                    case 'image':
                        element(parent, 'span', '[image' + (token.text ? ': ' + token.text : '') + ']').className = 'tx-md-image';
                        break;
                    case 'html':
                        // raw HTML is shown as its source text, never parsed as markup
                        if (token.block) element(parent, 'p', token.text || token.raw || '').className = 'tx-md-raw';
                        else parent.appendChild(document.createTextNode(token.text || token.raw || ''));
                        break;
                    default:
                        // anything unknown: the source text, never markup
                        parent.appendChild(document.createTextNode(token.raw != null ? token.raw : (token.text || '')));
                }
            });
        }
        try {
            render(root, lexer(source, { gfm: true, breaks: true }), 0);
        } catch (_) {
            root.textContent = '';
            return plain(source, root);
        }
        return root;
    }

    global.renderMarkdown = renderMarkdown;
})(window);
