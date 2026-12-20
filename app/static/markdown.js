// Safe DOM Markdown renderer for Majelis Muse Studio v5.0
// Builds strictly DOM nodes via document.createElement and textContent.

function safeExternalUrl(raw) {
    const candidate = /^www\./i.test(raw) ? `https://${raw}` : raw;
    try {
        const u = new URL(candidate);
        if (u.protocol !== "http:" && u.protocol !== "https:") return "";
        return u.href;
    } catch {
        return "";
    }
}

function splitTrailingPunct(urlText) {
    let url = urlText;
    let tail = "";
    while (url.length > 0) {
        const ch = url[url.length - 1];
        if (/[.,;:!?'"”’]/.test(ch)) {
            tail = ch + tail;
            url = url.slice(0, -1);
            continue;
        }
        if (ch === ")" || ch === "]") {
            const open = ch === ")" ? "(" : "[";
            const opens = url.split(open).length - 1;
            const closes = url.split(ch).length - 1;
            if (closes > opens) {
                tail = ch + tail;
                url = url.slice(0, -1);
                continue;
            }
        }
        break;
    }
    return { url, tail };
}

function makeExternalAnchor(label, rawUrl) {
    const href = safeExternalUrl(rawUrl);
    if (!href) return document.createTextNode(label);
    const a = document.createElement("a");
    a.className = "md-link";
    a.textContent = label;
    a.href = href;
    a.target = "_blank";
    a.rel = "noopener noreferrer";
    return a;
}

function appendInline(parent, text) {
    const tokenRe = /(`[^`]+`|\[[^\]]+\]\(https?:\/\/[^\s)]+\)|https?:\/\/[^\s<>]+|www\.[^\s<>]+|\*\*[^*]+\*\*|\*[^*]+\*)/g;
    let last = 0;
    let m;
    while ((m = tokenRe.exec(text)) !== null) {
        if (m.index > last) parent.append(document.createTextNode(text.slice(last, m.index)));
        const tok = m[0];
        if (tok.startsWith("`")) {
            const code = document.createElement("code");
            code.className = "md-inline-code mono";
            code.textContent = tok.slice(1, -1);
            parent.append(code);
        } else if (tok.startsWith("[")) {
            const m2 = tok.match(/^\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)$/);
            if (m2) parent.append(makeExternalAnchor(m2[1], m2[2]));
            else parent.append(document.createTextNode(tok));
        } else if (/^(?:https?:\/\/|www\.)/i.test(tok)) {
            const { url, tail } = splitTrailingPunct(tok);
            parent.append(makeExternalAnchor(url, url));
            if (tail) parent.append(document.createTextNode(tail));
        } else if (tok.startsWith("**")) {
            const strong = document.createElement("strong");
            appendInline(strong, tok.slice(2, -2));
            parent.append(strong);
        } else {
            const em = document.createElement("em");
            appendInline(em, tok.slice(1, -1));
            parent.append(em);
        }
        last = tokenRe.lastIndex;
    }
    if (last < text.length) parent.append(document.createTextNode(text.slice(last)));
}

function buildCodeBlock(lang, codeText) {
    const wrap = document.createElement("div");
    wrap.className = "md-code-wrap";
    const head = document.createElement("div");
    head.className = "md-code-head";
    const tag = document.createElement("span");
    tag.className = "mono";
    tag.textContent = lang || "kode";
    const copyBtn = document.createElement("button");
    copyBtn.type = "button";
    copyBtn.className = "md-copy-btn";
    copyBtn.textContent = "Salin";
    copyBtn.addEventListener("click", async () => {
        try {
            await navigator.clipboard.writeText(codeText);
            copyBtn.textContent = "Tersalin";
            setTimeout(() => { copyBtn.textContent = "Salin"; }, 1600);
        } catch {
            copyBtn.textContent = "Gagal";
        }
    });
    head.append(tag, copyBtn);
    const pre = document.createElement("pre");
    pre.className = "md-pre mono";
    const code = document.createElement("code");
    code.textContent = codeText;
    pre.append(code);
    wrap.append(head, pre);
    return wrap;
}

function consumeList(lines, start, pattern, tag) {
    const list = document.createElement(tag);
    list.className = "md-list";
    let i = start;
    while (i < lines.length && pattern.test(lines[i])) {
        const li = document.createElement("li");
        appendInline(li, lines[i].replace(pattern, ""));
        list.append(li);
        i += 1;
    }
    return { node: list, next: i };
}

function consumeCode(lines, start) {
    const lang = lines[start].trim().slice(3).trim();
    const buf = [];
    let i = start + 1;
    while (i < lines.length && !lines[i].trim().startsWith("```")) {
        buf.push(lines[i]);
        i += 1;
    }
    return { node: buildCodeBlock(lang, buf.join("\n")), next: Math.min(i + 1, lines.length) };
}

function isBlockStart(line) {
    return line.trim().startsWith("```") || /^(#{1,3})\s+/.test(line)
        || /^\s*([-*]|\d+\.)\s+/.test(line) || /^>\s?/.test(line)
        || /^\|.*\|$/.test(line.trim());
}

function consumeQuote(lines, start) {
    const q = document.createElement("blockquote");
    q.className = "md-quote";
    let i = start;
    while (i < lines.length && /^>\s?/.test(lines[i])) {
        const p = document.createElement("p");
        appendInline(p, lines[i].replace(/^>\s?/, ""));
        q.append(p);
        i += 1;
    }
    return { node: q, next: i };
}

function consumeTable(lines, start) {
    const rows = [];
    let i = start;
    while (i < lines.length && /^\|.*\|$/.test(lines[i].trim())) {
        rows.push(lines[i].trim().slice(1, -1).split("|").map((c) => c.trim()));
        i += 1;
    }
    const table = document.createElement("table");
    table.className = "md-table";
    rows.forEach((cells, r) => {
        if (r === 1 && cells.every((c) => /^:?-{2,}:?$/.test(c))) return;
        const tr = document.createElement("tr");
        cells.forEach((cell) => {
            const td = document.createElement(r === 0 ? "th" : "td");
            appendInline(td, cell);
            tr.append(td);
        });
        table.append(tr);
    });
    return { node: table, next: i };
}

function consumeParagraph(lines, start) {
    const p = document.createElement("p");
    p.className = "md-p";
    let i = start;
    let first = true;
    while (i < lines.length && lines[i].trim() && !isBlockStart(lines[i])) {
        if (!first) p.append(document.createElement("br"));
        appendInline(p, lines[i]);
        first = false;
        i += 1;
    }
    return { node: p, next: i };
}

export function renderMarkdownDOM(rawText) {
    const frag = document.createDocumentFragment();
    const cleaned = String(rawText || "").replace(/\r\n/g, "\n").replace(/\[\[hatch_widget:[^\]]+\]\]/g, "").replace(/\n{3,}/g, "\n\n").trim();
    const lines = cleaned.split("\n");
    let i = 0;

    while (i < lines.length) {
        const line = lines[i];
        if (!line.trim()) { i += 1; continue; }
        if (line.trim().startsWith("```")) {
            const res = consumeCode(lines, i);
            frag.append(res.node); i = res.next; continue;
        }
        if (/^>\s?/.test(line)) {
            const res = consumeQuote(lines, i);
            frag.append(res.node); i = res.next; continue;
        }
        if (/^\|.*\|$/.test(line.trim())) {
            const res = consumeTable(lines, i);
            frag.append(res.node); i = res.next; continue;
        }
        const heading = line.match(/^(#{1,3})\s+(.+)$/);
        if (heading) {
            const h = document.createElement(heading[1].length === 1 ? "h4" : "h5");
            h.className = "md-h";
            appendInline(h, heading[2]);
            frag.append(h); i += 1; continue;
        }
        if (/^\s*[-*]\s+/.test(line)) {
            const res = consumeList(lines, i, /^\s*[-*]\s+/, "ul");
            frag.append(res.node); i = res.next; continue;
        }
        if (/^\s*\d+\.\s+/.test(line)) {
            const res = consumeList(lines, i, /^\s*\d+\.\s+/, "ol");
            frag.append(res.node); i = res.next; continue;
        }
        const res = consumeParagraph(lines, i);
        frag.append(res.node); i = res.next;
    }
    return frag;
}
