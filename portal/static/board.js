import {taskDirections} from "./task-access.js";
import { h, url, icon, isExternal, can, firstName, getName, exBadge, mapped, labels, when } from "./ui.js";

export const taskStatus = {
    todo: "К выполнению",
    doing: "В работе",
    blocked: "Заблокирована",
    done: "Завершено"
};
export const normalizeStatus = (s)=>[
        "in_progress",
        "active",
        "doing"
    ].includes(s) ? "doing" : s === "blocked" ? "blocked" : [
        "done",
        "closed"
    ].includes(s) ? "done" : "todo";

export function overdue(task) {
    const due = task.end || task.deadline;
    return due && task.status !== "archived" && normalizeStatus(task.status) !== "done" && Date.parse(due) < Date.now();
}

export function taskBoard(rows, people, events, move, pending, practice = false) {
    let dragged = null;
    const board = h("div", {class:"board", "aria-label":"Канбан по статусам"});
    const clearTarget = () => board.querySelector(".drop-target")?.classList.remove("drop-target");

    function ticket(task) {
        const editable = task.can_move && (practice || can("task.save", task)) && !isExternal(task) && !pending.has(task.id);
        const due = task.end || task.deadline;
        const project = events.find(e => e.event_type === "event" && e.project && e.project === task.project);
        const parts = [...(task.checklist || []), ...(task.subtasks || [])];
        const assignees = (task.assignees || []).map(id => getName(people, id));
        const select = editable && h("select", {
            "aria-label": "Статус задачи «" + firstName(task) + "»",
            onchange: event => move(task, event.currentTarget.value)
        }, Object.entries(taskStatus).map(([key, title]) => h("option", {
            value:key, selected:key === normalizeStatus(task.status)
        }, title)));
        const card = h("article", {class:"ticket", "data-task":task.id, draggable:editable ? "true" : "false"},
            h("div", {class:"ticket-top"},
                h("span", {class:"tiny"}, task.visibility === "groups" ? "Группы · " + task.audience_names.join(", ") : taskDirections(task) || "Без направления"), isExternal(task) && exBadge()),
            practice ? h("strong", {class:"ticket-title"}, firstName(task))
                : h("a", {class:"ticket-title", href:url("tasks",task.id), draggable:"false"}, firstName(task)),
            project && h("div", {class:"tiny"}, firstName(project)),
            h("div", {class:"card-foot"},
                task.priority && task.priority !== "normal" &&
                    h("span", {class:"priority " + task.priority}, mapped(labels.priority,task.priority)),
                due && h("span", {class:overdue(task) ? "overdue" : "tiny"}, when(due)),
                parts.length > 0 && h("span", {class:"tiny",title:"Чек-лист и подзадачи"},
                    icon("check"), " ", parts.filter(p => p.done).length, "/", parts.length),
                task.comments?.length > 0 && h("span", {class:"tiny",title:"Комментарии"}, icon("chat"), " ", task.comments.length)),
            h("div", {class:"ticket-base"},
                h("div", {class:"ticket-owner"}, icon("user"), assignees.join(", ") || "Без исполнителя"),
                select && h("label", {class:"ticket-change", title:"Изменить статус"},
                    "Статус", icon("right"), select)));
        if (editable) {
            card.addEventListener("dragstart", event => {
                if (event.target !== card) return;
                dragged = task;
                event.dataTransfer.effectAllowed = "move";
                event.dataTransfer.setData("text/plain", task.id);
                card.classList.add("moving");
            });
            card.addEventListener("dragend", () => {
                dragged = null;
                clearTarget();
                card.classList.remove("moving");
            });
        }
        return card;
    }
    for (const [key, title] of Object.entries(taskStatus)) {
        const group = rows.filter(task => normalizeStatus(task.status) === key);
        const column = h("section", {class:"column lane-" + key, "aria-label":title},
            h("h3", {}, title, h("span", {}, group.length)),
            group.map(ticket), !group.length && h("p", {class:"empty-lane"}, "Нет задач"));
        column.addEventListener("dragover", event => {
            if (!dragged) return;
            clearTarget();
            if (normalizeStatus(dragged.status) === key) return;
            event.preventDefault();
            event.dataTransfer.dropEffect = "move";
            column.classList.add("drop-target");
        });
        column.addEventListener("drop", event => {
            if (!dragged) return;
            event.preventDefault();
            clearTarget();
            move(dragged, key);
        });
        board.append(column);
    }
    return board;
}
