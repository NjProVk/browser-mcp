(kind, limit) => {
    const tests = ['data-testid', 'data-test-id', 'data-qa', 'data-id', 'data-cy',
                   'data-test', 'test-id', 'data-e2e'];
    const semantic = ['aria-label', 'name', 'placeholder', 'title', 'alt', 'role', 'type'];
    const dynamic = /\d{4,}|:r[\da-z]+:|^(mat-|rc-|ant-|chakra-|css-|style-|sc-)|_ngcontent|^[\da-f]{8}-[\da-f]{4}|_[a-z\d]{5,}_[a-z\d]+/i;
    function literal(text) {
        if (!text.includes("'")) return "'" + text + "'";
        if (!text.includes('"')) return '"' + text + '"';
        return 'concat(' + text.split("'").map(part => "'" + part + "'").join(', "\'", ') + ')';
    }

    function tagName(el) {
        return el.namespaceURI === 'http://www.w3.org/1999/xhtml'
            ? el.localName : '*[local-name()=' + literal(el.localName) + ']';
    }

    function unique(el, xpath) {
        const result = document.evaluate(xpath, document, null, XPathResult.ORDERED_NODE_SNAPSHOT_TYPE);
        return result.snapshotLength === 1 && result.snapshotItem(0) === el;
    }

    function attrPath(el, names) {
        for (const name of names) {
            const value = el.getAttribute(name);
            if (!value || dynamic.test(value)) continue;
            const path = '//' + tagName(el) + '[@' + name + '=' + literal(value) + ']';
            if (unique(el, path)) return path;
        }
        return '';
    }

    function xpath(el) {
        let path = attrPath(el, [...tests, 'id', ...semantic]);
        if (path) return path;
        const text = el.textContent.trim().replace(/\s+/g, ' ');
        if (text && text.length < 60) {
            path = '//' + tagName(el) + '[normalize-space()=' + literal(text) + ']';
            if (unique(el, path)) return path;
        }
        for (const cls of el.classList) {
            if (dynamic.test(cls) || /^(active|disabled|selected|hover|focus|show|hide|open|is-|has-)/i.test(cls)) continue;
            path = '//' + tagName(el) + "[contains(concat(' ', normalize-space(@class), ' '), " + literal(' ' + cls + ' ') + ')]';
            if (unique(el, path)) return path;
        }
        const parts = [];
        for (let node = el; node; node = node.parentElement) {
            const anchor = node !== el && attrPath(node, ['id', ...tests]);
            if (anchor) return anchor + '/' + parts.join('/');
            let index = 1;
            for (let prev = node.previousElementSibling; prev; prev = prev.previousElementSibling) {
                if (prev.namespaceURI === node.namespaceURI && prev.localName === node.localName) index++;
            }
            parts.unshift(tagName(node) + '[' + index + ']');
        }
        return '/' + parts.join('/');
    }

    const label = el => (el.labels?.[0]?.innerText || el.closest('label')?.innerText || '').trim();
    const base = el => ({tag: el.localName, selector: 'xpath:' + xpath(el)});
    if (kind === 'interactive') {
        const standard = 'a[href],button,input,select,textarea,[role="button"],[role="link"],[role="checkbox"],[role="tab"],[role="menuitem"],[role="option"],[role="switch"],[onclick],[tabindex]:not([tabindex="-1"]),[contenteditable="true"]';
        const found = new Set(document.querySelectorAll(standard));
        for (const el of document.querySelectorAll('div,span,svg,li,p,td')) {
            if (getComputedStyle(el).cursor === 'pointer') found.add(el);
        }
        const rows = [];
        for (const el of found) {
            if (!el.checkVisibility({checkOpacity: true, checkVisibilityCSS: true})) continue;
            const rect = el.getBoundingClientRect();
            if (!rect.width || !rect.height) continue;
            let text = (el.innerText || el.textContent || el.placeholder || el.getAttribute('aria-label') || el.getAttribute('title') || '').trim().replace(/\s+/g, ' ');
            if (text.length > 60) text = text.slice(0, 60) + '...';
            rows.push({...base(el), text, label: label(el), type: el.getAttribute('type') || el.getAttribute('role') || '',
                       name: el.getAttribute('name') || '', placeholder: el.placeholder || '',
                       value: ['input','textarea'].includes(el.localName) ? el.value : ''});
            if (rows.length >= limit) break;
        }
        return rows;
    }

    const query = {inputs: 'input:not([type="hidden"],[type="submit"],[type="button"]),textarea,select',
                   buttons: 'button,input[type="submit"],input[type="button"],[role="button"]',
                   links: 'a[href]', images: 'img'};
    const result = [];
    const truncateSrc = src => src.length > 150 && src.startsWith('data:image')
        ? src.slice(0, 50) + '...[base64_truncated]' : src;
    for (const el of document.querySelectorAll(query[kind])) {
        if (result.length >= limit) break;
        const aria = el.getAttribute('aria-label') || '';
        let fields;
        if (kind === 'inputs') {
            fields = {type: el.getAttribute('type') || 'text', name_attr: el.name || '', label_text: label(el) || aria,
                      placeholder: el.placeholder || '', value: el.value || ''};
        } else if (kind === 'buttons') {
            fields = {text: (el.innerText || el.value || aria).trim(),
                      type: el.getAttribute('type') || el.getAttribute('role') || ''};
        } else if (kind === 'links') {
            if (el.protocol === 'javascript:') continue;
            fields = {text: (el.innerText || aria).trim(), href: el.href};
        } else {
            const src = el.currentSrc || el.src || el.getAttribute('data-src') || el.srcset;
            if (!src) continue;
            fields = {src: truncateSrc(src), alt: (el.alt || el.title || '').trim(), is_background: false};
        }
        result.push({...base(el), ...fields});
    }
    if (kind === 'images' && result.length < limit) {
        for (const el of document.querySelectorAll('*')) {
            const match = getComputedStyle(el).backgroundImage.match(/url\((?:"([^"]*)"|'([^']*)'|([^)]*))\)/);
            if (!match) continue;
            result.push({...base(el), src: truncateSrc(match[1] ?? match[2] ?? match[3]),
                         alt: (el.getAttribute('aria-label') || el.title || '').trim(), is_background: true});
            if (result.length >= limit) break;
        }
    }
    return result;
}
