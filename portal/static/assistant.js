import {connections, links as appLinks, cancellation} from "./assistant-apps.js";
import {dialogApproval} from "./assistant-approval.js";
import {session, h, api, act, nav, icon, labels, modal, notice, asyncButton} from "./ui.js";
import {drivePicker} from "./drive.js";
import {showDialogs, pastTurn, questionBubble, quoteSelection, choicesFor} from "./assistant-history.js";
import {topics} from "./wiki.js";
import {passiveText} from "./markdown.js";
import {openSuggestion} from "./forms.js";
import {inviteCard, taskDraft, inventoryDraft, results, recordLink, proposal, outline} from "./assistant-actions.js";

const titles = {...labels.kinds, drive:"Диск", support:"Техподдержка", board:"Канбан", calendar:"Календарь", timeline:"Таймлайн",
    desk:"Рабочий стол", guide:"Инструкции", profile:"Профиль", iam:"Центр доступа", roster:"Состав"};
const iamTabs = {pending:"Приглашения", people:"Участники", groups:"Группы", applications:"Приложения"};
const messages = {
    connection:"Подключение приложения", external_review:"Нужно подтверждение", web_pause:"Пауза между запросами",
    web_proposal:"Проверьте поисковый запрос", web_empty:"Поиск в интернете",
    web_links:"Источники из интернета", web_error:"Поиск временно недоступен",
    partial:"Поручение выполнено частично", review:"Независимая проверка", capabilities:"Возможности и права · данные портала", model:"Ответ Qwen", truncated:"Ответ Qwen · достигнут лимит длины",
    search:"Из базы знаний", verified:"Из инструкции", navigate:"Открываю раздел",
    busy:"Сейчас Qwen занята. Попробуйте чуть позже.",
    fallback:"Ответить не удалось. Откройте инструкцию ниже.",
    timeout:"Время ожидания истекло. Попробуйте короткий вопрос.",
    empty:"Подходящей инструкции нет. Уточните название или откройте поиск по записям.",
    bad_file:"Файл не читается. Нужен документ с текстом до 350 000 знаков или фото до 25 Мп.",
    too_long:"Вопрос слишком длинный для контекста. Сократите его или начните новый диалог.",
    unavailable:"Помощник временно недоступен. Повторите запрос.",
    recipients:"Сверка с IAM", invite:"Центр доступа", records:"Данные портала", draft:"Задачи", inventory:"Импорт оборудования"
};
let drawer;

export function resetAssistant() {
    drawer?.destroy();
    drawer = null;
}

function origin() {
    const [page, id] = location.hash.slice(2).split("/");
    return {page:page || "desk", id:id || ""};
}

function downloadTable(file) {
    function cell(value) {
        let text = String(value);
        if (/^\s*[=+\-@＝＋－＠]/u.test(text)) text = "'" + text;
        return '"' + text.replaceAll('"', '""') + '"';
    }
    const csv = file.rows.map(row => row.map(cell).join(",")).join("\r\n");
    const href = URL.createObjectURL(new Blob(["\uFEFF", csv], {type:"text/csv;charset=utf-8"}));
    h("a", {href, download:file.name}).click();
    setTimeout(() => URL.revokeObjectURL(href), 30000);
}

function sourceList(sources, hide, expanded) {
    return sources.map((source, i) => {
        const jump = recordLink(source.title, source.space, source.id, hide);
        return h("section", {class:"agent-source"},
            h("div", {}, icon("book"), "[" + (i + 1) + "] ", jump),
            h("details", {open:expanded && i === 0}, h("summary", {}, "Фрагмент инструкции"),
                passiveText(source.text)));
    });
}

function webLink(source, text) {
    let url;
    try {
        url = new URL(source.url);
    } catch {
        return document.createTextNode(text);
    }
    if (!["https:", "http:"].includes(url.protocol) || url.username || url.password ||
            url.hostname.replace(/\.$/, "") !== source.host) return document.createTextNode(text);
    return h("a", {href:url.href, target:"_blank", rel:"noopener noreferrer nofollow",
        referrerpolicy:"no-referrer", title:source.host + " · " + source.title}, text);
}

function pageQuestion(parts, ask) {
    const part = parts>1 ? h("select",{"aria-label":"Часть страницы"},
        h("option",{value:0},"По всему тексту"),
        Array.from({length:parts},(_,i)=> h("option",{value:i+1},"Часть "+(i+1)+" из "+parts))) : null;
    const field = h("input",{type:"text",placeholder:"Что уточнить по странице?",required:true,maxlength:2000});
    return h("details",{}, h("summary",{},"Спросить по странице"),
        h("form",{class:"agent-row",onsubmit:event=>{
            event.preventDefault();
            if (field.value.trim()) ask(field.value.trim(),Number(part?.value || 0));
        }},part,field, h("button",{type:"submit",class:"btn"},"Спросить")));
}

function webSources(data, read) {
    return h("section", {class:"agent-web"}, h("small", {class:"agent-note"}, "Поиск · " + data.web_query),
        data.web_sources.map((item, index) => h("div", {class:"agent-source"},
            h("div", {}, "[" + (index + 1) + "]", webLink(item, item.title), icon("external")),
            item.coverage ? h("small", {class:"agent-note"}, item.coverage) : "",
            read && data.reader ? pageQuestion(item.parts,(q,part)=>read(item,index+1,q,part)) : "",
            item.snippet ? h("details", {}, h("summary", {}, item.host), h("p", {}, item.snippet))
                : h("small", {class:"agent-note"}, item.host))));
}

function citeWeb(answer, sources) {
    const walk = document.createTreeWalker(answer, NodeFilter.SHOW_TEXT);
    const nodes = [];
    while (walk.nextNode()) {
        if (!walk.currentNode.parentElement.closest("code,pre,a")) nodes.push(walk.currentNode);
    }
    for (const node of nodes) {
        const parts = node.data.split(/\[(\d{1,3})\]/g);
        if (parts.length === 1) continue;
        node.replaceWith(...parts.map((part, i) => {
            if (i % 2 === 0) return part;
            const source = sources[Number(part) - 1];
            return source ? webLink(source, "[" + part + "]") : "";
        }));
    }
}

function auditTable(report) {
    const source = report.source === "file" ? "Файл" : report.source;
    return h("section", {class:"agent-audit"},
        h("table", {},
            h("caption", {}, "Сверка по выбранным столбцам · строк " + report.rows),
            h("thead", {}, h("tr", {}, ["Показатель", source, "Черновик"].map(label => h("th", {scope:"col"}, label)))),
            h("tbody", {}, report.checks.map(([name, original, draft]) =>
                h("tr", {class:original === draft ? "" : "agent-warning"},
                    h("th", {scope:"row"}, name), h("td", {}, original), h("td", {}, draft))))),
        report.issues.map(text => h("p", {class:"agent-warning"}, text)));
}

function renderTeam(container, items) {
    for (const [i, item] of items.entries()) {
        let detail = container.children[i];
        if (!detail) {
            const parent = item.parent ? " · от №" + item.parent : "";
            detail = h("details", {class:"agent-job"},
                h("summary", {}, h("strong", {}, (i+1) + ". " + item.title + parent), h("span")),
                h("div", {class:"agent-note"}, item.task), h("div"));
            container.append(detail);
        }
        detail.querySelector("span").textContent = item.status +
            (item.seconds == null ? "" : " · " + item.seconds + " с");
        detail.lastChild.textContent = item.summary || "";
        detail.querySelector(".agent-note").textContent = item.task + " · вызовов " + item.calls;
    }
}

function panel(allowed) {
    let active, opener, currentDraft, lastProposal;
    let thread = "", currentFile = "", removed = false;
    const caps = session.me.agent;
    const agent = !!caps?.sections;
    const longContext = agent && session.me.agent_context;
    const canSave = longContext && caps.attach && session.me.drive?.includes("drive.write");
    const savedKey = "agent.dialog." + session.me.id;
    let revision, draftFile, storedFile, quoted, choices, resuming = false;
    let restoring = false;
    const questionLimit = longContext ? 8192 : 1600;
    const canUseTools = caps?.propose && caps?.lookup;
    const modes = caps?.modes || {};
    const canPlan = !!modes.tasks;
    const canImport = !!modes.inventory;
    const history = h("div", {class:"agent-feed", "aria-label":"Диалог"});
    const drawer = h("aside", {id:"assistant", "aria-label":"Помощник TeXgroup", hidden:true});
    const input = h("textarea", {rows:2, maxlength:agent ? questionLimit : 400, "aria-label":"Сообщение",
        placeholder:agent ? "Задайте вопрос или опишите поручение" : "Вопрос по инструкциям"});
    const send = h("button", {type:"submit", class:"btn primary", "aria-label":"Отправить"}, icon("right"));
    const stop = act("Остановить", () => active?.abort(), "small");
    stop.hidden = true;
    const guide = h("input", {type:"checkbox"});
    const file = h("input", {type:"file", hidden:true,
        accept:".pdf,.docx,.txt,.md,.csv,.png,.jpg,.jpeg,.webp" + (longContext ? ",.xlsx,.tsv" : "")});
    const attach = act("Файл", () => file.click(), "small subtle", "file");
    attach.title = "Документ, таблица или изображение до 8 МиБ";
    const chip = h("div", {class:"agent-attachment"});
    const quoteChip = h("div", {class:"agent-attachment agent-quote-chip"});
    const picker = longContext && caps.attach && drivePicker((_, row) => {
        if (active || restoring) return;
        file.value = "";
        draftFile = row;
        cancelEdit();
        showFile();
        input.focus();
    }, true);
    const editingChip = h("div", {class:"agent-attachment"});
    function explain() {
        modal("Возможности и права", h("div", {class:"agent-manual"},
            Object.entries(modes).filter(([k]) => k !== "auto").map(([k,item]) =>
                h("p", {}, h("strong", {}, k === "inventory" ? "Импорт оборудования" : item.label), " — ", item.description)),
            h("h3", {}, "От имени · ", session.me.name),
            caps.policy.map(text => h("p", {}, text))));
    }
    const form = h("form", {class:"agent-compose"}, chip, editingChip, quoteChip, input,
        h("div", {class:"agent-tools"}, caps?.attach && attach, picker, file, stop, send));
    const archive = longContext && asyncButton("История", async () => {
        if (!active && !restoring) await showDialogs(thread, reopen, clear);
    }, "small subtle");
    const title = h("div", {class:"agent-title"}, icon("chat"), h("strong", {}, "Помощник"), archive,
        act("Новый диалог", clear, "small subtle"), act("", hide, "icon", "x"));
    title.lastChild.setAttribute("aria-label", "Закрыть помощника");
    const auto = dialogApproval();
    auto.thread = () => thread;
    auto.revision = () => revision;
    auto.record = next => { revision = next; };
    window.addEventListener("pagehide", auto.clear);
    drawer.append(title, auto.bar);
    if (agent) drawer.append(h("div", {class:"agent-row agent-guide"},
        h("label", {class:"agent-check"}, guide, "Вести по разделам"),
        modes.apps && act("Приложения", ()=>connections(input), "small subtle"),
        act("Мои права", explain, "small subtle", "help")));
    drawer.append(history, form);
    document.body.append(drawer);
    const removeSelection = longContext && quoteSelection(history, setQuote);
    function setQuote(target) {
        if (target && (active || restoring)) return;
        quoted = target;
        quoteChip.replaceChildren();
        if (!target) return;
        const close = act("", () => setQuote(null), "icon", "x");
        close.setAttribute("aria-label","Убрать цитату");
        quoteChip.append(h("blockquote", {}, target.фрагмент),close);
        input.focus();
    }
    function bottom() { history.scrollTop = history.scrollHeight; }
    function hide() {
        drawer.hidden = true;
        document.body.classList.remove("with-assistant");
        opener?.focus();
    }
    function open(button) {
        if (!drawer.hidden) { hide(); return; }
        opener = button;
        drawer.hidden = false;
        document.body.classList.add("with-assistant");
        if (!history.childElementCount && !restoring) {
            let id;
            try { if (longContext) id = sessionStorage.getItem(savedKey); } catch {}
            if (id) reopen(id).catch(error => {
                if (!drawer.isConnected) return;
                start();
                notice(error.message);
            });
            else start();
        }
        input.focus();
        bottom();
    }
    function showFile() {
        const name = file.files[0]?.name || draftFile?.name || currentFile;
        const saved = !file.files[0] && (draftFile || storedFile);
        chip.replaceChildren();
        if (!name) return;
        const label = saved ? h("a", {href:"#/drive/" + saved.id, title:"Открыть на Диске"}, name) : name;
        chip.append(icon("file"), h("span", {title:name}, label));
        if (saved) chip.append(h("small", {}, "На Диске"));
        chip.append(act("Убрать", () => {
            if (active) return;
            if (file.files[0]) file.value = "";
            else if (draftFile) draftFile = null;
            else {
                storedFile = null;
                currentFile = "";
                removed = true;
            }
            cancelEdit();
            showFile();
        }, "small subtle"));
    }
    function cancelEdit() {
        currentDraft = null;
        editingChip.replaceChildren();
    }
    function refine(spec, card) {
        if (active) return;
        currentDraft = {spec,card};
        editingChip.replaceChildren(h("span", {}, "Правки к предложению"), act("Отменить", cancelEdit, "small"));
        input.focus();
    }
    function remember(data) {
        thread = data.dialog;
        revision = data.dialog_revision;
        currentFile = data.file_name || "";
        storedFile = data.drive_file;
        draftFile = null;
        file.value = "";
        removed = false;
        try { sessionStorage.setItem(savedKey, thread); } catch {}
        showFile();
        cancelEdit();
    }
    function resetView() {
        active?.abort();
        auto.clear();
        thread = currentFile = file.value = input.value = "";
        lastProposal = draftFile = storedFile = choices = revision = null;
        resuming = removed = false;
        setQuote(null);
        showFile();
        cancelEdit();
        history.replaceChildren();
        if (picker) picker.lastElementChild.hidden = true;
        try { sessionStorage.removeItem(savedKey); } catch {}
    }
    function clear() {
        if (restoring) return;
        resetView();
        start();
        input.focus();
    }
    function latest(data, cards) {
        choices?.box.remove();
        choices = null;
        history.querySelector(".agent-paused")?.remove();
        if (data.resolved?.length) cards.prepend(h("div", {class:"agent-note"}, data.resolved.join(" · ")));
        if (data.pending || data.state === "clarify") {
            choices = choicesFor(data.unresolved, data.options, option => {
                if (active || restoring) return;
                if (!input.value.trim()) {
                    input.value = option;
                    sendTurn();
                } else {
                    input.setRangeText(option, input.selectionStart, input.selectionEnd, "end");
                    input.focus();
                }
            });
            cards.append(choices.box);
        }
        if (data.paused) {
            const resume = act("Продолжить поручение", () => {
                if (active || restoring) return;
                resuming = true;
                const question = h("div", {class:"agent-paused"}, h("strong", {}, "Ваш ответ на уточнение"),
                    h("p", {}, data.paused.question));
                latest({...data.paused, state:"clarify"}, question);
                cards.append(question);
                bottom();
                input.focus();
            }, "small");
            cards.append(h("div", {class:"agent-paused"}, h("p", {}, data.paused.question), resume));
        }
    }
    async function reopen(id) {
        if (active || restoring) return;
        restoring = true;
        send.disabled = true;
        try {
            const data = await api("/api/v1/agent/dialogs/" + encodeURIComponent(id));
            if (!drawer.isConnected) return;
            resetView();
            remember(data);
            history.append(...data.messages.flatMap(pastTurn));
            const cards = h("div", {class:"agent-cards"});
            for (const draft of data.reviews) {
                if (draft.spec.tool === "inventory" && canImport) {
                    const verify = draft.audit_ref ? () => sendTurn(draft.audit_ref) : null;
                    cards.append(inventoryDraft(draft,hide,auto,canUseTools ? refine : null,verify));
                } else if (draft.spec.tool === "blueprint") {
                    cards.append(outline(draft.spec,hide,refine));
                } else {
                    cards.append(proposal(draft,hide,auto,refine));
                }
                lastProposal = cards;
            }
            if (data.invitation?.state === "invite") {
                cards.append(await inviteCard(data.invitation,hide,auto));
            } else if (data.invitation) {
                cards.append(h("p", {}, data.invitation.answer));
            }
            for (const item of data.artifacts) {
                cards.append(act("Скачать " + item.name, () => downloadTable(item), "small subtle", "file"));
            }
            if (data.detail) cards.append(h("p", {class:"agent-note"}, data.detail));
            latest(data,cards);
            history.append(cards);
            bottom();
        } finally {
            restoring = false;
            send.disabled = false;
        }
    }
    function start() {
        const choices = h("div", {class:"agent-choices"});
        function choice(title, text, symbol, edit = false) {
            choices.append(act(title, () => {
                input.value = text;
                input.focus();
                if (!edit) form.requestSubmit();
            }, "subtle", symbol));
        }
        if (agent && caps.lookup && caps.sections.includes("tasks") && allowed("board")) {
            choice("Мои задачи", "Мои задачи", "board");
        }
        if (canPlan) choice("Составить план задач", "Составь план задач ", "list", true);
        if (modes.web) choice("Поиск в интернете", "Загугли ", "external", true);
        if (canImport) choice("Добавить оборудование из таблицы", "Добавь оборудование из таблицы. Сопоставь помещения с существующими.", "equipment", true);
        else choice("Как добавить участника?", "Как добавить члена техгруппы?", "user");
        history.append(h("div", {class:"agent-intro"}, h("h2", {}, "Чем помочь?"), choices));
    }
    function move(page, tab) {
        if (!Object.hasOwn(titles, page) || !allowed(page)) return;
        nav(page, tab);
        if (matchMedia("(max-width: 760px)").matches) hide();
    }
    function keydown(event) {
        if (!drawer.hidden && event.key === "Escape" && !document.querySelector(".overlay")) hide();
    }
    document.addEventListener("keydown", keydown);
    file.addEventListener("change", () => {
        const chosen = file.files[0];
        if (!chosen) return;
        if (!chosen.size || chosen.size > 8 * 1024**2) {
            file.value = "";
            showFile();
            chip.append(h("span", {role:"alert"}, "Выберите непустой файл до 8 МиБ."));
            return;
        }
        draftFile = null;
        cancelEdit();
        showFile();
        input.focus();
    });
    input.addEventListener("keydown", event => {
        if (event.key === "Enter" && !event.shiftKey && !event.isComposing) {
            event.preventDefault();
            form.requestSubmit();
        }
    });
    form.addEventListener("submit", event => {
        event.preventDefault();
        sendTurn();
    });
    function closeSearchProposal(panel, message) {
        const title = panel.closest(".agent-turn")?.querySelector('[role="status"]');
        if (title) title.textContent = message;
        panel.remove();
    }
    function webProposal(proposal) {
        const terms = h("textarea", {rows:2, maxlength:320, required:true, value:proposal.query,
            "aria-label":"Запрос для поисковиков", dir:"auto"});
        const panel = h("form", {class:"agent-review agent-web-review"},
            h("label", {class:"agent-field"}, "Поисковики получат только этот текст", terms),
            h("div", {class:"agent-row"},
                h("button", {type:"submit", class:"btn small primary"}, "Искать в интернете"),
                act("Отмена", () => {
                    closeSearchProposal(panel, "Поиск отменён");
                    input.focus();
                }, "small subtle")));
        panel.addEventListener("submit", event => {
            event.preventDefault();
            if (active || !terms.value.trim()) return;
            sendTurn("", {id:proposal.id, query:terms.value.trim()});
        });
        return panel;
    }
    async function sendTurn(audit = "", search = null) {
        if (active || restoring) return;
        const {page, id} = origin();
        if (search && (file.files[0] || draftFile || currentDraft || removed || !thread)) {
            notice("Сначала завершите правки или уберите новое вложение.", "search");
            return;
        }
        if (audit && (file.files[0] || draftFile || currentDraft || removed || !thread)) {
            notice(!thread || removed ? "Для проверки нужна исходная таблица в этом диалоге." :
                "Сначала завершите правки или уберите новый файл.", "audit");
            input.focus();
            return;
        }
        const chosen = file.files[0] || draftFile;
        const selection = !search && !audit ? quoted : null;
        const question = search ? search.query : audit ? "Перепроверь предложенную партию по исходной таблице." : input.value.trim() || (chosen ? "Кратко опиши файл" : "");
        if (!question) { input.focus(); return; }
        const controller = new AbortController();
        active = controller;
        const editing = currentDraft?.card?.isConnected && !chosen ? currentDraft : null;
        const query = {question, topic:topics[page] || ""};
        let body = query;
        if (agent) {
            if (longContext) {
                query.mode = "chat";
                if (thread) {
                    query.dialog = thread;
                    query.dialog_revision = revision;
                }
                if (selection) {
                    query.reply_to = selection.сообщение;
                    query.quote = selection.фрагмент;
                    query.quote_occurrence = selection.вхождение;
                }
                if (!chosen && !removed && !audit && !search && !editing) {
                    if (resuming) query.resume = true;
                    const indices = choices?.selected();
                    if (indices?.length) query.apply_to = [0, ...indices];
                }
                if (removed) query.detach = true;
                if (editing?.spec.tool === "inventory") query.revision = editing.spec;
                else if (editing) query.prior = JSON.stringify(editing.spec).slice(0,12000);
                if (search?.page) {
                    query.web_page = search.page;
                    query.web_url = search.url;
                    query.web_part = search.part;
                } else if (search) query.web_confirm = search.id;
                else if (audit) query.audit = audit;
                else if (caps.sections.includes(page) && /^[a-z0-9_-]{1,80}$/i.test(id)) {
                    query.record = id;
                    query.section = page;
                }
            } else if (editing) {
                query.mode = "actions";
                if (editing.spec.tool === "inventory") query.revision = editing.spec;
                else query.prior = JSON.stringify(editing.spec).slice(0,12000);
            }
            body = new FormData();
            body.append("query", JSON.stringify(query));
            if (chosen && !draftFile && !canSave) body.append("file", chosen);
        }
        history.querySelector(".agent-intro")?.remove();
        const status = h("strong", {role:"status"}, "Ищу ответ…");
        const elapsed = h("small", {class:"agent-note"});
        const team = h("div", {class:"agent-team"});
        const answer = h("div", {class:"agent-prose"});
        const cards = h("div", {class:"agent-cards"});
        const citations = h("div");
        const note = h("small", {class:"agent-note"});
        const turn = h("article", {class:"agent-turn"}, h("div", {class:"agent-row"}, icon("chat"), status, elapsed),
            note, team, answer, cards, citations);
        const pendingSearch = history.querySelector(".agent-web-review");
        if (pendingSearch) closeSearchProposal(pendingSearch, search ? "Запрос подтверждён" : "Предложение закрыто");
        history.append(questionBubble(search?.page ? "Страница [" + search.page + "] · " + question :
            search ? "Искать · " + question : question, chosen?.name, selection), turn);
        if (selection) setQuote(null);
        if (picker) picker.lastElementChild.hidden = true;
        if (archive) archive.disabled = true;
        send.hidden = true;
        stop.hidden = false;
        if (!audit && !search) input.value = "";
        attach.disabled = true;
        if (chip.lastElementChild) chip.lastElementChild.disabled = true;
        bottom();
        const start = Date.now();
        let last = start, limit = 0, timedOut = false, final;
        const timer = setInterval(() => {
            const seconds = Math.floor((Date.now() - start) / 1000);
            elapsed.textContent = seconds + " с";
            if (Date.now() - last > 35000 || (limit && seconds > limit + 12)) {
                timedOut = true;
                controller.abort();
            }
        }, 1000);
        function update(data) {
            if (controller.signal.aborted) return;
            last = Date.now();
            if (data.limit) limit = data.limit;
            if (data.team) renderTeam(team, data.team);
            const usage = [];
            if (data.context && data.tokens) {
                usage.push((data.generations > 1 ? "Вход последнего шага · " : "Текст запроса и материалы · ") + data.tokens + " из " + data.context + " токенов");
            }
            if (data.history_total) usage.push("История · " + data.history_used + " из " + data.history_total + " записей");
            if (data.clipped) usage.push("Использованы выбранные фрагменты");
            if (usage.length) note.textContent = usage.join(". ");
            if (data.state === "generating") {
                const action = data.answer ? "Qwen отвечает" : data.stage || (data.thinking ? "Обдумываю ответ" : "Ищу ответ");
                status.textContent = (data.step > 1 ? "Шаг " + data.step + " · " : "") + action + "…";
                if (data.sources?.length && !citations.childElementCount) {
                    citations.replaceChildren(...sourceList(data.sources, hide, false));
                }
                if (data.web_sources?.length && !citations.childElementCount) citations.append(webSources(data));
                if (data.answer) answer.textContent = data.answer;
            } else {
                final = data;
            }
        }
        try {
            if (chosen && (draftFile || canSave)) {
                if (!draftFile) {
                    status.textContent = "Сохраняю на Диске…";
                    const upload = new FormData();
                    upload.append("file",chosen);
                    const saved = await api("/api/v1/agent/attachments", {
                        method:"POST", signal:controller.signal, body:upload
                    });
                    if (controller.signal.aborted) return;
                    draftFile = saved;
                    file.value = "";
                    showFile();
                    last = Date.now();
                }
                query.attachment = {id:draftFile.id, version:draftFile.version};
                body.set("query",JSON.stringify(query));
                status.textContent = "Ищу ответ…";
            }
            const result = await api(agent ? "/api/v1/agent/ask" : "/api/v1/help/ask",
                {method:"POST", signal:controller.signal, onUpdate:update, body});
            if (result) update(result);
            if (!final || controller.signal.aborted) throw Error();
            status.textContent = final.detail || messages[final.state] || "Ответ получен";
            if (final.dialog) {
                remember(final);
                resuming = false;
                if (final.message_id && final.answer && !final.application_result) {
                    answer.dataset.message = final.message_id;
                    answer.tabIndex = -1;
                }
                latest(final,cards);
            } else if (!longContext) file.value = "";
            if (final.state === "changed") {
                auto.clear();
                if (final.access_changed) {
                    clear();
                    notice(final.detail);
                }
                if (turn.isConnected && !input.value && !audit && !search) input.value = question;
                team.replaceChildren();
                citations.replaceChildren();
                answer.replaceChildren();
                return;
            }
            if (final.sources) citations.replaceChildren(...sourceList(final.sources, hide, !final.answer));
            answer.replaceChildren();
            if (final.state === "capabilities") note.textContent = "От имени · " + session.me.name;
            if (final.answer) answer.append(passiveText(final.answer));
            if (final.plan?.length) cards.append(h("details", {class:"agent-source"},
                h("summary", {}, "План · " + final.plan.length + " этапов"),
                h("ol", {}, final.plan.map(goal => h("li", {}, goal)))));
            if (final.state === "partial" && final.dialog) cards.append(act("Продолжить", () => {
                if (thread !== final.dialog || active || input.value.trim() || file.files[0]) return;
                input.value = "Продолжай";
                sendTurn();
            }, "small"));
            if (final.app_links) cards.append(appLinks(final.app_links));
            if (final.state === "connection") cards.append(act("Подключить",()=>connections(input),"small"));
            if (final.cancel_job) cards.append(cancellation(final.cancel_job));
            for (const calc of final.calculations || []) cards.append(h("details",{class:"agent-source"},
                h("summary",{},"Python · " + calc.status + (calc.rows ? " · строк на входе " + calc.rows : "")),
                h("pre",{},calc.code),h("pre",{},calc.text || calc.csv || "")));
            if (final.materials?.length) citations.append(h("details",{class:"agent-source"},
                h("summary",{},"Материалы портала · " + final.materials.length),
                final.materials.map(m=>h("div",{},h("a",{href:m.href},m.title)))));
            if (final.web_proposal) cards.append(webProposal(final.web_proposal));
            if (final.web_sources?.length) {
                if (final.state === "model") status.textContent = "Ответ Qwen по результатам поиска";
                citations.replaceChildren(webSources(final, (item,page,query,part) =>
                    sendTurn("", {page, url:item.url, query,part})));
                citeWeb(answer, final.web_sources);
            }
            if (final.rows && !["draft","proposal","form","blueprint","clarify","invite","recipients"].includes(final.state)) cards.append(results(final, hide, auto, !chosen && final.state === "records" && final.exact));
            const previous = lastProposal || editing?.card;
            if (previous?.isConnected && ["proposal","inventory","form","draft","blueprint","invite","recipients"].includes(final.state)) {
                for (const review of previous.querySelectorAll(".agent-review")) {
                    if (!review.querySelector(".agent-success")) {
                        review.replaceWith(h("small",{class:"agent-note"},"Новое предложение ниже"));
                    }
                }
            }
            if (["proposal","inventory","draft","blueprint","invite"].includes(final.state)) lastProposal = cards;
            if (final.proposal_note && final.state!=="clarify") cards.append(h("p",{},final.proposal_note));
            if (final.state==="blueprint") {
                status.textContent="Новый шаблон Word";
                cards.append(outline(final.spec,hide,refine));
            }
            if (final.state==="proposal") {
                status.textContent="Предложение помощника";
                for (const draft of [final, ...(final.additional || [])]) {
                    cards.append(proposal(draft,hide,auto,refine));
                }
                cards.addEventListener("agent-next", () => {
                    if (thread !== final.dialog || active || input.value.trim() || file.files[0]) return;
                    input.value = "Продолжай";
                    sendTurn();
                });
            }
            if (final.state==="form") {
                status.textContent=final.title;
                cards.append(h("div",{class:"agent-review"},
                    final.fields.map(x=>h("div",{},x.key+" · "+x.value)),
                    act("Открыть черновик",()=>{hide();openSuggestion(final);},"small primary")));
            }
            if (final.state==="clarify") {
                status.textContent="Нужно уточнение";
                if (!final.dialog) latest(final,cards);
                input.focus();
            }
            if (final.state === "inventory" && canImport) {
                const verify = final.audit_ref && thread ? () => sendTurn(final.audit_ref) : null;
                cards.append(inventoryDraft(final, hide, auto, canUseTools ? refine : null, verify));
            }
            if (final.state === "review" && !final.comparison) {
                status.textContent = final.artifact ? "Данные по строкам таблицы" : "Результат сверки";
            }
            if (final.state === "review" && final.comparison) {
                team.replaceChildren();
                cards.append(auditTable(final.comparison));
            }
            if (final.state === "review" && final.comparison && lastProposal?.isConnected) {
                const target = lastProposal;
                cards.append(act("К проверяемой партии", () => target.scrollIntoView({block:"center"}), "small subtle"));
            }
            if (final.state === "draft" && canPlan) cards.append(taskDraft(final.titles, hide, auto, !chosen && final.typed,canUseTools?refine:null));
            if (final.state === "invite" && caps.invite) cards.append(await inviteCard(final, hide, auto));
            if (!turn.isConnected || controller.signal.aborted) return;
            if (final.artifact) {
                for (const item of [...(final.intermediate || []), final.artifact]) {
                    const name = final.intermediate?.length ? item.ref + "-" + item.name : item.name;
                    cards.append(h("div", {class:"agent-output"},
                        act("Скачать " + name, () => downloadTable({...item, name}), "small subtle", "file"),
                        h("small", {class:"agent-note"}, [item.ref, (item.rows.length - 1) + " стр."].filter(Boolean).join(" · "))));
                }
            }
            if (final.tokens && final.context) {
                const usage = note.textContent;
                note.replaceChildren();
                cards.append(h("details", {class:"agent-usage"}, h("summary",{}, "Подробности"),
                    (final.steps || []).map(text => h("div",{},text)),
                    final.generations && h("div",{}, "Вызовов Qwen · " + final.generations),
                    final.thinking_budget && h("div",{}, "Бюджет размышлений последнего шага · " + final.thinking_budget),
                    h("div",{},usage)));
            }
            if (final.page && Object.hasOwn(titles, final.page) && allowed(final.page)) {
                const tab = final.page === "iam" && Object.hasOwn(iamTabs, final.tab) ? final.tab : "";
                const title = tab ? iamTabs[tab] : titles[final.page];
                const jump = act("Открыть · " + title, () => move(final.page, tab), "small", "right");
                cards.append(jump);
                if (final.direct || (guide.checked && ["model","verified","records"].includes(final.state))) {
                    move(final.page, tab);
                    if (final.direct) status.textContent = "Открыто · " + title;
                }
            }
            turn.scrollIntoView({block:"start"});
        } catch (error) {
            answer.replaceChildren();
            if ([401, 403, 409].includes(error.status)) {
                team.replaceChildren();
                citations.replaceChildren();
                cards.replaceChildren();
                auto.clear();
                if (error.status === 409 && thread) {
                    cards.append(asyncButton("Обновить диалог", async () => {
                        const text = input.value;
                        await reopen(thread);
                        input.value = text;
                        input.focus();
                    }, "small"));
                }
            }
            if (turn.isConnected && !input.value && !audit && !search) input.value = question;
            if (timedOut) status.textContent = "Истекло время ожидания. Попробуйте ещё раз.";
            else if (controller.signal.aborted) status.textContent = "Запрос остановлен";
            else status.textContent = error.status ? error.message : "Связь прервалась. Повторите запрос.";
        } finally {
            clearInterval(timer);
            elapsed.remove();
            active = null;
            if (!final?.dialog && !final?.access_changed && turn.isConnected && selection) setQuote(selection);
            if (archive) archive.disabled = false;
            attach.disabled = false;
            if (chip.lastElementChild) chip.lastElementChild.disabled = false;
            stop.hidden = true;
            send.hidden = false;
        }
    }
    return {open, destroy() {
        auto.clear();
        window.removeEventListener("pagehide", auto.clear);
        active?.abort();
        document.removeEventListener("keydown", keydown);
        if (removeSelection) removeSelection();
        document.body.classList.remove("with-assistant");
        drawer.remove();
    }};
}

export function assistantButton(page, allowed) {
    if (!session.me.wiki?.guide) return null;
    return h("button", {type:"button", class:"btn small ask-handbook", title:"Помощник TeXgroup",
        "aria-label":"Спросить", onclick:event => {
            drawer ??= panel(allowed);
            drawer.open(event.currentTarget);
        }}, icon("chat"), h("span", {}, "Спросить"));
}
