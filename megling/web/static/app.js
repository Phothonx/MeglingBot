// Raid panel: a tiny hash-routed page over the JSON API (megling/web/raid_api.py).
// All user data goes through textContent (h() below), never innerHTML.
"use strict";

const app = document.getElementById("app");
const ABSENT = "absent";
const UNASSIGNED = "unassigned"; // quick signup: coming, no role yet

// -- Helpers ---------------------------------------------------------------------

function h(tag, attrs = {}, ...children) {
  const el = document.createElement(tag);
  for (const [key, value] of Object.entries(attrs)) {
    if (key.startsWith("on")) el.addEventListener(key.slice(2), value);
    else if (value !== false && value != null) el.setAttribute(key, value === true ? "" : value);
  }
  for (const child of children.flat(Infinity)) {
    if (child != null && child !== false) el.append(child instanceof Node ? child : String(child));
  }
  return el;
}

async function api(method, path, body) {
  const options = { method };
  if (method !== "GET") {
    options.headers = { "Content-Type": "application/json" };
    options.body = JSON.stringify(body || {});
  }
  const response = await fetch("/api/" + path, options);
  const data = await response.json().catch(() => ({}));
  if (response.status === 401 || response.status === 403) {
    show(h("div", { class: "center" }, h("h1", {}, "Access ended"), h("p", { class: "muted" }, data.error)));
    throw new Error(data.error);
  }
  if (!response.ok) throw new Error(data.error || response.statusText);
  return data;
}

let toastTimer;
function toast(message, error = false) {
  const el = document.getElementById("toast");
  el.textContent = message;
  el.className = error ? "error" : "";
  el.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => (el.hidden = true), 3000);
}

// Run an API action: on success re-render the page, on error only report it,
// so whatever the user typed stays in the form.
async function act(promise, success) {
  try {
    await promise;
  } catch (error) {
    toast(error.message, true);
    return;
  }
  if (success) toast(success);
  await route();
}

function show(...nodes) {
  app.replaceChildren(...nodes);
}

const formatTime = (iso) =>
  new Date(iso).toLocaleString(undefined, { dateStyle: "full", timeStyle: "short" });

function toInputValue(iso) {
  const d = new Date(iso);
  const pad = (n) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

// Shown in the picker before typing a search, whatever custom emojis the server has.
const COMMON_EMOJIS = [
];
const CUSTOM_EMOJI = /^<(a?):\w+:(\d{13,20})>$/;
const emojiUrl = (text) => {
  const match = CUSTOM_EMOJI.exec(text.trim());
  return match && `https://cdn.discordapp.com/emojis/${match[2]}.${match[1] ? "gif" : "png"}`;
};

// Faded placeholder cards that fill an empty list.
const ghostCards = () => h("div", { class: "list" }, [1, 2, 3].map(() => h("div", { class: "card ghost" })));

// -- Emoji picker ------------------------------------------------------------------

let emojiData = null; // {server, bot, unicode}, loaded once per page load
const MAX_RESULTS = 160;

// A searchable window; calls onPick(text) with the chosen emoji.
async function openEmojiPicker(onPick) {
  const search = h("input", { type: "search", placeholder: "Search emojis…" });
  const results = h("div", { class: "emoji-results" });
  const dialog = h("dialog", {
    class: "emoji-dialog",
    onclose: () => dialog.remove(),
    onclick: (e) => e.target === dialog && dialog.close(), // backdrop click
  }, h("div", { class: "row" }, search, h("button", { onclick: () => dialog.close() }, "✕")), results);

  const choose = (text) => { onPick(text); dialog.close(); };
  const button = (text, title, content) =>
    h("button", { type: "button", title, onclick: () => choose(text) }, content);
  const custom = (e) => button(e.text, `:${e.name}:`, h("img", { src: e.url, alt: e.name, loading: "lazy" }));
  const standard = (e) => button(e.e, e.n, e.e);
  const section = (label, buttons) => buttons.length
    ? h("div", {}, h("div", { class: "muted small" }, label), h("div", { class: "emoji-grid" }, buttons))
    : null;

  const render = () => {
    const query = search.value.trim().toLowerCase();
    const { server, bot, unicode } = emojiData;
    if (!query) {
      results.replaceChildren(...[
        section("This server", server.map(custom)),
        section("Bot emojis", bot.map(custom)),
        section("Common", COMMON_EMOJIS.map((e) => standard({ e, n: e }))),
        h("p", { class: "muted small" }, "Type to search all emojis."),
      ].filter(Boolean));
      return;
    }
    const matches = [
      ...[...server, ...bot].filter((e) => e.name.toLowerCase().includes(query)).map(custom),
      ...unicode.filter((e) => e.n.includes(query)).map(standard),
    ].slice(0, MAX_RESULTS);
    results.replaceChildren(matches.length
      ? h("div", { class: "emoji-grid" }, matches)
      : h("p", { class: "muted" }, "No emoji found."));
  };

  search.addEventListener("input", render);
  document.body.append(dialog);
  dialog.showModal();
  search.focus();
  try {
    emojiData ||= await api("GET", "emojis");
    render();
  } catch (error) {
    toast(error.message, true);
    dialog.close();
  }
}

// Custom emojis are images: the "emoji" class sizes them like the text around them.
const icon = (role) =>
  role.icon_url ? h("img", { class: "emoji", src: role.icon_url, alt: role.name }) : role.icon;
const avatar = (member) => (member.avatar ? h("img", { src: member.avatar, alt: "" }) : null);

// -- Raids -----------------------------------------------------------------------

async function raidsPage() {
  const raids = await api("GET", "raids");
  return [
    h("h1", {}, "Live raids"),
    raids.length
      ? h("div", { class: "list" }, raids.map((raid) =>
        h("a", { class: "card", href: `#raid/${raid.id}` },
          h("div", {},
            h("strong", {}, raid.title),
            h("div", { class: "muted" }, formatTime(raid.time), " · led by ", raid.leader.name)),
          h("div", { class: "row" },
            raid.pending ? h("span", { class: "badge pending" }, "starting") : null,
            h("span", { class: "badge" }, `${raid.signed}/${raid.capacity}`)))))
      : ghostCards(),
  ];
}

function memberChip(member, raid) {
  const move = h("select", {
    title: "Move to…",
    onchange: (e) => {
      const role = e.target.value;
      e.target.value = "";
      moveMember(raid, member.id, role);
    },
  },
    h("option", { value: "" }, "⇄"),
    raid.roles.map((role) => h("option", { value: role.id }, role.name)),
    h("option", { value: UNASSIGNED }, "No role"),
    h("option", { value: ABSENT }, "Absent"));
  return h("div", {
    class: "member", draggable: "true",
    ondragstart: (e) => e.dataTransfer.setData("text/plain", member.id),
  }, avatar(member), h("span", { class: "name" }, member.name), h("span", { class: "muted" }, `#${member.rank}`), move);
}

// `key`: a role id, UNASSIGNED or ABSENT (what signups and moves use)
function roleColumn(raid, key, title, slots) {
  const members = raid.signups.filter((s) => s.role === key);
  return h("div", {
    class: "card role",
    ondragover: (e) => { e.preventDefault(); e.currentTarget.classList.add("over"); },
    ondragleave: (e) => e.currentTarget.classList.remove("over"),
    ondrop: (e) => { e.preventDefault(); moveMember(raid, e.dataTransfer.getData("text/plain"), key); },
  },
    h("h3", {}, h("span", {}, title), h("span", { class: "muted" }, slots ? `${members.length}/${slots}` : members.length)),
    members.map((member) => memberChip(member, raid)));
}

function moveMember(raid, userId, role) {
  const member = raid.signups.find((s) => s.id === userId);
  if (!role || !member || member.role === role) return;
  act(api("POST", `raids/${raid.id}/move`, { user: userId, role }));
}

async function raidPage(id) {
  const raid = await api("GET", `raids/${id}`);
  const title = h("input", { value: raid.title, maxlength: 100 });
  const time = h("input", { type: "datetime-local", value: toInputValue(raid.time) });
  return [
    h("p", {}, h("a", { href: "#raids" }, "← Live raids")),
    h("h1", {}, raid.title, raid.pending ? h("span", { class: "badge pending" }, "signups closed") : null),
    h("div", { class: "card" },
      h("div", { class: "row" },
        h("label", { class: "grow" }, "Title", title),
        h("label", {}, "Start time (your timezone)", time),
        h("button", {
          onclick: () => time.value
            ? act(api("PATCH", `raids/${id}`, { title: title.value, time: new Date(time.value).toISOString() }), "Raid updated")
            : toast("Pick a start time", true),
        }, "Save")),
      h("p", { class: "muted" }, "Led by ", raid.leader.name, ". Postponing after the start ping reopens signups.")),
    h("h2", {}, "Roster ", h("span", { class: "muted" }, "— drag members between roles")),
    h("div", { class: "roster" },
      raid.roles.map((role) => roleColumn(raid, role.id, h("span", {}, icon(role), " ", role.name), role.slots)),
      roleColumn(raid, UNASSIGNED, "❔ No role", 0),
      roleColumn(raid, ABSENT, "🚫 Absent", 0)),
    h("div", { class: "actions" },
      h("button", {
        class: "primary",
        onclick: () => confirm("Start the raid? The card is frozen into a recap.") &&
          act(api("POST", `raids/${id}/start`).then(() => (location.hash = "#raids")), "Raid started"),
      }, "⚔️ Start raid"),
      h("button", {
        class: "danger",
        onclick: () => confirm("Cancel this raid?") &&
          act(api("POST", `raids/${id}/cancel`).then(() => (location.hash = "#raids")), "Raid cancelled"),
      }, "Cancel raid")),
  ];
}

// -- Templates -------------------------------------------------------------------

async function templatesPage() {
  const templates = await api("GET", "templates");
  return [
    h("div", { class: "row page-head" }, h("h1", { class: "grow" }, "Your templates"),
      h("a", { href: "#template/" }, h("button", { class: "primary" }, "New template"))),
    templates.length
      ? h("div", { class: "list" }, templates.map((t) =>
        h("a", { class: "card", href: `#template/${t.id}` },
          h("strong", {}, t.name),
          h("span", { class: "muted" }, t.roles.map((role) => [icon(role), " "])))))
      : ghostCards(),
  ];
}

let pendingCopy = null; // set by "Duplicate", consumed by the new-template page

async function templatePage(id) {
  const existing = id ? (await api("GET", "templates")).find((t) => t.id === id) : null;
  if (id && !existing) throw new Error("No such template");
  const copy = id ? null : pendingCopy;
  pendingCopy = null;
  const t = existing || copy ||
    { name: "", description: "", url: "", image: "", roles: [{ name: "", icon: "", slots: 5 }] };
  const fields = {
    name: h("input", { value: t.name, maxlength: 50 }),
    description: h("textarea", { maxlength: 1000 }, t.description),
    url: h("input", { value: t.url, placeholder: "https://…" }),
    image: h("input", { value: t.image, placeholder: "https://…" }),
  };
  // Role order matters: the first 25 are the ones offered in the Discord menu.
  // Reorder by dragging the ⠿ handle.
  const rows = h("tbody");
  let dragged = null;
  rows.addEventListener("dragover", (e) => {
    const target = e.target.closest("tr");
    if (!dragged || !target || target === dragged) return;
    e.preventDefault();
    const { top, height } = target.getBoundingClientRect();
    rows.insertBefore(dragged, e.clientY < top + height / 2 ? target : target.nextSibling);
  });
  rows.addEventListener("drop", (e) => e.preventDefault());
  const addRow = (role) => {
    const emoji = h("input", { value: role.icon, placeholder: "🛡️ or :shield:" });
    const preview = h("img", { class: "emoji-preview", alt: "" });
    const updatePreview = () => {
      const url = emojiUrl(emoji.value);
      preview.hidden = !url;
      if (url) preview.src = url;
    };
    emoji.addEventListener("input", updatePreview);
    updatePreview();
    const row = h("tr", {},
      h("td", { class: "handle" },
        h("span", {
          class: "grip", draggable: "true", title: "Drag to reorder",
          ondragstart: (e) => {
            dragged = row;
            row.classList.add("dragging");
            e.dataTransfer.effectAllowed = "move";
            e.dataTransfer.setData("text/plain", "");
            e.dataTransfer.setDragImage(row, 16, 16);
          },
          ondragend: () => { row.classList.remove("dragging"); dragged = null; },
        }, "⠿")),
      h("td", {}, h("input", { value: role.name, placeholder: "Tank", maxlength: 20 })),
      h("td", {}, h("div", { class: "emoji-field" }, preview, emoji,
        h("button", {
          type: "button", title: "Pick an emoji",
          onclick: () => openEmojiPicker((text) => {
            emoji.value = text;
            emoji.dispatchEvent(new Event("input"));
            emoji.focus();
          }),
        }, "😀"))),
      h("td", {}, h("input", { type: "number", min: 1, max: 99, value: role.slots })),
      h("td", {}, h("button", { onclick: () => row.remove(), title: "Remove" }, "✕")));
    rows.append(row);
  };
  t.roles.forEach(addRow);

  const save = () => {
    const roles = [...rows.children].map((row) => {
      const [roleName, roleIcon, slots] = row.querySelectorAll("input");
      return { name: roleName.value, icon: roleIcon.value, slots: Number(slots.value) };
    });
    const body = {
      id: existing?.id, // edit (or rename) this one; none: create
      name: fields.name.value,
      description: fields.description.value, url: fields.url.value, image: fields.image.value, roles,
    };
    act(api("PUT", "templates", body).then(() => (location.hash = "#templates")), "Template saved");
  };

  return [
    h("p", {}, h("a", { href: "#templates" }, "← Templates")),
    h("h1", {}, existing ? existing.name : copy ? "Copy of a template" : "New template"),
    h("div", { class: "card" },
      h("div", { class: "row" },
        h("label", { class: "grow" }, "Name", fields.name),
        h("label", { class: "grow" }, "Title link (optional)", fields.url),
        h("label", { class: "grow" }, "Image (optional)", fields.image)),
      h("label", {}, "Description (Discord markdown)", fields.description),
      h("h2", {}, "Roles"),
      h("table", { class: "roles" }, h("thead", {}, h("tr", {}, ["", "Name", "Emoji", "Slots", ""].map((c) => h("td", { class: "muted" }, c)))), rows),
      h("button", { onclick: () => addRow({ name: "", icon: "", slots: 5 }) }, "+ Add role"),
      h("p", { class: "muted small" },
        "The first 25 roles appear in the Discord menu; the ones after the dashed line are assigned from this panel.")),
    h("div", { class: "actions" },
      h("button", { class: "primary", onclick: save }, "Save"),
      existing && h("button", {
        onclick: () => {
          pendingCopy = { ...existing, id: undefined, name: `${existing.name} (copy)`.slice(0, 50) };
          location.hash = "#template/";
        },
      }, "Duplicate"),
      existing && h("button", {
        class: "danger",
        onclick: () => confirm(`Delete ${existing.name}?`) &&
          act(api("DELETE", `templates/${existing.id}`).then(() => (location.hash = "#templates")), "Template deleted"),
      }, "Delete")),
  ];
}

// -- History ---------------------------------------------------------------------

async function historyPage() {
  const entries = await api("GET", "history");
  return [
    h("h1", {}, "History"),
    entries.length
      ? h("div", { class: "list" }, entries.map((e) =>
        h("div", { class: "card" },
          h("div", {},
            h("strong", {}, e.title),
            h("div", { class: "muted" }, formatTime(e.time), " · led by ", e.leader.name),
            e.roster.map((role) => h("div", {}, icon(role), " ", h("strong", {}, role.name, ": "), role.members.join(", ")))),
          h("span", { class: "badge" }, e.roster.reduce((n, role) => n + role.members.length, 0)))))
      : h("p", { class: "muted" }, "No finished raid yet."),
  ];
}

// -- Routing ---------------------------------------------------------------------

// Pages return their content; only the latest navigation is shown, so a slow
// page can't replace the one the user moved on to.
let navigation = 0;

async function route() {
  const current = ++navigation;
  const [page, ...rest] = (location.hash.slice(1) || "raids").split("/");
  const arg = decodeURIComponent(rest.join("/"));
  const tab = { raid: "raids", template: "templates" }[page] || page;
  document.querySelectorAll("nav a").forEach((a) => a.classList.toggle("active", a.dataset.page === tab));
  try {
    const nodes =
      page === "raid" ? await raidPage(arg)
      : page === "templates" ? await templatesPage()
      : page === "template" ? await templatePage(arg)
      : page === "history" ? await historyPage()
      : await raidsPage();
    if (current === navigation) show(...nodes);
  } catch (error) {
    if (current === navigation) toast(error.message, true);
  }
}

async function init() {
  const me = await api("GET", "me").catch(() => null);
  if (!me) return;
  document.getElementById("guild").textContent = "· " + me.guild;
  document.getElementById("me").replaceChildren(avatar(me) || "", me.name);
  window.addEventListener("hashchange", route);
  await route();
}

init();
