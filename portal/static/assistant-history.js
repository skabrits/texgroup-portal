import {act, api, asyncButton, h, icon, modal, notice} from "./ui.js";
import {passiveText} from "./markdown.js";

const root = "/api/v1/agent/";

export async function showDialogs(current, open, reset) {
    const data = await api(root + "dialogs");
    const list = h("div", {class:"agent-dialogs"});
    const close = modal("История диалогов", list);
    for (const item of data.dialogs) {
        const date = new Date(item.updated).toLocaleString("ru", {dateStyle:"short", timeStyle:"short"});
        const choose = asyncButton(item.title, async () => {
            await open(item.id);
            close();
        }, "subtle");
        choose.append(h("small", {}, date));
        if (item.id === current) choose.setAttribute("aria-current","true");
        const remove = asyncButton("Удалить", async () => {
            if (!confirm("Удалить переписку? Файлы останутся на Диске.")) return;
            await api(root + "forget", {method:"POST", body:{dialog:item.id}});
            if (current === item.id) reset();
            row.remove();
            if (!list.childElementCount) close();
        }, "subtle small");
        const row = h("div", {}, choose, remove);
        list.append(row);
    }
    if (!list.childElementCount) list.append(h("p", {}, "Здесь появятся диалоги после первого ответа."));
}

export function questionBubble(text, file, quote) {
    const quoted = quote && act(quote.фрагмент, event => {
        const feed = event.currentTarget.closest(".agent-feed");
        const source = feed.querySelector('[data-message="' + quote.сообщение + '"]');
        source?.scrollIntoView({block:"center"});
        source?.focus({preventScroll:true});
    }, "subtle agent-quoted");
    return h("div", {class:"agent-question"}, quoted, text, file && h("small",{},file));
}

export function pastTurn(item) {
    if (item.receipt) {
        const status = {done:"Выполнено", queued:"В очереди", rejected:"Отклонено"};
        return h("p", {class:"agent-note"}, item.receipt.действие, " · ", status[item.receipt.итог] || item.receipt.итог);
    }
    const title = {clarify:"Уточнение",proposal:"Предложение",review:"Сверка",model:"Ответ Qwen",
        inventory:"Импорт оборудования",partial:"Промежуточный результат"};
    const prose = h("div", {class:"agent-prose", "data-message":item.id,tabindex:"-1"});
    if (item.answer) prose.append(passiveText(item.answer));
    const nodes = [questionBubble(item.question || "", item.file, item.quote)];
    if (item.answer || item.titles || item.state !== "model") {
        nodes.push(h("article", {class:"agent-turn"},
            h("div",{class:"agent-row"},icon("chat"), h("strong",{},title[item.state] || "Помощник")),
            prose, item.resolved?.length > 0 && h("small",{class:"agent-note"},item.resolved.join(" · ")),
            item.titles && h("ul",{},item.titles.map(text=>h("li",{},text)))));
    }
    return nodes;
}

// Keep the selection anchored to the answer even when focus moves to the composer.
export function quoteSelection(feed, onPick) {
    let target;
    const button = act("Ответить на выделенное", () => {
        if (!target) return;
        if (target.фрагмент.length > 3000) {
            notice("Выберите фрагмент до 3000 знаков.");
            return;
        }
        onPick(target);
        window.getSelection().removeAllRanges();
        hide();
    }, "small primary agent-quote-select", "chat");
    button.addEventListener("mousedown", event => event.preventDefault());
    button.hidden = true;
    feed.parentElement.append(button);
    function hide() {
        button.hidden = true;
        target = null;
    }
    function selected() {
        const selection = window.getSelection();
        if (!selection?.rangeCount || selection.isCollapsed || !feed.isConnected) return hide();
        const range = selection.getRangeAt(0);
        const parent = range.commonAncestorContainer;
        const source = (parent.nodeType === Node.TEXT_NODE ? parent.parentElement : parent)?.closest(".agent-prose[data-message]");
        const fragment = range.toString().trim();
        if (!source || !feed.contains(source) || !fragment) return hide();
        const prefix = range.cloneRange();
        prefix.selectNodeContents(source);
        prefix.setEnd(range.startContainer, range.startOffset);
        const visible = text => text.replace(/[\s*_\x60#|~>\\\[\]–—-]/gu, "");
        const key = visible(fragment);
        if (!key) return hide();
        const occurrence = visible(prefix.toString()).split(key).length - 1;
        target = {сообщение:Number(source.dataset.message), фрагмент:fragment, вхождение:occurrence};
        const box = range.getBoundingClientRect();
        const frame = feed.getBoundingClientRect();
        button.hidden = false;
        button.style.left = Math.max(frame.left+6, Math.min(box.left, frame.right-button.offsetWidth-6)) + "px";
        button.style.top = (box.top > frame.top+button.offsetHeight+8 ? box.top-button.offsetHeight-6 :
            Math.min(box.bottom+6,frame.bottom-button.offsetHeight-4)) + "px";
    }
    document.addEventListener("selectionchange",selected);
    feed.addEventListener("scroll",hide);
    return () => {
        document.removeEventListener("selectionchange",selected);
        feed.removeEventListener("scroll",hide);
        button.remove();
    };
}

export function choicesFor(values, options, apply) {
    const checks = [];
    const box = h("div", {class:"agent-choices-active"});
    if (values?.length > 1) {
        const all = h("input",{type:"checkbox",onchange:() => {
            for (const check of checks) check.checked = all.checked;
        }});
        const rows = values.slice(1).map(value => {
            const check = h("input",{type:"checkbox", onchange:() => {
                all.checked = checks.every(c => c.checked);
                all.indeterminate = !all.checked && checks.some(c => c.checked);
            }});
            checks.push(check);
            return h("label",{class:"agent-check"},check,value);
        });
        box.append(h("details",{class:"agent-values-list"},
            h("summary",{}, "Применить к другим значениям · " + rows.length),
            h("label",{class:"agent-check"},all,h("strong",{}, "Выбрать все")),rows));
    }
    const selected = () => checks.flatMap((c,i)=>c.checked ? [i+1] : []);
    for (const option of options || []) {
        box.append(act(option,()=>apply(option), "small"));
    }
    return {box, selected};
}
