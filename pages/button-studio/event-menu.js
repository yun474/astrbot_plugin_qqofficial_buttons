// 事件菜单：新建时选择菜单类型的弹窗，以及事件菜单的“触发事件”“生效群”设置区。

import { createListField } from "./list-field.js";
import { pickUsers } from "./user-picker.js";

export const MENU_KINDS = {
  general: {
    icon: "⌘",
    title: "通用菜单",
    desc: "用户发送自定义指令，或 LLM 调用时弹出。适合功能导航、常用指令。",
  },
  event: {
    icon: "⚡",
    title: "事件菜单",
    desc: "有人进群、退群、加好友，或机器人被拉进群时自动发送。适合欢迎语、入群指引。",
  },
};

// {{at}} 在不同事件里艾特的人不同，勾选时一并说明。
const EVENT_HINTS = {
  bot_join: "{{at}} 艾特拉机器人进群的人",
  member_join: "{{at}} 艾特新成员",
  member_leave: "{{at}} 艾特退群的人",
  friend_add: "在私聊发送，{{at}} 艾特新好友",
};

const el = (tag, className, text) => {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
};

export const kindOf = (preset) => (preset?.kind === "event" ? "event" : "general");

// 侧边栏副标题：事件菜单列出绑定的事件，比 ID 更好认。
export function eventSummary(preset, events) {
  const labels = (preset.events ?? []).map(
    (value) => events.find((item) => item.value === value)?.label ?? value,
  );
  return labels.join(" · ") || "未选择事件";
}

// 返回 "general" / "event"，取消时返回 null。
export function chooseMenuKind() {
  return new Promise((resolve) => {
    const previousFocus = document.activeElement;
    const overlay = el("div", "confirm-overlay");
    overlay.setAttribute("role", "dialog");
    overlay.setAttribute("aria-modal", "true");
    overlay.setAttribute("aria-labelledby", "kind-dialog-title");
    const card = el("div", "confirm-card kind-dialog");
    const title = el("h3", "", "新建菜单");
    title.id = "kind-dialog-title";
    card.append(title, el("p", "", "选择菜单类型，创建后不能更改。"));

    const finish = (value) => {
      document.removeEventListener("keydown", onKey, true);
      overlay.remove();
      previousFocus?.focus?.();
      resolve(value);
    };
    const onKey = (event) => {
      if (event.key !== "Escape") return;
      event.stopPropagation();
      finish(null);
    };

    const options = el("div", "kind-options");
    for (const [kind, info] of Object.entries(MENU_KINDS)) {
      const option = el("button", "kind-option");
      option.type = "button";
      option.dataset.kind = kind;
      option.append(
        el("span", `kind-icon kind-${kind}`, info.icon),
        el("strong", "", info.title),
        el("small", "", info.desc),
      );
      option.addEventListener("click", () => finish(kind));
      options.append(option);
    }
    const actions = el("div", "confirm-actions");
    const cancel = el("button", "", "取消");
    cancel.type = "button";
    cancel.addEventListener("click", () => finish(null));
    actions.append(cancel);
    card.append(options, actions);
    overlay.append(card);
    overlay.addEventListener("click", (event) => {
      if (event.target === overlay) finish(null);
    });
    document.addEventListener("keydown", onKey, true);
    document.body.append(overlay);
    options.querySelector("button").focus();
  });
}

// 事件菜单设置区；onChange 在用户修改后调用，由工作台标记未保存。
export function createEventFields(root, { bridge, bots, toast, onChange }) {
  let draft = null;
  let events = [];

  const eventBlock = el("div", "wide list-block");
  eventBlock.append(el("span", "field-label", "触发事件（可多选）"));
  const chips = el("div", "event-chips");
  eventBlock.append(chips);

  const groupBlock = el("div", "wide list-block");
  const groupHead = el("div", "event-scope-head");
  groupHead.append(el("span", "field-label", "生效群"));
  const scope = el("div", "segmented");
  scope.setAttribute("role", "group");
  scope.setAttribute("aria-label", "生效群");
  const allButton = el("button", "", "所有群");
  const someButton = el("button", "", "指定群");
  for (const button of [allButton, someButton]) button.type = "button";
  scope.append(allButton, someButton);
  groupHead.append(scope);
  const groupList = el("div");
  const groupHint = el("small", "event-scope-hint");
  groupBlock.append(groupHead, groupList, groupHint);
  const friendHint = el("small", "event-scope-hint", "只勾选了加好友：私聊不分群，对所有新好友生效。");

  root.append(eventBlock, groupBlock, friendHint);

  const groups = createListField(groupList, {
    title: "生效群",
    hint: "只在这些群里发送；指定了某个群的事件菜单优先于对所有群生效的那份。",
    placeholder: "群 OpenID",
    emptyText: "还没有指定群",
    maxItems: 100,
    onChange: (items) => {
      if (!draft) return;
      draft.event_groups = items;
      onChange();
      render();
    },
  });
  const pickButton = el("button", "", "选择群");
  pickButton.type = "button";
  groups.actions.append(pickButton);

  // 群 OpenID 按机器人区分；选择群时用当前机器人，手动添加的机器人没有会话记录，改用已连接的。
  async function connectedBot() {
    await bots.ensure();
    const current = bots.bot;
    if (current && current.kind !== "manual") return current;
    return bots.bots.find((bot) => bot.kind !== "manual") ?? null;
  }

  async function chooseGroups() {
    if (!draft) return false;
    try {
      const bot = await connectedBot();
      if (!bot) {
        toast("没有已连接的 QQ 机器人，无法列出群，可在列表里直接添加群 OpenID。", true);
        return false;
      }
      const ids = await pickUsers(bridge, draft.event_groups ?? [], {
        endpoint: "panels/targets",
        params: { bot: bot.id, scope: "group" },
        title: "选择群",
        noun: "群",
        hint: `列出机器人 ${bot.id} 待过、有人说过话的群。QQ 给每个机器人的群 ID 不同；群里发送 /sid 可以查看群 ID。`,
        placeholder: "搜索群 ID 或来源名称，也可直接输入 ID",
        unsupportedText: "当前 AstrBot 版本不记录群（需要 v4.29.4 及以上），请直接输入群 ID 添加。",
        failedText: "无法加载群，可直接添加输入的 ID。",
        emptyText: "没有匹配的群。在群里唤醒一次机器人后即可搜到，也可直接添加该 ID。",
      });
      if (!ids || !draft) return false;
      draft.event_groups = ids;
      onChange();
      render();
      return true;
    } catch (error) {
      toast(error.message, true);
      return false;
    }
  }

  pickButton.addEventListener("click", chooseGroups);
  allButton.addEventListener("click", () => {
    if (!draft || !draft.event_groups?.length) return;
    draft.event_groups = [];
    onChange();
    render();
  });
  // 没有群时切到“指定群”直接打开选择窗，取消则仍是所有群，不会留下空的指定列表。
  someButton.addEventListener("click", () => {
    if (!draft || draft.event_groups?.length) return;
    chooseGroups();
  });

  // 勾选框只建一次，之后只同步勾选状态，键盘操作时焦点不会丢。
  function buildChips() {
    chips.replaceChildren();
    for (const item of events) {
      const chip = el("label", "event-chip");
      const input = el("input");
      input.type = "checkbox";
      input.value = item.value;
      input.addEventListener("change", () => {
        if (!draft) return;
        const picked = new Set(draft.events);
        if (input.checked) picked.add(item.value);
        else picked.delete(item.value);
        draft.events = events.map((e) => e.value).filter((value) => picked.has(value));
        onChange();
        render();
      });
      const copy = el("span", "event-chip-copy");
      copy.append(el("strong", "", item.label), el("small", "", EVENT_HINTS[item.value] ?? ""));
      chip.append(input, copy);
      chips.append(chip);
    }
  }

  function render() {
    root.classList.toggle("hidden", kindOf(draft) !== "event");
    if (kindOf(draft) !== "event") return;
    if (chips.childElementCount !== events.length) buildChips();
    for (const input of chips.querySelectorAll("input")) {
      input.checked = draft.events.includes(input.value);
      input.closest(".event-chip").classList.toggle("checked", input.checked);
    }
    const groupEvents = draft.events.some((value) => events.find((e) => e.value === value)?.group);
    const scoped = Boolean(draft.event_groups?.length);
    groupBlock.classList.toggle("hidden", !groupEvents);
    friendHint.classList.toggle("hidden", groupEvents || !draft.events.includes("friend_add"));
    allButton.classList.toggle("active", !scoped);
    someButton.classList.toggle("active", scoped);
    groupList.classList.toggle("hidden", !scoped);
    groupHint.textContent = scoped
      ? "只在这些群发送。加好友事件不受此限制。"
      : "对机器人所在的所有群生效；某个群另有指定了它的事件菜单时，那个群改发那一份。";
    if (scoped) groups.set(draft.event_groups);
  }

  return {
    setEvents(list) {
      events = list ?? [];
      buildChips();
    },
    set(value) {
      draft = value;
      render();
    },
  };
}
