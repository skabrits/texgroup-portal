import {dialogApproval} from "./assistant-approval.js";
import {session, h, api, act, nav, icon, labels, modal, notice} from "./ui.js";
import {topics} from "./wiki.js";
import {passiveText} from "./markdown.js";
import {openSuggestion} from "./forms.js";
import {inviteCard, taskDraft, inventoryDraft, results, recordLink, proposal, outline} from "./assistant-actions.js";

const titles = {...labels.kinds, drive:"Диск", support:"Техподдержка", board:"Канбан", calendar:"Календарь", timeline:"Таймлайн",
    desk:"Рабочий стол", guide:"Инструкции", profile:"Профиль", iam:"Центр доступа"};
const iamTabs = {pending:"Приглашения", people:"Участники", groups:"Группы", applications:"Приложения"};
const messages = {
    partial:"Поручение выполнено частично", review:"Независимая проверка", capabilities:"Возможности и права · данные портала", model:"Ответ Qwen", truncated:"Ответ Qwen · достигнут лимит длины",
    search:"Из базы знаний", verified:"Из инструкции", navigate:"Открываю раздел",
    busy:"Сейчас Qwen занята. Попробуйте чуть позже.",
    fallback:"Ответить не удалось. Откройте инструкцию ниже.",
    timeout:"Время ожидания истекло. Попробуйте короткий вопрос.",
    empty:"Подходящей инструкции нет. Уточните название или откройте поиск по записям.",
    bad_file:"Файл не читается. Нужен документ с текстом до 350 000 знаков или фото до 25 Мп.",
    too_long:"Вопрос слишком длинный для контекста. Сократите его или начните новый диалог.",
    unavailable:"Помощник временно недоступен. Повторите запрос.",
    invite:"Центр доступа", records:"Данные портала", draft:"Задачи", inventory:"Импорт оборудования"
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
            detail = h("details", {class:"agent-job"},
                h("summary", {}, h("strong", {}, item.title), h("span")),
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
    const editingChip = h("div", {class:"agent-attachment"});
    function explain() {
        modal("Возможности и права", h("div", {class:"agent-manual"},
            Object.entries(modes).filter(([k]) => k !== "auto").map(([k,item]) =>
                h("p", {}, h("strong", {}, k === "inventory" ? "Импорт оборудования" : item.label), " — ", item.description)),
            h("h3", {}, "От имени · ", session.me.name),
            caps.policy.map(text => h("p", {}, text))));
    }
    const form = h("form", {class:"agent-compose"}, chip, editingChip, input,
        h("div", {class:"agent-tools"}, caps?.attach && attach, file, stop, send));
    const title = h("div", {class:"agent-title"}, icon("chat"), h("strong", {}, "Помощник"),
        act("Новый диалог", clear, "small subtle"), act("", hide, "icon", "x"));
    title.lastChild.setAttribute("aria-label", "Закрыть помощника");
    const auto = dialogApproval();
    auto.thread = () => thread;
    window.addEventListener("pagehide", auto.clear);
    drawer.append(title, auto.bar);
    if (agent) drawer.append(h("div", {class:"agent-row agent-guide"},
        h("label", {class:"agent-check"}, guide, "Вести по разделам"),
        act("Мои права", explain, "small subtle", "help")));
    drawer.append(history, form);
    document.body.append(drawer);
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
        if (!history.childElementCount) start();
        input.focus();
        bottom();
    }
    function showFile() {
        const name = file.files[0]?.name || currentFile;
        chip.replaceChildren();
        if (!name) return;
        chip.append(icon("file"), h("span", {title:name}, name),
            act("Убрать", () => {
                if (active) return;
                if (file.files[0]) file.value = "";
                else {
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
    function forget() {
        if (thread) api("/api/v1/agent/forget", {method:"POST",body:{dialog:thread}}).catch(() => {});
        thread = "";
        currentFile = file.value = "";
        lastProposal = null;
        removed = false;
        showFile();
        cancelEdit();
    }
    function clear() {
        active?.abort();
        forget();
        auto.clear();
        input.value = "";
        history.replaceChildren();
        start();
        input.focus();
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
    async function sendTurn(audit = "") {
        if (active) return;
        const {page, id} = origin();
        if (audit && (file.files[0] || currentDraft || removed || !thread)) {
            notice(!thread || removed ? "Для проверки нужна исходная таблица в этом диалоге." :
                "Сначала завершите правки или уберите новый файл.", "audit");
            input.focus();
            return;
        }
        const chosen = file.files[0];
        const question = audit ? "Перепроверь предложенную партию по исходной таблице." : input.value.trim() || (chosen ? "Кратко опиши файл" : "");
        if (!question) { input.focus(); return; }
        const controller = new AbortController();
        active = controller;
        const editing = currentDraft?.card?.isConnected && !chosen ? currentDraft : null;
        const query = {question, topic:topics[page] || ""};
        let body = query;
        if (agent) {
            if (longContext) {
                query.mode = "chat";
                if (thread) query.dialog = thread;
                if (removed) query.detach = true;
                if (editing?.spec.tool === "inventory") query.revision = editing.spec;
                else if (editing) query.prior = JSON.stringify(editing.spec).slice(0,12000);
                if (audit) query.audit = audit;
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
            if (chosen) body.append("file", chosen);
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
        history.append(h("div", {class:"agent-question"}, question, chosen && h("small", {}, chosen.name)), turn);
        while (history.childElementCount > 30) history.firstChild.remove();
        send.hidden = true;
        stop.hidden = false;
        if (!audit) input.value = "";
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
            if (data.clipped) usage.push("Использованы выбранные фрагменты");
            if (usage.length) note.textContent = usage.join(". ");
            if (data.state === "generating") {
                const action = data.answer ? "Qwen отвечает" : data.stage || (data.thinking ? "Обдумываю ответ" : "Ищу ответ");
                status.textContent = (data.step > 1 ? "Шаг " + data.step + " · " : "") + action + "…";
                if (data.sources?.length && !citations.childElementCount) {
                    citations.replaceChildren(...sourceList(data.sources, hide, false));
                }
                if (data.answer) answer.textContent = data.answer;
            } else {
                final = data;
            }
        }
        try {
            const result = await api(agent ? "/api/v1/agent/ask" : "/api/v1/help/ask",
                {method:"POST", signal:controller.signal, onUpdate:update, body});
            if (result) update(result);
            if (!final || controller.signal.aborted) throw Error();
            status.textContent = final.detail || messages[final.state] || "Ответ получен";
            if (final.dialog) {
                thread = final.dialog;
                if (chosen) currentFile = chosen.name;
                if (!final.has_file) currentFile = "";
                file.value = "";
                removed = false;
                cancelEdit();
                showFile();
            } else if (!longContext) file.value = "";
            if (final.state === "changed") {
                if (final.access_changed) forget();
                team.replaceChildren();
                citations.replaceChildren();
                answer.replaceChildren();
                return;
            }
            if (final.sources) citations.replaceChildren(...sourceList(final.sources, hide, !final.answer));
            answer.replaceChildren();
            if (final.state === "capabilities") note.textContent = "От имени · " + session.me.name;
            if (final.answer) answer.append(passiveText(final.answer));
            if (final.rows && !["draft","proposal","form","blueprint"].includes(final.state)) cards.append(results(final, hide, auto, !chosen && final.state === "records" && final.exact));
            const previous = lastProposal || editing?.card;
            if (previous?.isConnected && ["proposal","inventory","form","draft","blueprint"].includes(final.state)
                    && previous.querySelector(".agent-review") && !previous.querySelector(".agent-success")) {
                previous.replaceChildren(h("small",{class:"agent-note"},"Новое предложение ниже"));
            }
            if (["proposal","inventory","draft","blueprint"].includes(final.state)) lastProposal = cards;
            if (final.proposal_note && final.state!=="clarify") cards.append(h("p",{},final.proposal_note));
            if (final.state==="blueprint") {
                status.textContent="Новый шаблон Word";
                cards.append(outline(final.spec,hide,refine));
            }
            if (final.state==="proposal") {
                status.textContent="Предложение помощника";
                cards.append(proposal(final,hide,auto,refine));
            }
            if (final.state==="form") {
                status.textContent=final.title;
                cards.append(h("div",{class:"agent-review"},
                    final.fields.map(x=>h("div",{},x.key+" · "+x.value)),
                    act("Открыть черновик",()=>{hide();openSuggestion(final);},"small primary")));
            }
            if (final.state==="clarify") {
                status.textContent="Нужно уточнение";
                for (const option of final.options || []) {
                    cards.append(act(option, () => {
                        input.value = option;
                        input.focus();
                    }, "small"));
                }
                input.focus();
            }
            if (final.state === "inventory" && canImport) {
                const verify = final.audit_ref && thread ? () => sendTurn(final.audit_ref) : null;
                cards.append(inventoryDraft(final, hide, auto, canUseTools ? refine : null, verify));
            }
            if (final.state === "review") {
                team.replaceChildren();
                if (final.comparison) cards.append(auditTable(final.comparison));
            }
            if (final.state === "review" && lastProposal?.isConnected) {
                const target = lastProposal;
                cards.append(act("К проверяемой партии", () => target.scrollIntoView({block:"center"}), "small subtle"));
            }
            if (final.state === "draft" && canPlan) cards.append(taskDraft(final.titles, hide, auto, !chosen && final.typed,canUseTools?refine:null));
            if (final.state === "invite" && caps.invite) cards.append(await inviteCard(final.email, hide, auto));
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
                forget();
            }
            if (timedOut) status.textContent = "Истекло время ожидания. Попробуйте ещё раз.";
            else if (controller.signal.aborted) status.textContent = "Запрос остановлен";
            else status.textContent = error.status ? error.message : "Связь прервалась. Повторите запрос.";
        } finally {
            clearInterval(timer);
            elapsed.remove();
            active = null;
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
        forget();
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
