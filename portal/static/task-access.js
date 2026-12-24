import {session, h, act, actions, api, modal, formDialog, grid, field, ds} from "./ui.js";

export const SUPPORT = "internal-support";

export function taskDirections(row) {
    return row.directions?.map(id => row.direction_names?.[id] || ds([id])).join(", ") || "";
}

export function taskAudience(row) {
    const names = row.audience_names?.join(", ");
    const internal = row.directions?.filter(id => id.startsWith("internal-")) || [];
    const groups = row.direction_audience || session.me.direction_audience;
    const allowed = [...new Set(internal.flatMap(id => groups?.[id] || []))];
    const label = row.visibility === "groups"
        ? "Группы · " + (names || "выбранные в карточке") + ". Также автор, исполнители и глава техгруппы."
        : internal.length
            ? (allowed.length ? "Глава и группы · " + allowed.join(", ") + "." : "Только глава техгруппы.")
              + " Чтобы добавить исполнителя вне направления, выберите видимость по группам."
        : row.directions?.length
            ? "Участники любого выбранного направления, исполнители и глава техгруппы."
            : "Автор, исполнители и глава техгруппы.";
    return label + " Нужен доступ к задачам." + (row.project ? " Учитывается приватность заявки." : "");
}

export function directionManager() {
    const names = session.me.iam_groups;
    function edit(row = {}) {
        const name = field("Название", "text", row.name, {required:true, wide:true, max:90});
        const groups = field("Кто входит в направление", "many", row.groups, {
            wide:true, choices:names, hint:"При пустом выборе направление видит только глава техгруппы. " +
                "Изменения действуют и для старых задач с видимостью по направлениям."
        });
        formDialog(row.id ? "Настроить направление" : "Новое направление", grid(name, groups),
            () => api("/api/v1/task-directions", {method:"POST", body:{
                id:row.id, version:row.version, name:name.read(), groups:groups.read()
            }}));
    }
    modal("Направления задач", [
        h("p", {class:"muted"}, "Внутренние направления доступны в задачах. Направления заявок и чаты мероприятий задаются отдельно."),
        actions(act("Новое направление", () => edit(), "primary", "plus")),
        ...session.me.internal_directions.map(row => h("div", {class:"drive-row"},
            h("div", {}, h("strong", {}, row.name),
                h("div", {class:"tiny"}, row.groups.map(id => names[id]).join(", ") || "Только глава техгруппы")),
            act("Настроить", () => edit(row), "small", "edit")))
    ]);
}

export function visibilityFields(row) {
    const visibility = field("Кто увидит задачу", "select", row.visibility || "directions", {wide:true,
        choices:{directions:"По направлениям", groups:"Только выбранные группы"}});
    const visibility_groups = field("Группы IAM", "many", row.visibility_groups || [], {
        wide:true, choices:session.me.iam_groups,
        hint:"Направления служат для фильтрации. Любая выбранная группа получает доступ к задаче."
    });
    const locked = row.visibility === "groups" && row.owner !== session.me.id && !session.me.task_chief;
    visibility.control.disabled = locked;
    if (locked) visibility_groups.control.querySelectorAll("input").forEach(el => el.disabled = true);
    const help = h("small", {class:"wide", "aria-live":"polite"});
    return {visibility, visibility_groups, help, bind(fields) {
        function update() {
            visibility_groups.el.hidden = visibility.read() !== "groups";
            const names = visibility_groups.read().map(id => session.me.iam_groups[id]);
            help.textContent = taskAudience({visibility:visibility.read(), audience_names:names,
                directions:fields.directions.read(), project:fields.project.read()})
                + (locked ? " Видимость меняет автор или глава." : "");
        }
        for (const f of [visibility, visibility_groups, fields.directions, fields.project]) {
            f.control.addEventListener("change", update);
        }
        update();
    }};
}
