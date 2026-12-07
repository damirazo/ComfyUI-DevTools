import { app } from "../../scripts/app.js";

const css = document.createElement("link");
css.rel = "stylesheet";
css.href = new URL("./devtools.css", import.meta.url).href;
document.head.append(css);

function element(tag, text, parent, cls) {
    const el = document.createElement(tag);
    if (text != null) el.textContent = text;
    if (cls) el.className = cls;
    parent.append(el);
    return el;
}

const icons = {
    branch: "M5 8v8m0-8a3 3 0 1 0 0-6 3 3 0 1 0 0 6Zm0 0c0 6 5 10 11 10m3 3a3 3 0 1 0 0-6 3 3 0 1 0 0 6Z",
    critical: "M12 2a10 10 0 1 0 0 20 10 10 0 1 0 0-20Zm0 5v6m0 4v.1",
    major: "M10.3 4a2 2 0 0 1 3.4 0l8 14a2 2 0 0 1-1.7 3H4a2 2 0 0 1-1.7-3ZM12 9v4m0 4v.1",
    info: "M12 2a10 10 0 1 0 0 20 10 10 0 1 0 0-20Zm0 9v6m0-10v.1",
    down: "m5 9 7 7 7-7",
    copy: "M9 8V5a2 2 0 0 1 2-2h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2h-3M5 9h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-8a2 2 0 0 1 2-2Z",
    filters: "M3 7h4m4 0h10M3 17h10m4 0h4M7 7a2 2 0 1 0 4 0 2 2 0 1 0-4 0Zm6 10a2 2 0 1 0 4 0 2 2 0 1 0-4 0Z",
};

function icon(parent, name) {
    const ns = "http://www.w3.org/2000/svg";
    const svg = document.createElementNS(ns, "svg");
    svg.setAttribute("viewBox", "0 0 24 24");
    svg.setAttribute("aria-hidden", "true");
    const path = document.createElementNS(ns, "path");
    path.setAttribute("d", icons[name] ?? icons.major);
    svg.append(path);
    parent.append(svg);
}

function copy(parent, label, text) {
    const button = element("button", null, parent);
    icon(button, "copy");
    const caption = element("span", label, button);
    button.onclick = async () => {
        try {
            await navigator.clipboard.writeText(text);
            caption.textContent = "Скопировано";
            setTimeout(() => caption.textContent = label, 1200);
        } catch {
            const field = element("textarea", text, parent);
            field.select();
            field.onblur = () => field.remove();
        }
    };
}

function selector(parent, label, options, placeholder = label) {
    const select = element("select", null, parent);
    select.setAttribute("aria-label", label);
    select.add(new Option(placeholder, ""));
    for (const [value, title] of options) select.add(new Option(title, value));
    return select;
}

const levels = {critical: "Critical", major: "Major", minor: "Minor", info: "Info"};
const statuses = {
    PASSED: "Passed", CHANGES_REQUESTED: "Changes requested",
    NEEDS_HUMAN_REVIEW: "Needs human review", INCOMPLETE: "Incomplete", ERROR: "Error",
};
const providers = {github: "GitHub", gitlab: "GitLab", local: "Git", fixture: "Демо"};
const validation = {verified: "Ссылка проверена", unverified: "Ссылка не проверена", rejected: "Ссылка отклонена"};

function finding(parent, item) {
    const row = element("details", null, parent, "dt-issue");
    row.dataset.level = item.severity;
    const summary = element("summary", null, row);
    icon(summary, item.severity);
    const title = element("div", null, summary);
    element("b", item.title, title);
    const loc = item.location;
    const lines = loc && (loc.start_line === loc.end_line ? loc.start_line : loc.start_line + "–" + loc.end_line);
    const ref = loc ? loc.file + ":" + lines + (loc.side === "old" ? " (до)" : "") : item.category;
    element("div", levels[item.severity] + " · " + ref, title, "dt-muted");
    icon(summary, "down");
    element("p", item.description, row);
    if (item.evidence) element("pre", item.evidence, row);
    if (item.suggestion) {
        element("b", "Рекомендация", row);
        element("p", item.suggestion, row);
    }
    const footer = element("div", null, row, "dt-line dt-muted");
    const sources = item.sources.map(s => s.replace("llm/", "LLM · ").replace("static_analysis/", "").replace(/\borm\b/g, "ORM"));
    element("span", [...sources, item.category, validation[item.validation_status]].filter(Boolean).join(" · "), footer);
    copy(footer, "Копировать", JSON.stringify(item, null, 2));
}

function dashboard(root, message) {
    const raw = message.report[0];
    const report = JSON.parse(raw);
    const {results, gate, files, counts, categories, number, repository} = report;
    const issues = results.findings;
    const provider = report.provider || (repository === "DEMO/orders" ? "fixture" : "");
    const header = element("header", null, root, "dt-line");
    icon(header, "branch");
    const heading = element("div", null, header);
    element("b", "DevTools Review Dashboard", heading);
    const request = provider === "gitlab" ? "MR !" : provider === "github" ? "PR #" : "#";
    const subtitle = [providers[provider], repository, number ? request + number : "", provider === "fixture" ? report.head : ""];
    element("div", subtitle.filter(Boolean).join(" · "), heading, "dt-muted").title = report.title;
    const badge = element("strong", statuses[gate.status] ?? gate.status, header, "dt-badge");
    badge.dataset.status = gate.status;
    badge.title = gate.reason;

    const failures = results.runs.filter(run => ["error", "unavailable", "incomplete"].includes(run.status));
    const partial = failures.length > 0 || ["ERROR", "INCOMPLETE"].includes(gate.status);
    if (partial) {
        const notice = element("section", null, root, "dt-failure");
        notice.setAttribute("role", "alert");
        element("b", "Проверка не завершена", notice);
        if (!failures.length) element("div", results.warnings[0] || gate.reason, notice);
        for (const run of failures) {
            const label = run.source === "llm" ? "AI Reviewer" : "Static Analyzer";
            const errors = run.errors.map(error => error === "Rate limit reached, retry later"
                ? "Достигнут лимит API. Проверьте квоту и частоту запросов." : error);
            element("div", label + " · " + run.reviewer + " — " + (errors.join(" · ") || run.status), notice);
        }
    }
    const counters = element("div", null, root, "dt-counts");
    const toolbar = element("div", null, root, "dt-line dt-toolbar");
    element("b", "Замечания", toolbar);
    const visibleCount = element("span", "", toolbar, "dt-muted");
    const extra = element("button", null, toolbar, "dt-toggle");
    extra.title = "Фильтры и сортировка";
    extra.setAttribute("aria-label", extra.title);
    extra.setAttribute("aria-expanded", "false");
    icon(extra, "filters");
    const severity = selector(toolbar, "Важность", Object.entries(levels), "Все");
    const tools = element("div", null, root, "dt-tools");
    tools.hidden = true;
    extra.onclick = () => {
        tools.hidden = !tools.hidden;
        extra.setAttribute("aria-expanded", String(!tools.hidden));
    };
    const category = selector(tools, "Категория", Object.entries(categories).map(([k,n]) => [k,k+" ("+n+")"]));
    const file = selector(tools, "Файл", [...new Set(issues.map(i => i.location?.file).filter(Boolean))].map(p => [p,p]));
    const order = selector(tools, "Сортировка", [["file","Файл и строка"],["category","Категория"]], "По важности");
    const reset = element("button", "Сбросить", tools);
    reset.onclick = () => {
        for (const control of [severity, category, file, order]) control.value = "";
        update();
    };
    const list = element("div", null, root, "dt-list");
    for (const [key,label] of Object.entries(levels)) {
        const counter = element("button", null, counters);
        counter.dataset.level = key;
        element("strong", counts[key] ?? 0, counter);
        element("span", label, counter);
        counter.onclick = () => {
            severity.value = severity.value === key ? "" : key;
            update();
        };
    }
    function update() {
        const visible = issues.filter(i => (!severity.value || i.severity === severity.value)
            && (!category.value || i.category === category.value)
            && (!file.value || i.location?.file === file.value));
        const key = i => order.value === "category" ? i.category : (i.location?.file ?? "");
        const rank = Object.keys(levels);
        visible.sort((a,b) => order.value ? key(a).localeCompare(key(b)) ||
            (a.location?.start_line ?? 0) - (b.location?.start_line ?? 0) :
            rank.indexOf(a.severity) - rank.indexOf(b.severity));
        for (const counter of counters.children) counter.setAttribute("aria-pressed", String(severity.value === counter.dataset.level));
        visibleCount.textContent = visible.length === issues.length ? "" : visible.length + " из " + issues.length;
        list.replaceChildren();
        if (!visible.length) {
            const empty = partial ? "Нет замечаний от завершённых проверок. Результат неполный." : "Замечаний нет.";
            element("p", issues.length ? "По этим фильтрам замечаний нет." : empty, list, "dt-muted");
        }
        for (const item of visible) finding(list, item);
    }
    severity.onchange = tools.onchange = update;
    update();

    const completed = results.runs.filter(r => r.status === "success");
    const covered = new Set(completed.flatMap(r => [...Object.keys(r.ranges), ...Object.keys(r.old_ranges ?? {}), ...(r.context_files ?? [])]));
    const seconds = results.runs.reduce((sum, run) => sum + run.seconds, 0);
    const footer = element("footer", null, root);
    const stats = [
        ["Файлов", files.filter(p => covered.has(p)).length + "/" + files.length, "Файлы в успешных проверках / изменённые файлы"],
        ["Ревьюеров", completed.length + "/" + results.runs.length, "Успешные проверки / все проверки, включая анализаторы"],
        ["Время", report.execution_included === false ? "—" : seconds.toFixed(2) + " с", "Суммарное время проверок"],
    ];
    for (const [label,value,tip] of stats) {
        const stat = element("div", null, footer);
        stat.title = tip;
        element("span", label, stat, "dt-muted");
        element("b", value, stat);
    }
    if (provider === "fixture") element("p", "Демонстрационный проект · " + report.title, root, "dt-muted");
    for (const warning of results.warnings) element("p", warning, root, "dt-warning");
    const coverage = element("details", null, root, "dt-more");
    element("summary", "Подробности проверки", coverage);
    element("p", report.title + " · " + report.head, coverage);
    element("p", gate.reason, coverage);
    element("p", Object.entries(categories).map(([k,n]) => k+" "+n).join(" · "), coverage);
    element("pre", files.join("\n"), coverage);
    for (const run of results.runs) {
        const models = [...new Set(run.metrics.map(m => m.model))].join(", ");
        const duration = report.execution_included === false ? "" : run.seconds.toFixed(2)+" с";
        element("p", [run.reviewer, run.status, models, duration, ...run.errors].filter(Boolean).join(" · "), coverage);
    }
    element("pre", JSON.stringify(report.stats, null, 2), coverage);
    const actions = element("div", null, root, "dt-tools");
    copy(actions, "Markdown", message.markdown[0]);
    copy(actions, "JSON", raw);
    const details = element("details", null, root, "dt-more");
    element("summary", "Исходный JSON", details);
    element("pre", JSON.stringify(report, null, 2), details);
}

function comparison(root, raw) {
    const {head, preset, rows, reference} = JSON.parse(raw);
    const header = element("header", null, root, "dt-line");
    icon(header, "branch");
    const title = element("div", null, header);
    element("b", "Сравнение моделей", title);
    element("div", preset + " · " + head.slice(0, 12), title, "dt-muted").title = head;
    copy(header, "JSON", raw);
    const scroll = element("div", null, root, "dt-grid-scroll");
    const table = element("table", null, scroll);
    const labels = ["Модель", "Эталон", "Ссылки", "Без подтвержд.", "JSON", "Время, с", "Ток/с", "VRAM, МиБ"];
    const tr = element("tr", null, element("thead", null, table));
    for (const label of labels) element("th", label, tr);
    const body = element("tbody", null, table);
    const marks = {success:"Завершено", error:"Ошибка", incomplete:"Неполно", disabled:"Отключено"};
    const failures = rows.filter(r => r.status !== "success");
    for (const row of rows) {
        const line = element("tr", null, body);
        const cell = element("td", null, line);
        element("b", row.model, cell);
        const ok = row.status === "success";
        const status = row.warnings.length && ok ? "Есть ограничения" : marks[row.status] ?? row.status;
        element("div", status, cell, ok ? "dt-muted" : "dt-bad");
        const count = row.findings.length;
        const verified = row.findings.filter(f => f.validation_status === "verified").length;
        const values = [
            row.matches ? row.matches.length + "/" + reference.length : null,
            ok ? verified + "/" + count : null, ok ? count - verified : null,
            row.schema_valid == null ? null : row.schema_valid ? "Да" : "Нет",
            row.seconds.toFixed(2), row.tokens_per_second, row.gpu_peak_mib,
        ];
        for (const value of values) element("td", value ?? "—", line);
    }
    if (failures.length) {
        const box = element("section", null, root, "dt-failure");
        element("b", "Не завершено проверок · " + failures.length, box);
        for (const row of failures) element("div", row.model + " — " + (row.errors.join(" · ") || row.status), box);
        if (failures.some(row => row.provider === "lm_studio")) {
            element("div", "Проверьте сервер LM Studio, идентификатор модели, контекст и тайм-аут.", box);
        }
    }
    element("p", reference.length
        ? "Эталон — совпадения по теме и проверенной строке. Ссылка на код не доказывает вывод модели."
        : "Для этого коммита нет эталона. Доступны проверка ссылок и метрики.", root, "dt-muted");
    for (const row of rows) {
        const card = element("details", null, root, "dt-model");
        element("summary", row.model + " · " + (row.status === "success" ? "Замечания: " + row.findings.length : marks[row.status]), card);
        element("p", [row.provider, ...new Set(row.modes), "Выходных токенов: " + (row.output_tokens ?? "—")].join(" · "), card, "dt-muted");
        for (const warning of row.warnings) element("p", warning, card, "dt-warning");
        if (row.matches) {
            for (const item of reference) element("div", (row.matches.includes(item) ? "✓  " : "—  ") + item, card);
        }
        const list = element("div", null, card, "dt-list");
        for (const issue of row.findings) finding(list, issue);
    }
    element("p", "Ток/с учитывает полное время запросов. VRAM — наблюдаемый пик всей GPU 0. Прочерк означает отсутствие данных.", root, "dt-muted");
}

function dynamic(node, type) {
    const field = name => node.widgets?.find(w => w.name === name);
    const control = field(type === "DevToolsReviewer" ? "preset" : "provider");
    if (!control) return;
    const original = new Map(node.widgets.map(w => [w, [w.type, w.computeSize]]));
    function update() {
        const v = control.value;
        let hidden = [];
        if (type === "DevToolsGit") {
            if (v === "fixture") hidden = ["local_path","timeout","base_url","max_retries","token_env_var"];
            else if (v === "local") hidden = ["base_url","repository","max_retries","token_env_var"];
            else hidden = ["local_path"];
        } else if (type === "DevToolsLLM" && v === "fixture") {
            hidden = node.widgets.filter(w => !["provider","context_budget"].includes(w.name)).map(w => w.name);
        } else if (type === "DevToolsReviewer" && v !== "custom") hidden = ["custom"];
        for (const [w, [widgetType, size]] of original) {
            const hide = hidden.includes(w.name);
            w.hidden = hide;
            w.type = hide ? "hidden" : widgetType;
            w.computeSize = hide ? () => [0, -4] : size;
            if (w.inputEl) w.inputEl.hidden = hide;
        }
        node.setSize([node.size[0], node.computeSize()[1]]);
        node.setDirtyCanvas(true, true);
    }
    const callback = control.callback;
    control.callback = function(...args) { callback?.apply(this,args); update(); };
    const configure = node.onConfigure;
    node.onConfigure = function(...args) { configure?.apply(this,args); queueMicrotask(update); };
    queueMicrotask(update);
}

const colors = {Providers:"#515962", Repository:"#26577a", Context:"#176862",
    Reviewers:"#624789", Analyzers:"#386444", Logic:"#995326", Reporting:"#505464"};
app.registerExtension({
    name: "DevTools.Review",
    nodeCreated(node) {
        const type = node.comfyClass ?? node.type;
        if (!type?.startsWith("DevTools")) return;
        const group = node.constructor.category?.split("/").at(-1);
        node.color = colors[group] ?? "#495464";
        if (["DevToolsGit","DevToolsLLM","DevToolsReviewer"].includes(type)) dynamic(node,type);
        const inspector = type === "DevToolsInspector";
        const reviewer = type === "DevToolsReviewer";
        const compare = type === "DevToolsComparison";
        if (!inspector && !reviewer && !compare && type !== "DevToolsDashboard") return;
        let panel;
        if (!reviewer) {
            panel = document.createElement("section");
            panel.className = inspector ? "dt-review" : "dt-review dt-dashboard";
            panel.textContent = "Запустите граф, чтобы увидеть результаты.";
            panel.addEventListener("wheel", e => e.stopPropagation());
            node.addDOMWidget("review", "DEVTOOLS_VIEW", panel, {serialize:false, hideOnZoom:false});
            node.setSize(compare ? [1040, 990] : [inspector ? 460 : 780, inspector ? 380 : 890]);
        }
        const previous = node.onExecuted;
        node.onExecuted = function(message) {
            previous?.apply(this, arguments);
            if (reviewer) { node.title = message.summary[0]; return; }
            panel.replaceChildren();
            if (compare) return comparison(panel, message.comparison[0]);
            if (!inspector) return dashboard(panel, message);
            element("b", message.bytes[0] + " bytes", panel);
            copy(panel,"Copy",message.text[0]);
            element("pre",message.text[0],panel);
        };
    }
});


