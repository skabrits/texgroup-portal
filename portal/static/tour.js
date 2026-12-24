import { h, act, actions, session, can, canAction, icon, link, url, sectionHead, back } from "./ui.js";
import { taskBoard } from "./board.js";

function lessons() {
    return [
        {
            id:"tasks", title:"Поставить задачу", icon:"board", route:"board", go:"Открыть канбан",
            allowed:can("task.save"), example:"Проверить два радиомикрофона",
            steps:[
                ["Откройте канбан", "В меню выберите «Задачи» и откройте «Канбан». Чтобы подготовить микрофоны к концерту, сначала создайте карточку.", "Новая задача"],
                ["Назначьте исполнителя", "Укажите название и направление «Звук». Выберите себя в «Исполнителях», чтобы карточка появилась по фильтру «Мои задачи».", "Сохранить"],
                ["Начните работу", "Перетащите карточку из первой колонки во вторую. На телефоне поменяйте статус внизу карточки.", "В работе"],
                ["Закройте задачу", "Проверьте оба микрофона и отметьте чек-лист. При завершении освобождается невыданная часть связанных броней.", "Завершено"]
            ],
            result:"Карточка находится в колонке «Завершено». Внутри доступны комментарии и журнал изменений."
        },
        {
            id:"request", title:"Подать заявку", icon:"requests", route:"requests", go:"Перейти в заявки",
            allowed:can("request.create") && can("request.submit"), example:"Концерт · Большой зал · 18:00",
            steps:[
                ["Выберите время", "Проверьте зал в календаре. Откройте «Заявки» или выберите «Заявка на мероприятие» в разделе «Мероприятия».", "Новая заявка"],
                ["Укажите, что нужно", "Заполните название, время и помещение. Выберите «Звук», укажите два микрофона и время на монтаж.", "Сохранить черновик"],
                ["Передайте заявку команде", "Проверьте карточку и приложите ТЗ. Черновик видит только его автор. Нажмите кнопку отправки и подтвердите её.", "Отправить заявку"]
            ],
            result:"Заявка на рассмотрении. После одобрения концерт появится в календаре. До этого уже можно писать команде."
        },
        {
            id:"discuss", title:"Согласовать мероприятие", icon:"check", route:"requests", go:"Открыть очередь",
            allowed:canAction("request.approve"), example:"Концерт · Звук · На рассмотрении",
            steps:[
                ["Найдите актуальную версию", "В заявках выберите статус «На рассмотрении». Сверьте версию, зал, время и направление.", "Открыть заявку"],
                ["Проверьте ресурсы", "Убедитесь, что на монтаж хватит времени и оба микрофона доступны. Если чего-то не хватает, запросите уточнение.", "Одобрить"],
                ["Подтвердите решение", "В окне решения проверьте, что одобряете именно эту версию. Понадобится право принятия решения по всем направлениям.", "Подтвердить решение"]
            ],
            result:"Откройте «Мероприятия» и найдите концерт. Из его карточки можно перейти к связанным записям и добавить задачу."
        },
        {
            id:"qr", title:"Взять и вернуть технику", icon:"equipment", route:"desk", go:"На рабочий стол",
            allowed:can("stock.take"), example:"Радиомикрофон № 2",
            steps:[
                ["Возьмите микрофон", "На рабочем столе откройте «Взять по QR» и сканируйте этикетку вещи. Камера не нужна для этого примера.", "Сканировать микрофон"],
                ["Доставьте в зал", "Микрофон в списке «У меня». Проверьте весь список перед сканированием кода помещения. Переносятся все вещи на руках.", "Сканировать зал"],
                ["Передайте следующей смене", "После концерта коллега со своего телефона сканирует микрофон в том же режиме. Теперь вещь на нём.", "Забрать из зала"],
                ["Верните на хранение", "Коллега проверяет состав партии и сканирует код комнаты, помеченной как склад.", "Сканировать склад"]
            ],
            result:"Микрофон снова на хранении. В карточке видно, кто работал с ним последним. Весь путь доступен и без камеры."
        },
        {
            id:"catalog", title:"Завести склад и оборудование", icon:"rooms", route:"rooms", go:"Открыть помещения",
            allowed:can("room.save") && can("equipment.save"), example:"Склад у сцены · Полка 2",
            steps:[
                ["Создайте помещение", "В «Помещениях» выберите «Добавить помещение». Задайте название и включите «Склад», чтобы QR комнаты оформлял возврат.", "Сохранить помещение"],
                ["Заведите микрофоны", "В «Оборудовании» добавьте позицию, выберите поштучный учёт и начальный остаток 2. Укажите склад и полку.", "Сохранить оборудование"],
                ["Проверьте этикетки", "Откройте печать QR-этикеток. Выберите нужные экземпляры и проверьте один код через «Поиск по QR».", "Проверить QR"]
            ],
            result:"У каждого микрофона свой номер. Если вещь доступна для заявок, включите «Показывать организаторам»."
        },
        {
            id:"invite", title:"Пригласить организатора", icon:"user", route:"iam", go:"Открыть центр доступа",
            allowed:session.me.iam_admin, example:"Внешние организаторы · Организатор",
            steps:[
                ["Создайте группу", "В Центре доступа откройте «Группы». Создайте группу с одной ролью «Организатор». Оставьте коллекции пустыми.", "Создать группу"],
                ["Назначьте до входа", "Нажмите «Пригласить». Введите адрес, проверьте сервис входа и отметьте новую группу. Приглашение также создаётся в организации Vaultwarden.", "Пригласить"],
                ["Дождитесь сверки", "Проверьте вкладку «Приглашения» и статус «Синхронизировано». Передайте человеку адрес портала.", "Проверить приглашение"]
            ],
            result:"Организатор войдёт с приглашённого адреса и сможет подавать свои заявки. Сменить группу можно ещё до первого входа."
        }
    ];
}

function practiceTask(example) {
    const title = h("input", {class:"standalone", value:example, maxlength:160});
    const sound = h("input", {type:"checkbox", checked:true});
    const mine = h("input", {type:"checkbox", checked:true});
    const items = ["Проверить батарейки", "Проверить сигнал в зале"].map(text =>
        h("label", {}, h("input", {type:"checkbox"}), text));
    const form = h("div", {class:"practice-fields"},
        h("label", {}, "Название", title), h("label", {}, sound, "Звук"),
        h("label", {}, mine, "Исполнитель — я"));
    const checks = h("div", {class:"practice-fields"}, items);

    return (step, draw, status) => {
        if (step === 0) {
            title.value = example;
            sound.checked = mine.checked = true;
            for (const item of items) item.firstChild.checked = false;
            return null;
        }
        if (step === 1) return form;
        const sample = {
            id:"practice", title:title.value.trim() || example, directions:sound.checked ? ["sound"] : [],
            assignees:mine.checked ? ["me"] : [], status:status || ["", "", "todo", "doing", "done"][step],
            can_move:true, checklist:items.map(label => ({done:label.firstChild.checked}))
        };
        const move = (_, next) => draw(({todo:2, doing:3, blocked:2, done:4})[next], next);
        const board = taskBoard([sample], [{id:"me", name:"Я"}], [], move, new Set(), true);
        const lane = board.querySelector(".lane-" + sample.status);
        requestAnimationFrame(() => board.scrollLeft = lane.offsetLeft - board.offsetLeft);
        if (step === 3) {
            checks.onchange = () => draw(step, sample.status);
            return [board, checks];
        }
        return board;
    };
}

function practice(lesson) {
    const exercise = lesson.id === "tasks" ? practiceTask(lesson.example) : null;
    const panel = h("section", {class:exercise ? "practice practice-tasks" : "practice", "aria-live":"polite"});
    let step = 0;
    function draw(index, status) {
        step = index;
        const complete = step === lesson.steps.length;
        const [title, text, button] = lesson.steps[step] || ["Готово", lesson.result];
        const progress = h("progress", {max: lesson.steps.length, value:step, "aria-label":"Пройдено шагов"});
        panel.replaceChildren(
            h("div", {class:"practice-head"}, icon(lesson.icon), lesson.example),
            h("div", {class:"practice-body"},
                h("div", {class:"practice-progress"}, progress, complete ? "Пройдено" : "Шаг " + (step + 1) + " из " + lesson.steps.length),
                h("h2", {}, title), h("p", {}, text), exercise?.(step, draw, status),
                actions(step > 0 && act("Назад", () => draw(step-1), "", "left"),
                    !complete && act(button, () => draw(step+1), "primary"),
                    complete && act("Повторить", () => draw(0)),
                    complete && lesson.allowed && link(lesson.go, lesson.route, "", "btn primary"))));
        if (step > 0 && !status) panel.querySelector(".primary, button:last-child")?.focus({preventScroll:true});
    }
    draw(0);
    return [back("Все уроки", "tour"), sectionHead(lesson.title, "Учебный пример. Действия внутри урока не записываются в портал."),
        panel, h("p", {class:"tour-links"}, link("Читать инструкцию", "guide", lesson.id),
            !lesson.allowed && link("Проверить нужные роли", "guide", "access"))];
}

export function tourPage(id) {
    const all = lessons();
    const selected = all.find(lesson => lesson.id === id);
    if (selected) return practice(selected);
    const available = all.filter(item => item.allowed);
    const options = available.length ? available : all;
    const cards = rows => h("div", {class:"lesson-grid"}, rows.map(item =>
        h("a", {href:url("tour", item.id)}, icon(item.icon), h("div", {},
            h("strong", {}, item.title), h("small", {}, item.example)), icon("right"))));
    return [
        sectionHead("С чего начать", "Выберите задачу и пройдите её на учебном примере. Реальные данные для этого не нужны.",
            link("Все инструкции", "guide", "", "btn")),
        !available.length && h("p", {class:"tour-links"}, "У вас доступ к просмотру. ", link("Как получить права", "guide", "access")),
        cards(options),
        available.length > 0 && available.length < all.length &&
            h("details", {class:"other-lessons"}, h("summary", {}, "Примеры для других ролей"), cards(all.filter(item => !item.allowed))),
        h("div", {class:"tour-links"}, link("Права и роли", "guide", "access"),
            link("Telegram", "guide", "telegram"), link("Закупки и документы", "guide", "finance"),
            session.me.wiki?.dev && link("Разработчикам", "dev"))
    ];
}
