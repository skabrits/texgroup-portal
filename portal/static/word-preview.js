import {act, actions, asyncButton, h} from "./ui.js";

export function pageViewer(load, {text, signature, renderText, describe} = {}) {
    const reader = h("section", {class:"wf-reader", "aria-label":"Предпросмотр документа"});
    const status = h("span", {class:"wf-counter", "aria-live":"polite"});
    const sheet = h("div", {class:"wf-paper"});
    const viewport = h("div", {class:"wf-viewport", tabindex:"0"}, sheet);
    const prev = button("‹", "Предыдущая страница", () => show(index - 1));
    const next = button("›", "Следующая страница", () => show(index + 1));
    const smaller = button("−", "Уменьшить", () => resize(scale - 25));
    const larger = button("+", "Увеличить", () => resize(scale + 25));
    const fit = button("100%", "По ширине", () => resize(100));
    let pages, index = 0, scale = 100;

    function button(label, title, callback) {
        const control = act(label, callback, "small");
        control.setAttribute("aria-label", title);
        control.title = title;
        return control;
    }
    function resize(value) {
        scale = value;
        smaller.disabled = scale <= 50;
        larger.disabled = scale >= 300;
        fit.textContent = scale + "%";
        sheet.style.width = scale + "%";
        sheet.style.maxWidth = 8.4 * scale + "px";
        if (scale === 100) viewport.scrollLeft = 0;
    }
    function show(pageIndex) {
        index = pageIndex;
        const page = pages[index];
        status.textContent = (index + 1) + " / " + pages.length;
        prev.disabled = index === 0;
        next.disabled = index === pages.length - 1;
        sheet.replaceChildren(h("img", {class:"wf-page", alt:"Страница " + (index + 1),
            src:"data:image/jpeg;base64," + page.image}));
        if (signature) {
            for (const [left, top, width, height] of page.signatures) {
                sheet.append(h("img", {class:"wf-ink", alt:"Моя подпись", src:"data:image/png;base64," + signature,
                    style:{left:left*100+"%", top:top*100+"%", width:width*100+"%", height:height*100+"%"}}));
            }
        }
        viewport.scrollTop = viewport.scrollLeft = 0;
    }
    const navigation = actions(prev, status, next);
    const zoom = actions(smaller, fit, larger);
    const toggle = (text || renderText) && act("Текст", () => {
        text.hidden = !text.hidden;
        navigation.hidden = zoom.hidden = viewport.hidden = !text.hidden;
        toggle.textContent = text.hidden ? "Текст" : "Страницы";
    }, "small");
    const expand = document.fullscreenEnabled && asyncButton("На весь экран", async () => {
        if (document.fullscreenElement === reader) await document.exitFullscreen();
        else await reader.requestFullscreen();
    }, "small");
    reader.addEventListener("fullscreenchange", () => {
        expand.textContent = document.fullscreenElement === reader ? "Свернуть" : "На весь экран";
    });
    const toolbar = h("div", {class:"wf-view-tools"}, navigation, zoom, actions(toggle, expand));

    async function render() {
        reader.replaceChildren(h("div", {class:"wf-reader-info", role:"status"}, "Готовлю страницы…"));
        try {
            const report = await load();
            pages = report.pages;
            if (renderText && report.text) text = renderText(report.text);
            if (text) text.hidden = true;
            show(0);
            resize(100);
            const messages = [];
            const note = describe?.(report, messages);
            reader.replaceChildren();
            if (messages.length) reader.append(h("div", {class:"alert warn wf-checks", role:"status"},
                messages.map(message => h("div", {}, message))));
            reader.append(toolbar, viewport);
            if (text) reader.append(text);
            if (note) reader.append(h("small", {class:"wf-reader-info wf-hint"}, note));
        } catch (error) {
            reader.replaceChildren(h("div", {class:"wf-reader-info", role:"alert"},
                error.message, act("Повторить", render, "small")));
            if (text) {
                text.hidden = false;
                reader.append(text);
            }
        }
    }
    render();
    return reader;
}
