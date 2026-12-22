import { session, h, act, actions, can, link, nav, status, panel, sectionHead, back, table,
    records, record, field, grid, formDialog, readFields, command, confirmAction, when, empty } from "./ui.js";

const leap = {feb28:"28 февраля", mar1:"1 марта", skip:"Пропустить год"};
const hint = "Каждый год создаётся отдельный черновик. Зал и техника резервируются после одобрения конкретной заявки.";

function settings(row, create = false) {
    const form = {
        years_ahead:field("На сколько лет вперёд", "number", row.years_ahead || 1, {min:1,step:1,required:true}),
        through_year:field("Последний год включительно", "number", row.through_year || "", {placeholder:"Без ограничения",step:1}),
        leap_day:field("29 февраля в обычный год", "select", row.leap_day || "feb28", {choices:leap})
    };
    if (create) form.timezone = field("Часовой пояс серии", "text", session.zone, {required:true});
    else form.template_event = field("Образец для будущих заявок","select","",{
        choices:{"":"Сохранить текущий",...Object.fromEntries(row.editions.filter(e=>e.event && e.status==="confirmed").map(e=>[e.event,e.year+" · "+e.title]))},
        hint:"Уже созданные заявки сохранят свои даты и состав."
    });
    formDialog(create ? "Ежегодное мероприятие" : "Настройки серии", [
        h("p",{},hint),grid(Object.values(form))
    ], key=>command(create ? "series.create" : "series.update", {
        id:row.id,...(create ? {} : {version:row.version}), ...readFields(form)
    },key), create ? "Создать серию" : "Сохранить",create ? {after:result=>nav("series",result.id)} : {});
}

export function annualControl(event) {
    if (event.series_id) return link("Серия · "+event.edition_year,"series",event.series_id,"btn");
    if (event.event_type==="event" && event.status==="confirmed" && event.owner===session.me.id && can("series.create"))
        return act("Повторять ежегодно",()=>settings(event,true),"","calendar");
    return null;
}

function addYear(row) {
    const occupied = new Set(row.editions.map(e=>e.year));
    let next = row.first_year + 1;
    while (occupied.has(next)) next++;
    const year = field("Год", "number", next, {min:row.first_year+1,max:row.through_year || 9998,step:1,required:true});
    const options = {"series.generate":"Подготовить заявку","series.skip":"Пропустить этот год"};
    const choices = Object.fromEntries(Object.entries(options).filter(([op]) => can(op)));
    const action = field("Действие", "select", Object.keys(choices)[0], {choices});
    formDialog("Выбрать год",[grid(year,action),h("p",{},"Пропущенный год не создаётся повторно. Дату отдельного выпуска можно изменить в его заявке.")],
        key=>{
            if (occupied.has(year.read())) throw Error("Этот год уже есть в списке.");
            return command(action.read(),{id:row.id,year:year.read()},key);
        },"Применить");
}

export async function seriesPage(id) {
    if (!id) {
        const rows=await records("series");
        return [sectionHead("Ежегодные мероприятия",hint),
            panel("Серии",rows.length ? table(["Название","Первый год","Последний год","Статус"],rows.map(r=>[
                link(r.title,"series",r.id),r.first_year,r.through_year || "Без ограничения",status(r.status)
            ])) : empty("Серий пока нет","Откройте своё утверждённое мероприятие и нажмите «Повторять ежегодно».","calendar"),
            link("К мероприятиям","events","","btn small"))];
    }
    const r=await record("series",id), active=r.status==="active", own=r.owner===session.me.id;
    const change=own && can("series.update");
    const buttons=actions(own && active && (can("series.generate") || can("series.skip")) && act("Выбрать год",()=>addYear(r),"primary","plus"),
        change && act("Настройки",()=>settings(r)),
        can("series.update") && (own || active) && confirmAction(active ? "Приостановить" : "Возобновить",
            active ? "Создание новых заявок остановится. Все текущие заявки и брони сохранятся." : "Планировщик снова будет создавать заявки.",
            "series.update",{id:r.id,version:r.version,status:active ? "paused":"active"},""));
    return [back("Ежегодные мероприятия","series"),sectionHead(r.title,
        [r.timezone,"Горизонт в годах — "+r.years_ahead,r.through_year ? "До "+r.through_year+" включительно" : "Без конечной даты",
            "Вместо 29 февраля — "+leap[r.leap_day]].join(" · "), buttons),
        r.generation_error && h("div",{class:"alert"},"Не удалось подготовить следующий год. "+r.generation_error),
        panel("Мероприятия по годам",[h("p",{class:"sub"},hint),
            table(["Год","Начало","Состояние","Заявка","Мероприятие",""],r.editions.map(e=>[
                e.year,e.start && when(e.start),status(e.status),e.project && link(e.title,"requests",e.project),
                e.event ? link("Открыть","events",e.event) : "—",
                e.status==="draft" && active && own && can("series.skip") ? confirmAction("Пропустить","Черновик за "+e.year+" год будет закрыт. Остальные годы сохранятся.",
                    "series.skip",{id:r.id,year:e.year},"small") : ""
            ]),"Выпусков пока нет")],status(r.status))];
}
