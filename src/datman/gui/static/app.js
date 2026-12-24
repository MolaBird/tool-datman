"use strict";
// The page of `datman gui`. No library: plain DOM. Everything shown of an entry goes in as text, never as HTML.
(() => {
  const KEY = document.querySelector('meta[name="datman-key"]').content;
  const PAGE = 100;
  const MOST_PINNED = 12;
  const $ = (selector, root = document) => root.querySelector(selector);

  /** An element: h("div", {class: "x", onclick: f}, child, ...). Children that are null or false are left out. */
  function h(tag, props, ...children) {
    const el = document.createElement(tag);
    for (const [key, value] of Object.entries(props || {})) {
      if (value == null || value === false) continue;
      if (key === "class") el.className = value;
      else if (key.startsWith("on")) el.addEventListener(key.slice(2), value);
      else if (key in el && key !== "list") el[key] = value;
      else el.setAttribute(key, value === true ? "" : value);
    }
    for (const child of children.flat(Infinity)) if (child != null && child !== false) el.append(child);
    return el;
  }

  /** Put these children in place of what an element holds. */
  function fill(el, ...children) {
    el.replaceChildren(...children.flat(Infinity).filter((child) => child != null && child !== false));
    return el;
  }

  // --- what is asked for (kept in the address after '#') and how it is shown (kept by the browser) ---------------

  const view = { q: "", fuzzy: false, projects: [], tags: [], since: "", until: "", show: "normal", sort: "priority" };
  const ui = Object.assign(
    { layout: "list", side: true, dock: [], dockOpen: true, dockWide: false, dockWidth: 440, diffOnly: false, sections: {} },
    JSON.parse(localStorage.getItem("datman-gui") || "{}"),
  );
  const saveUi = () => localStorage.setItem("datman-gui", JSON.stringify(ui));
  const OPEN_AT_FIRST = { notes: true, tags: true, meta: true, files: false, origin: false, history: false };

  let state = { projects: [], tags: [], total: 0 };
  let rows = [];
  let total = 0;
  let loose = false;
  let carried = [];
  let known = -1; // the version of the index this page shows
  let lastUndo = null;
  let anchor = null; // where a range of selections starts
  let cursor = null; // the entry the keyboard is at
  let tagFilter = "";
  const selected = new Set();
  const open = new Set();
  const made = new Map(); // id -> {json, el}: the elements of the list, kept while their entry stays the same
  const details = new Map(); // id -> {json, data}

  function readAddress() {
    const p = new URLSearchParams(location.hash.slice(1));
    view.q = p.get("q") || "";
    view.fuzzy = p.get("z") === "1";
    view.projects = p.getAll("p");
    view.tags = p.getAll("t");
    view.since = p.get("from") || "";
    view.until = p.get("to") || "";
    view.show = p.get("show") || "normal";
    view.sort = p.get("sort") || "priority";
  }

  function writeAddress() {
    const p = new URLSearchParams();
    if (view.q) p.set("q", view.q);
    if (view.fuzzy) p.set("z", "1");
    view.projects.forEach((name) => p.append("p", name));
    view.tags.forEach((tag) => p.append("t", tag));
    if (view.since) p.set("from", view.since);
    if (view.until) p.set("to", view.until);
    if (view.show !== "normal") p.set("show", view.show);
    if (view.sort !== "priority") p.set("sort", view.sort);
    const text = p.toString();
    history.replaceState(null, "", location.pathname + location.search + (text ? "#" + text : ""));
  }

  // --- talking to datman ----------------------------------------------------------------------------------------

  async function api(path, body) {
    const options = { headers: { "X-Datman-Key": KEY } };
    if (body !== undefined) {
      options.method = "POST";
      options.headers["Content-Type"] = "application/json";
      options.body = JSON.stringify(body);
    }
    const answer = await fetch(path, options);
    const data = await answer.json().catch(() => ({ error: answer.statusText }));
    if (!answer.ok) throw Object.assign(new Error((data && data.error) || answer.statusText), { status: answer.status });
    return data;
  }

  const picture = (kind, id) => `/${kind}/${id}?key=${encodeURIComponent(KEY)}`;

  function question(extra) {
    const p = new URLSearchParams();
    if (view.q) p.set("q", view.q);
    if (view.fuzzy) p.set("fuzzy", "1");
    view.projects.forEach((name) => p.append("project", name));
    view.tags.forEach((tag) => p.append("tag", tag));
    if (view.since) p.set("since", view.since);
    if (view.until) p.set("until", view.until);
    p.set("show", view.show);
    p.set("sort", view.sort);
    for (const [key, value] of Object.entries(extra)) p.set(key, value);
    return "/api/entries?" + p;
  }

  let asked = 0;
  async function load(keep) {
    const mine = ++asked;
    try {
      const data = await api(question({ offset: 0, limit: keep ? Math.max(PAGE, rows.length) : PAGE }));
      if (mine !== asked) return; // a newer question is on its way
      rows = data.entries;
      total = data.total;
      loose = data.loose;
      carried = data.tags;
      known = Math.max(known, data.index);
      trouble = "";
    } catch (error) {
      if (mine !== asked) return;
      trouble = error.message;
      rows = [];
      total = 0;
      carried = [];
    }
    render();
    if (!keep) $("#main").scrollTop = 0;
  }

  let loadingMore = false;
  async function more() {
    if (loadingMore || rows.length >= total) return;
    loadingMore = true;
    const mine = asked;
    try {
      const data = await api(question({ offset: rows.length, limit: PAGE }));
      if (mine === asked) {
        const have = new Set(rows.map((row) => row.id));
        rows = rows.concat(data.entries.filter((row) => !have.has(row.id)));
        total = data.total;
        render();
      }
    } catch (error) {
      toast(error.message, { bad: true });
      return void (loadingMore = false);
    }
    loadingMore = false;
    if (rows.length < total && $("#more").getBoundingClientRect().top < innerHeight + 600) more(); // still in sight: on with it
  }

  async function detail(id) {
    const data = await api("/api/entry?id=" + encodeURIComponent(id));
    const json = JSON.stringify(data);
    const before = details.get(id);
    details.set(id, { json, data });
    return { data, changed: !before || before.json !== json };
  }

  /** Everything again: after a change made here or anywhere else. */
  async function refresh() {
    try {
      state = await api("/api/state");
      known = Math.max(known, state.index);
    } catch (error) {
      trouble = error.message;
    }
    await load(true);
    const wanted = new Set([...open, ...ui.dock]);
    await Promise.all(
      [...wanted].map((id) =>
        detail(id).catch(() => {
          details.delete(id);
          open.delete(id);
        }),
      ),
    );
    for (const id of open) paintBody(id);
    renderDock();
  }

  async function act(ids, what, value) {
    // Each copy on a network drive takes its time: many entries at once are worth a word.
    const waiting = ids.length > 20 ? toast(`Changing ${ids.length} entries…`, { stay: true }) : null;
    try {
      const done = await api("/api/act", { ids, do: what, value }).finally(() => waiting && waiting.remove());
      known = Math.max(known, done.index);
      const count = `${done.changed} ${done.changed === 1 ? "entry" : "entries"}`;
      if (done.failed.length) toast(`${done.failed.length} could not be changed. ${done.failed[0]}`, { bad: true, undo: done.undo });
      else if (!done.changed) toast("Nothing to change");
      else toast(ids.length > 1 ? `${done.label}: ${count}` : done.label, { undo: done.undo });
      if (done.undo) lastUndo = done.undo;
      await refresh();
      return true;
    } catch (error) {
      toast(error.message, { bad: true });
      return false;
    }
  }

  async function undo(token) {
    token = token || lastUndo;
    if (!token) return toast("Nothing to take back");
    if (token === lastUndo) lastUndo = null;
    try {
      const done = await api("/api/undo", { token });
      known = Math.max(known, done.index);
      toast(done.failed.length ? done.failed[0] : done.label, { bad: done.failed.length > 0 });
      await refresh();
    } catch (error) {
      toast(error.message, { bad: true });
    }
  }

  // --- small floating things ------------------------------------------------------------------------------------

  function toast(message, options = {}) {
    const box = h("div", { class: "toast" + (options.bad ? " bad" : "") }, h("span", null, message));
    if (options.undo) box.append(h("button", { onclick: () => (box.remove(), undo(options.undo)) }, "Undo"));
    $("#toasts").append(box);
    while ($("#toasts").children.length > 3) $("#toasts").firstChild.remove();
    if (!options.stay) setTimeout(() => box.remove(), options.undo || options.bad ? 9000 : 2600);
    return box;
  }

  let popup = null;
  function closePopup() {
    if (popup) popup.remove();
    popup = null;
  }

  function popover(near, content) {
    closePopup();
    popup = h("div", { class: "popup" }, content);
    document.body.append(popup);
    const box = near.getBoundingClientRect();
    const below = box.bottom + popup.offsetHeight + 8 < innerHeight;
    popup.style.left = Math.max(8, Math.min(box.left, innerWidth - popup.offsetWidth - 8)) + "px";
    popup.style.top = (below ? box.bottom + 4 : Math.max(8, box.top - popup.offsetHeight - 4)) + "px";
    const first = popup.querySelector("input, textarea, button");
    if (first) first.focus();
    return popup;
  }

  /** A menu of [label, action, hint] items; "-" draws a line. */
  function menu(near, items) {
    popover(
      near,
      items.filter(Boolean).map((item) =>
        item === "-"
          ? h("hr")
          : h("button", { class: "item", onclick: () => (closePopup(), item[1]()) }, h("span", null, item[0]), item[2] && h("small", null, item[2])),
      ),
    );
  }

  /** A small form in a popover: one field, Enter (Ctrl+Enter in a long field) or the button sends it. */
  function ask(near, { label, placeholder, value = "", long = false, list = null, button = "Save" }, send) {
    const field = long
      ? h("textarea", { placeholder, value, rows: 4 })
      : h("input", { type: "text", placeholder, value, list, autocomplete: "off" });
    const go = () => {
      const text = field.value.trim();
      if (!text) return field.focus();
      closePopup();
      send(text);
    };
    field.addEventListener("keydown", (event) => {
      if (event.key === "Enter" && (!long || event.ctrlKey || event.metaKey)) (event.preventDefault(), go());
    });
    popover(near, h("div", { class: "form" }, label && h("b", null, label), field, h("div", { class: "row" }, long && h("span", { class: "muted" }, "Ctrl+Enter"), h("button", { class: "primary", onclick: go }, button))));
    field.select();
  }

  async function copyText(text, what) {
    try {
      await navigator.clipboard.writeText(text);
    } catch (error) {
      const field = h("textarea", { value: text });
      document.body.append(field);
      field.select();
      document.execCommand("copy");
      field.remove();
    }
    toast(`Copied ${what}`);
  }

  async function copyPicture(id) {
    try {
      const image = new Image();
      image.src = picture("preview", id);
      await image.decode();
      const canvas = h("canvas", { width: image.naturalWidth || 1200, height: image.naturalHeight || 900 });
      canvas.getContext("2d").drawImage(image, 0, 0, canvas.width, canvas.height);
      const blob = await new Promise((done) => canvas.toBlob(done, "image/png"));
      await navigator.clipboard.write([new ClipboardItem({ "image/png": blob })]);
      toast("Copied the preview image");
    } catch (error) {
      toast("The browser did not let the image be copied: " + error.message, { bad: true });
    }
  }

  function copyMenu(near, row) {
    menu(near, [
      ["ID", () => copyText(row.id, "the ID"), row.id],
      ["Python line", () => copyText(`dm.get("${row.id}")`, "the Python line"), `dm.get("${row.id}")`],
      ["Local path", () => copyText(row.folder, "the local path"), row.folder],
      row.remote && ["Remote path", () => copyText(row.remote, "the remote path"), row.remote],
      row.preview && ["Preview image", () => copyPicture(row.id)],
      ["Name", () => copyText(row.name, "the name")],
    ]);
  }

  function lightbox(id, ids) {
    ids = (ids || rows.filter((row) => row.preview).map((row) => row.id)).slice();
    if (!ids.includes(id)) ids = [id];
    let at = ids.indexOf(id);
    const image = h("img", { alt: "" });
    const title = h("span");
    const close = () => (box.remove(), document.removeEventListener("keydown", keys, true));
    const step = (by) => show((at + by + ids.length) % ids.length);
    const original = h("a", { target: "_blank", rel: "noopener" }, "Open the original");
    const box = h("div", { id: "lightbox", onclick: (event) => event.target === box && close() }, image,
      h("div", { class: "caption" },
        ids.length > 1 && h("button", { onclick: () => step(-1) }, "←"), title, ids.length > 1 && h("button", { onclick: () => step(1) }, "→"),
        h("button", { onclick: () => copyPicture(ids[at]) }, "Copy image"), original, h("button", { onclick: close }, "Close")));
    function show(index) {
      at = index;
      const row = rows.find((item) => item.id === ids[at]) || (details.get(ids[at]) || {}).data || { id: ids[at], name: "" };
      image.src = original.href = picture("preview", ids[at]);
      title.textContent = `${row.name}  ·  ${row.when || ""}  ·  ${row.id}` + (ids.length > 1 ? `  (${at + 1}/${ids.length})` : "");
    }
    function keys(event) {
      if (event.key === "Escape") close();
      else if (event.key === "ArrowLeft") step(-1);
      else if (event.key === "ArrowRight") step(1);
      else return;
      event.stopPropagation();
      event.preventDefault();
    }
    document.addEventListener("keydown", keys, true);
    document.body.append(box);
    show(at);
  }

  /** A part that opens and closes smoothly. `build` runs when it is first opened. */
  function fold(isOpen, build) {
    const inner = h("div", { class: "inner" });
    const el = h("div", { class: "fold" + (isOpen ? " open" : "") }, inner);
    let built = false;
    el.set = (on) => {
      if (on && !built) (inner.append(build()), (built = true));
      inner.inert = !on;
      el.classList.toggle("open", on);
    };
    el.set(isOpen);
    return el;
  }

  // --- the filters on the left ----------------------------------------------------------------------------------

  function change(fields) {
    if (Object.keys(fields).some((field) => field !== "sort")) forget(); // what was selected may no longer be listed
    Object.assign(view, fields);
    writeAddress();
    syncControls();
    load(false);
  }

  function toggled(list, item) {
    return list.includes(item) ? list.filter((other) => other !== item) : list.concat(item);
  }

  function renderSide() {
    const tagState = (tag) => (view.tags.includes(tag) ? "on" : view.tags.includes("!" + tag) ? "out" : "");
    const cycle = (tag) => {
      const rest = view.tags.filter((item) => item !== tag && item !== "!" + tag);
      const now = tagState(tag);
      change({ tags: now === "" ? rest.concat(tag) : now === "on" ? rest.concat("!" + tag) : rest });
    };
    const counts = new Map(carried);
    const chosen = view.tags.map((tag) => tag.replace(/^!/, ""));
    const names = [...new Set([...chosen, ...carried.map(([tag]) => tag)])];
    const shownTags = names.filter((tag) => !tagFilter || tag.toLowerCase().includes(tagFilter.toLowerCase()) || chosen.includes(tag));
    const day = (back) => {
      const date = new Date(Date.now() - back * 864e5);
      return new Date(date.getTime() - date.getTimezoneOffset() * 6e4).toISOString().slice(0, 10);
    };
    const tagBox = h("input", { id: "tag-filter", type: "text", placeholder: "filter tags…", value: tagFilter, oninput: (event) => ((tagFilter = event.target.value), renderSide(), $("#tag-filter").focus()) });
    const side = $("#side");
    const hadFocus = document.activeElement && document.activeElement.id === "tag-filter";
    fill(side,
      h("h3", null, "Projects", view.projects.length > 0 && h("button", { class: "plain", onclick: () => change({ projects: [] }) }, "all")),
      h("div", { class: "option" + (view.projects.length ? "" : " on"), onclick: () => change({ projects: [] }) }, h("span", { class: "label" }, "All projects"), h("span", { class: "count" }, state.total)),
      state.projects.map(([name, count]) =>
        h("div", { class: "option" + (view.projects.includes(name) ? " on" : ""), title: name, onclick: (event) => change({ projects: event.ctrlKey || event.metaKey || event.shiftKey ? toggled(view.projects, name) : view.projects.length === 1 && view.projects[0] === name ? [] : [name] }) },
          h("span", { class: "label" }, name), h("span", { class: "count" }, count))),
      state.projects.length > 1 && h("div", { class: "muted", style: "font-size:11.5px;margin-top:3px" }, "Ctrl+click picks several"),
      h("h3", null, "Show"),
      h("div", { class: "segmented" }, [["normal", "Normal", "Everything that is not hidden"], ["starred", "★", "Starred only"], ["all", "All", "Hidden ones too"], ["hidden", "Hidden", "Hidden ones only"]].map(([value, label, title]) =>
        h("button", { class: view.show === value ? "on" : "", title, onclick: () => change({ show: value }) }, label))),
      h("h3", null, "Time", (view.since || view.until) && h("button", { class: "plain", onclick: () => change({ since: "", until: "" }) }, "clear")),
      h("div", { class: "dates" },
        h("span", { class: "muted" }, "from"), h("input", { type: "date", value: view.since, onchange: (event) => change({ since: event.target.value }) }),
        h("span", { class: "muted" }, "to"), h("input", { type: "date", value: view.until, onchange: (event) => change({ until: event.target.value }) })),
      h("div", { class: "quick" }, [["today", 0], ["7 days", 6], ["30 days", 29], ["1 year", 364]].map(([label, back]) =>
        h("button", { onclick: () => change({ since: day(back), until: "" }) }, label))),
      h("h3", null, "Tags", view.tags.length > 0 && h("button", { class: "plain", onclick: () => change({ tags: [] }) }, "clear")),
      names.length > 14 && tagBox,
      shownTags.length
        ? shownTags.map((tag) => h("div", { class: "option " + tagState(tag), title: "Click: must carry it. Again: must not. Again: either.", onclick: () => cycle(tag) },
            h("span", { class: "label" }, tag), h("span", { class: "count" }, counts.get(tag) || 0)))
        : h("div", { class: "muted" }, names.length ? "no tag like that" : "no tags among these entries"),
      state.unreadable > 0 && h("div", { class: "where", style: "color:var(--bad)" }, `${state.unreadable} entry folder${state.unreadable === 1 ? "" : "s"} cannot be read and ${state.unreadable === 1 ? "is" : "are"} left out. “datman verify” tells why.`),
      h("div", { class: "where" }, state.local ? `${state.local}` : "", h("br"), `datman ${state.version || ""}`),
    );
    if (hadFocus && $("#tag-filter")) $("#tag-filter").focus();
  }

  function syncControls() {
    if (document.activeElement !== $("#search")) $("#search").value = view.q;
    $("#fuzzy").checked = view.fuzzy;
    $("#sort").value = view.sort;
    for (const button of document.querySelectorAll("#layout button")) button.classList.toggle("on", button.dataset.layout === ui.layout);
    document.body.classList.toggle("grid", ui.layout === "grid");
    document.body.classList.toggle("no-side", !ui.side);
  }

  // --- the list -------------------------------------------------------------------------------------------------

  let trouble = "";

  function render() {
    renderSide();
    renderStatus();
    renderList();
    renderBatch();
    $("#all-tags").replaceChildren(...(state.tags || []).map((tag) => h("option", { value: tag })));
  }

  function renderStatus() {
    const words = total === 1 ? "entry" : "entries";
    const problem = trouble || state.problem;
    const reading = state.reading && "Reading the entries of this computer" + (state.reading[1] ? `: ${state.reading[0].toLocaleString()} of ${state.reading[1].toLocaleString()}…` : "…");
    fill($("#status"),
      problem
        ? h("span", { class: "problem" }, problem)
        : h("span", null, h("b", null, total.toLocaleString()), ` ${words}`, total < state.total ? ` of ${state.total.toLocaleString()}` : ""),
      loose && h("span", { class: "loose" }, `No entry holds “${view.q}” exactly: these come close.`),
      reading && h("span", { class: "loose" }, reading),
    );
    $("#more").textContent = rows.length < total ? `${rows.length} of ${total} shown, scroll for more` : "";
  }

  function renderList() {
    const list = $("#list");
    const here = new Set(rows.map((row) => row.id));
    for (const id of [...made.keys()]) if (!here.has(id)) (made.delete(id), open.delete(id));
    let refocus = null;
    for (const id of [...selected]) if (!here.has(id) && !selectedAll) selected.delete(id);
    const wanted = rows.map((row) => {
      const json = JSON.stringify(row);
      let item = made.get(row.id);
      if (!item) {
        open.delete(row.id); // it had left the list: it comes back closed
        const el = h("article", { class: "entry" }, headOf(row), h("div", { class: "fold" }, h("div", { class: "inner", inert: true })));
        el.dataset.id = row.id;
        item = { json, el };
        made.set(row.id, item);
      } else if (item.json !== json) {
        const active = document.activeElement;
        const mine = item.el.firstChild.contains(active);
        if (mine && active.matches("input[type=text], textarea")) return item.el; // a name being typed: repainted when it is done
        const again = mine && active.classList[0]; // the button that was clicked (the star) keeps the keyboard
        item.el.replaceChild(headOf(row), item.el.firstChild);
        item.json = json;
        refocus = (again && $("." + again, item.el.firstChild)) || refocus;
      }
      return item.el;
    });
    if (!rows.length && !trouble && !state.problem && !state.reading) {
      wanted.push(h("div", { class: "empty" }, state.total
        ? "No entry matches these filters."
        : ["No data is stored on this computer yet. Save the first entry from Python: ", h("code", null, 'dm.save("name", {"data.csv": table})')]));
    }
    let at = list.firstChild; // only what moved is touched: a field being typed in keeps its place and its text
    for (const el of wanted) {
      if (el === at) at = at.nextSibling;
      else list.insertBefore(el, at);
    }
    while (at) {
      const next = at.nextSibling;
      at.remove();
      at = next;
    }
    if (refocus) refocus.focus({ preventScroll: true }); // a row that was repainted or moved gives the keyboard back
    decorate();
  }

  /** What changes without the entry changing: selected, pinned, open, under the keyboard. */
  function decorate() {
    for (const [id, { el }] of made) {
      el.classList.toggle("selected", selected.has(id));
      el.classList.toggle("pinned", ui.dock.includes(id));
      el.classList.toggle("cursor", cursor === id);
      const box = $(".pick input", el);
      if (box) box.checked = selected.has(id);
    }
    document.body.classList.toggle("picking", selected.size > 0);
    $("#dock-count").textContent = ui.dock.length || "";
  }

  function headOf(row) {
    const starred = row.priority > 0;
    const facts = [row.when, `${row.author}@${row.host}`, row.size, `${row.files} file${row.files === 1 ? "" : "s"}`];
    if (row.notes) facts.push(`${row.notes} note${row.notes === 1 ? "" : "s"}`);
    return h("div", { class: "head", draggable: true,
        onclick: (event) => event.target.closest("button, input, a, label, .thumb") || toggleOpen(row.id),
        ondragstart: (event) => dragStart(event, row), ondragend: dragEnd,
        oncontextmenu: (event) => {
          if (event.shiftKey || event.target.closest("input, textarea, a")) return; // the browser's own menu
          event.preventDefault();
          moreMenu(spot(event.clientX, event.clientY), row);
        } },
      h("label", { class: "pick", title: "Select (x). Shift+click selects a range." }, h("input", { type: "checkbox", onclick: (event) => pick(row.id, event.shiftKey) })),
      h("div", { class: "thumb" + (row.preview ? "" : " none"), onclick: () => (ui.layout === "grid" && !open.has(row.id) ? toggleOpen(row.id) : row.preview && lightbox(row.id)) },
        row.preview ? h("img", { loading: "lazy", alt: "", draggable: false, src: picture("thumb", row.id) }) : "no preview"),
      h("div", { class: "main" },
        h("div", { class: "line1" },
          h("button", { class: "star" + (starred ? " on" : ""), title: starred ? "Take the star away (s)" : "Star it: starred entries come first (s)", onclick: () => act([row.id], "priority", starred ? 0 : 1) }, starred ? "★" : "☆"),
          h("span", { class: "name" }, row.name),
          row.priority < 0 && h("span", { class: "badge" }, "hidden"),
          row.stub && h("span", { class: "badge", title: "Only the record and the preview are on this computer. `datman fetch` brings the data files." }, "stub"),
          row.tags.map((tag) => h("button", { class: "chip", title: "Show the entries with this tag", onclick: () => change({ tags: toggled(view.tags.filter((item) => item !== "!" + tag), tag) }) }, tag))),
        h("div", { class: "line2" }, h("span", null, row.project), " · ", facts.join(" · "), " · ", h("span", { class: "mono" }, row.id)),
        h("div", { class: "line3" },
          row.note && h("span", { class: "pair said" }, `“${row.note}”`),
          row.brief.map(([key, value]) => h("span", { class: "pair" }, `${key}=`, h("b", null, value))))),
      h("div", { class: "tools" },
        h("button", { title: "Copy the ID, a path or the preview", onclick: (event) => copyMenu(event.currentTarget, row) }, "⧉ Copy"),
        h("button", { title: "More (also: right click on the entry)", onclick: (event) => moreMenu(event.currentTarget, row) }, "⋯")));
  }

  /** A place on the screen that a menu can open at, as an element would be. */
  const spot = (x, y) => ({ getBoundingClientRect: () => ({ left: x, right: x, top: y, bottom: y }) });

  function moreMenu(near, row) {
    menu(near, [
      ui.dock.includes(row.id) ? ["Take out of the comparison", () => pin(row.id), "p"] : ["Compare", () => pin(row.id), "p, or drag it to the right"],
      [selected.has(row.id) ? "Unselect" : "Select", () => pick(row.id), "x, or drag along the list"],
      "-",
      ["Rename…", () => rename(row)],
      row.priority < 0 ? ["Unhide", () => act([row.id], "priority", 0)] : ["Hide", () => act([row.id], "priority", -1), "abandoned data"],
      ["Add a note…", () => ask(near, { label: "Note", long: true, placeholder: "What should be remembered about this entry?", button: "Add" }, (text) => act([row.id], "note", text))],
      "-",
      ["Open the folder", () => api("/api/reveal", { id: row.id }).catch((error) => toast(error.message, { bad: true }))],
    ]);
  }

  function rename(row) {
    const item = made.get(row.id);
    const name = item && $(".name", item.el);
    if (!name) return;
    const field = h("input", { class: "name-edit", type: "text", value: row.name });
    const head = item.el.firstChild;
    head.draggable = false; // or the mouse could not mark text in the field
    let finished = false; // taking the field away makes it lose the focus, which asks to finish once more
    const done = (save) => {
      if (finished) return;
      finished = true;
      const text = field.value.trim();
      field.replaceWith(name);
      head.draggable = true;
      if (save && text && text !== row.name) act([row.id], "rename", text);
    };
    field.addEventListener("keydown", (event) => {
      if (event.key === "Enter") done(true);
      if (event.key === "Escape") done(false);
      event.stopPropagation();
    });
    field.addEventListener("blur", () => field.isConnected && done(false));
    name.replaceWith(field);
    field.focus();
    field.select();
  }

  // --- selecting and the bar for many at once -------------------------------------------------------------------

  let selectedAll = false; // the selection reaches beyond the entries loaded so far

  function pick(id, range) {
    const order = rows.map((row) => row.id);
    if (range && anchor && order.includes(anchor)) {
      const [from, to] = [order.indexOf(anchor), order.indexOf(id)].sort((a, b) => a - b);
      order.slice(from, to + 1).forEach((other) => selected.add(other));
    } else if (selected.has(id)) selected.delete(id);
    else selected.add(id);
    anchor = id;
    selectedAll = selectedAll && selected.size > 0; // "all" minus one still reaches beyond what is loaded
    decorate();
    renderBatch();
  }

  function forget() {
    selected.clear();
    selectedAll = false;
  }

  function clearSelection() {
    forget();
    decorate();
    renderBatch();
  }

  async function selectAll() {
    try {
      const data = await api(question({ offset: 0, limit: 0, ids: 1 }));
      data.ids.forEach((id) => selected.add(id));
      selectedAll = data.ids.length > rows.length;
      decorate();
      renderBatch();
    } catch (error) {
      toast(error.message, { bad: true });
    }
  }

  function renderBatch() {
    const bar = $("#batch");
    bar.hidden = selected.size === 0;
    if (!selected.size) return bar.replaceChildren();
    const ids = [...selected];
    const some = (what, value) => act(ids, what, value);
    const loaded = rows.filter((row) => selected.has(row.id));
    const theirTags = [...new Set(loaded.flatMap((row) => row.tags))].sort();
    fill(bar,
      h("span", { class: "n" }, `${ids.length} selected`),
      ids.length < total && h("button", { class: "linkish", onclick: selectAll }, `select all ${total}`),
      h("button", { title: "Show first", onclick: () => some("priority", 1) }, "★ Star"),
      h("button", { title: "Neither starred nor hidden", onclick: () => some("priority", 0) }, "Normal"),
      h("button", { title: "Leave out of lists unless asked for", onclick: () => some("priority", -1) }, "Hide"),
      h("button", { title: "Give all of them a tag: a group", onclick: (event) => ask(event.currentTarget, { label: `Tag ${ids.length} entries`, placeholder: "tag, another tag", list: "all-tags", button: "Add tag" }, (text) => some("tag", text)) }, "+ Tag"),
      h("button", { title: "Take a tag away from all of them", onclick: (event) => theirTags.length || selectedAll
          ? selectedAll
            ? ask(event.currentTarget, { label: "Remove a tag", placeholder: "tag", list: "all-tags", button: "Remove" }, (text) => some("untag", text))
            : menu(event.currentTarget, theirTags.map((tag) => [tag, () => some("untag", [tag])]))
          : toast("These entries carry no tags") }, "− Tag"),
      h("button", { onclick: (event) => ask(event.currentTarget, { label: `Note on ${ids.length} entries`, long: true, placeholder: "The same note goes to each of them", button: "Add" }, (text) => some("note", text)) }, "Note"),
      h("button", { title: "Put them side by side", onclick: () => pinMany(ids) }, "⇄ Compare"),
      h("button", { onclick: (event) => menu(event.currentTarget, [
          ["IDs", () => copyText(ids.join(" "), `${ids.length} IDs`), "for the command line"],
          ["Python list", () => copyText(JSON.stringify(ids), "the Python list")],
          [loaded.length < ids.length ? `Local paths of the ${loaded.length} loaded` : "Local paths", () => copyText(loaded.map((row) => row.folder).join("\n"), "the local paths")],
        ]) }, "⧉ Copy"),
      h("span", { class: "gap" }),
      h("button", { class: "plain", title: "Esc", onclick: clearSelection }, "✕"),
    );
  }

  // --- dragging entries to the comparison -----------------------------------------------------------------------

  let dragged = null; // the ids on their way

  function dragStart(event, row) {
    if (!sweep && alongTheList()) sweepStart(); // the browser saw a drag first, but the mouse is going along the list
    if (sweep || event.target.closest("input, textarea")) return event.preventDefault();
    pressEnd();
    dragged = selected.has(row.id) ? [...selected] : [row.id]; // a selected entry takes the selection along
    event.dataTransfer.setData("text/plain", dragged.join(" ")); // dropped into a terminal or an editor: the IDs
    event.dataTransfer.effectAllowed = "copy";
    const ghost = h("div", { class: "ghost" }, dragged.length > 1 ? `${dragged.length} entries` : row.name);
    document.body.append(ghost);
    event.dataTransfer.setDragImage(ghost, 12, 12);
    setTimeout(() => {
      ghost.remove();
      if (!dragged) return;
      $("#drop span").textContent = ui.dock.length ? "Drop here to add to the comparison" : "Drop here to compare";
      document.body.classList.add("dragging"); // a moment later: a page that changes under a starting drag loses it
    }, 0);
  }

  function dragEnd() {
    dragged = null;
    document.body.classList.remove("dragging");
    $("#drop").classList.remove("over");
  }

  $("#drop").addEventListener("dragover", (event) => {
    if (!dragged) return;
    event.preventDefault();
    event.dataTransfer.dropEffect = "copy";
    $("#drop").classList.add("over");
  });
  $("#drop").addEventListener("dragleave", () => $("#drop").classList.remove("over"));
  $("#drop").addEventListener("drop", (event) => {
    event.preventDefault();
    const ids = dragged || [];
    dragEnd();
    if (ids.length) pinMany(ids);
  });

  // --- selecting by dragging: along the list over entries, or from the empty space beside them -------------------

  const HOLD = 380; // milliseconds of holding still that select the entry under the mouse
  let press = null; // {id, x, y, lx, ly, timer}: the mouse went down and it is not yet clear what for
  let sweep = null; // {x0, y0, base, adding, x, y, band, dirty} while a drag selects

  $("#main").addEventListener("pointerdown", (event) => {
    if (event.button !== 0 || sweep) return;
    // Not on what is clicked or typed into, and not inside an open entry: text there is marked as usual.
    if (event.target.closest("button, input, a, label, textarea, select, #batch, .empty, .entry > .fold")) return;
    const entry = event.target.closest("#list > .entry");
    pressEnd();
    press = { id: entry ? entry.dataset.id : null, x: event.clientX, y: event.clientY, lx: event.clientX, ly: event.clientY };
    press.timer = setTimeout(() => press && press.id !== null && sweepStart(), HOLD);
    addEventListener("pointermove", pressMove, true);
    for (const kind of ["pointerup", "pointercancel"]) addEventListener(kind, pressEnd, true);
  });

  function pressMove(event) {
    [press.lx, press.ly] = [event.clientX, event.clientY];
    if (Math.hypot(press.lx - press.x, press.ly - press.y) < 3) return;
    if (press.id === null || alongTheList()) sweepStart();
    else pressEnd(); // across the list: the entry is being dragged to the comparison
  }

  /** Whether the mouse has set off up or down rather than sideways. */
  const alongTheList = () => press && Math.abs(press.ly - press.y) > Math.abs(press.lx - press.x);

  function pressEnd() {
    if (!press) return;
    clearTimeout(press.timer);
    removeEventListener("pointermove", pressMove, true);
    for (const kind of ["pointerup", "pointercancel"]) removeEventListener(kind, pressEnd, true);
    press = null;
  }

  function sweepStart() {
    const { id, x, y, lx, ly } = press;
    pressEnd();
    const band = h("div", { class: "band" });
    document.body.append(band);
    // Begun on a selected entry, the drag lets go of what it passes. Where it began is kept as a place in the list, which may scroll.
    sweep = { x0: x, y0: y + $("#main").scrollTop, base: new Set(selected), adding: id === null || !selected.has(id), x: lx, y: ly, band, dirty: true };
    document.body.classList.add("sweeping");
    getSelection().removeAllRanges();
    addEventListener("pointermove", sweepMove, true);
    addEventListener("pointerup", sweepEnd, true);
    addEventListener("pointercancel", sweepEnd, true);
    sweepFrame();
  }

  function sweepMove(event) {
    [sweep.x, sweep.y, sweep.dirty] = [event.clientX, event.clientY, true];
  }

  /** Once per picture on the screen: near an edge the list moves on, and what the band touches is the selection. */
  function sweepFrame() {
    if (!sweep) return;
    const main = $("#main");
    const edge = main.getBoundingClientRect();
    const by = sweep.y < edge.top + 36 ? -12 : sweep.y > edge.bottom - 36 ? 12 : 0;
    if (by) ((main.scrollTop += by), (sweep.dirty = true));
    if (sweep.dirty) {
      sweep.dirty = false;
      const began = sweep.y0 - main.scrollTop;
      const box = { left: Math.min(sweep.x0, sweep.x), right: Math.max(sweep.x0, sweep.x), top: Math.min(began, sweep.y), bottom: Math.max(began, sweep.y) };
      Object.assign(sweep.band.style, { left: box.left + "px", top: Math.max(box.top, edge.top) + "px", width: box.right - box.left + "px", height: Math.max(0, Math.min(box.bottom, edge.bottom) - Math.max(box.top, edge.top)) + "px" });
      selected.clear();
      sweep.base.forEach((id) => selected.add(id));
      for (const [id, { el }] of made) {
        const card = el.firstChild.getBoundingClientRect();
        if (card.bottom < box.top || card.top > box.bottom || card.right < box.left || card.left > box.right) continue;
        if (sweep.adding) selected.add(id);
        else selected.delete(id);
        anchor = id;
      }
      decorate();
      renderBatch();
    }
    requestAnimationFrame(sweepFrame);
  }

  function sweepEnd() {
    sweep.band.remove();
    sweep = null;
    document.body.classList.remove("sweeping");
    removeEventListener("pointermove", sweepMove, true);
    removeEventListener("pointerup", sweepEnd, true);
    removeEventListener("pointercancel", sweepEnd, true);
    // Letting go is also a click, which would open the entry: that one click is taken away.
    const swallow = (event) => (event.stopPropagation(), event.preventDefault());
    addEventListener("click", swallow, { capture: true, once: true });
    setTimeout(() => removeEventListener("click", swallow, true), 300);
  }

  // --- an open entry --------------------------------------------------------------------------------------------

  async function toggleOpen(id) {
    const item = made.get(id);
    if (!item) return;
    const inner = $(".fold > .inner", item.el);
    if (open.has(id)) {
      open.delete(id);
      item.el.classList.remove("open");
      inner.inert = true;
      setTimeout(() => open.has(id) || inner.replaceChildren(), 260);
      return;
    }
    open.add(id);
    try {
      await detail(id);
    } catch (error) {
      open.delete(id);
      return toast(error.message, { bad: true });
    }
    paintBody(id, true);
    inner.inert = false;
    requestAnimationFrame(() => open.has(id) && item.el.classList.add("open")); // a frame later: the opening is seen
  }

  function paintBody(id, force) {
    const item = made.get(id);
    const kept = details.get(id);
    if (!item || !kept || !open.has(id)) return;
    const inner = $(".fold > .inner", item.el);
    if (inner.dataset.json === kept.json && !force) return;
    if ($(".note-edit", inner) && !force) return; // a note is being rewritten: repainted when that is done
    const active = document.activeElement;
    const typed = {}; // what stands in the fields for a new note and a new tag is carried over
    let caret = null;
    for (const field of inner.querySelectorAll("[data-keep]")) {
      typed[field.dataset.keep] = field.value;
      if (field === active) caret = [field.dataset.keep, field.selectionStart, field.selectionEnd];
    }
    inner.dataset.json = kept.json;
    inner.replaceChildren(bodyOf(kept.data, typed));
    const again = caret && $(`[data-keep="${caret[0]}"]`, inner);
    if (again) (again.focus({ preventScroll: true }), again.setSelectionRange(caret[1], caret[2]));
  }

  function section(key, title, count, build) {
    const isOpen = key in ui.sections ? ui.sections[key] : OPEN_AT_FIRST[key];
    const body = fold(isOpen, () => h("div", null, build()));
    const head = h("button", { class: "section-head", "aria-expanded": String(isOpen), onclick: () => {
        const on = head.getAttribute("aria-expanded") !== "true";
        head.setAttribute("aria-expanded", String(on));
        body.set(on);
        ui.sections[key] = on;
        saveUi();
      } }, h("span", { class: "twist" }, "▶"), title, count != null && h("span", { class: "count" }, count));
    return h("section", { class: "section" }, head, body);
  }

  function bodyOf(d, typed = {}) {
    const one = (what, value) => act([d.id], what, value);
    /** Send what a field holds. The field is emptied at once and gets its text back if datman refuses. */
    const send = async (box, what) => {
      const text = box.value.trim();
      if (!text) return;
      box.value = "";
      if (await one(what, text)) return;
      const now = box.isConnected ? box : $(`[data-keep="${box.dataset.keep}"]`, (made.get(d.id) || {}).el || document);
      if (now && !now.value) now.value = text;
    };
    const noteBox = h("textarea", { placeholder: "Add a note…  (Ctrl+Enter saves)", rows: 2, value: typed.note || "" });
    noteBox.dataset.keep = "note";
    const addNote = () => send(noteBox, "note");
    noteBox.addEventListener("keydown", (event) => event.key === "Enter" && (event.ctrlKey || event.metaKey) && (event.preventDefault(), addNote()));
    const tagBox = h("input", { type: "text", placeholder: "add a tag…", list: "all-tags", autocomplete: "off", value: typed.tag || "" });
    tagBox.dataset.keep = "tag";
    const addTag = () => send(tagBox, "tag");
    tagBox.addEventListener("keydown", (event) => event.key === "Enter" && addTag());
    const source = d.source || {};
    const origin = [
      ["id", d.id, true], ["project", d.project], ["created", d.created], ["sealed", d.sealed], ["author", `${d.author} on ${d.host}`],
      d.renamed && ["sealed as", d.sealed_name], ["size", `${d.size} in ${d.files.length} data file${d.files.length === 1 ? "" : "s"}`],
      source.repo && ["repository", source.repo], source.commit && ["commit", `${source.commit}${source.dirty ? "  (with uncommitted changes)" : ""}`, true],
      source.script && ["script", source.script], ["local folder", d.folder, true], d.remote && ["remote folder", d.remote, true],
    ].filter(Boolean);
    const environment = h("div");
    return h("div", { class: "detail" + (d.preview ? "" : " bare") },
      d.preview && h("div", { class: "figure" }, h("img", { alt: "preview", src: picture("preview", d.id), onclick: () => lightbox(d.id) })),
      h("div", { class: "facts" },
        section("notes", "Notes", d.notes.length, () => [
          d.notes.map((note) => noteOf(d, note)),
          noteBox,
          h("div", { class: "row" }, h("button", { class: "primary", onclick: addNote }, "Add note"),
            d.removed.length > 0 && h("button", { class: "linkish", onclick: (event) => event.currentTarget.parentNode.nextSibling.classList.toggle("open") }, `${d.removed.length} removed`)),
          h("div", { class: "fold" }, h("div", { class: "inner" }, d.removed.map((note) =>
            h("div", { class: "note gone" }, h("div", { class: "note-head" }, h("span", null, note.when), h("span", null, note.by), h("span", { class: "gap" }),
              h("button", { style: "opacity:1", onclick: () => one("restore_note", note.id) }, "bring back")), h("div", { class: "note-text" }, note.text))))),
        ]),
        section("tags", "Tags", d.tags.length, () => h("div", { class: "row", style: "margin:0" },
          d.tags.map((tag) => h("span", { class: "chip" }, tag, h("span", { class: "x", title: "Remove this tag", onclick: () => one("untag", [tag]) }, "×"))),
          tagBox, h("button", { onclick: addTag }, "Add"))),
        section("meta", "Metadata", Object.keys(d.meta || {}).length, () => (Object.keys(d.meta || {}).length ? tree(d.meta, 0) : h("span", { class: "muted" }, "none"))),
        section("files", "Files", d.files.length, () => [
          d.stub && h("div", { class: "muted", style: "margin-bottom:4px" }, "The data files are not on this computer. ",
            h("button", { class: "linkish", onclick: () => copyText(`datman fetch ${d.id}`, "the command") }, `Copy “datman fetch ${d.id}”`)),
          h("table", null, d.files.map(([name, size]) => h("tr", null, h("td", { class: "mono", style: "color:inherit" }, name), h("td", { class: "muted" }, size)))),
        ]),
        section("origin", "Origin", null, () => [
          h("table", null, origin.map(([key, value, mono]) => h("tr", null, h("td", null, key),
            h("td", { class: mono ? "mono value" : "value", title: "Click to copy", onclick: () => copyText(String(value), key) }, String(value))))),
          h("div", { class: "row" }, h("button", { class: "linkish", onclick: async (event) => {
              event.currentTarget.disabled = true;
              const found = await api("/api/entry/environment?id=" + d.id).catch(() => null);
              environment.replaceChildren(found ? tree(found, 0) : h("span", { class: "muted" }, "The environment log on this computer does not tell."));
            } }, "Show the Python and package versions")),
          environment,
        ]),
        section("history", "History", d.history.length, () => h("div", { class: "history" },
          h("div", null, h("span", { class: "muted" }, d.sealed.slice(0, 16).replace("T", " ")), `  ${d.author} sealed the entry as “${d.sealed_name}”`),
          d.history.map((event) => h("div", null, h("span", { class: "muted" }, event.when), `  ${event.by} ${event.what}`)))),
      ));
  }

  function noteOf(d, note) {
    const text = h("div", { class: "note-text" }, note.text);
    const edit = () => {
      const field = h("textarea", { value: note.text, rows: Math.min(12, note.text.split("\n").length + 1) });
      const close = () => (form.replaceWith(text), paintBody(d.id)); // what changed meanwhile is shown now
      const save = async () => {
        const now = field.value.trim();
        if (!now || now === note.text || (await act([d.id], "edit_note", [note.id, now]))) close(); // refused: the text stays to be saved again
      };
      const form = h("div", { class: "note-edit" }, field, h("div", { class: "row" }, h("button", { class: "primary", onclick: save }, "Save"), h("button", { onclick: close }, "Cancel")));
      field.addEventListener("keydown", (event) => {
        if (event.key === "Enter" && (event.ctrlKey || event.metaKey)) save();
        if (event.key === "Escape") close();
        event.stopPropagation();
      });
      text.replaceWith(form);
      field.focus();
    };
    return h("div", { class: "note" },
      h("div", { class: "note-head" }, h("b", null, `#${note.n}`), h("span", null, note.when), h("span", null, note.by), note.sealed && h("span", null, "saved with the entry"), note.edited && h("span", null, `edited ${note.edited}`),
        h("span", { class: "gap" }),
        h("button", { title: "Edit this note", onclick: edit }, "✎ edit"),
        h("button", { title: "Remove this note. It can be brought back.", onclick: () => act([d.id], "remove_note", note.id) }, "✕ remove")),
      text);
  }

  /** Metadata as a tree whose branches open and close. Long lists are built when they are opened. */
  function tree(value, depth, most = 200) {
    const pairs = Array.isArray(value) ? value.map((item, index) => [index, item]) : Object.entries(value);
    const shownPairs = pairs.slice(0, most);
    const whole = h("div", { class: "tree" },
      shownPairs.map(([key, item]) => {
        const nested = item !== null && typeof item === "object" && Object.keys(item).length > 0;
        const plainList = Array.isArray(item) && item.every((x) => x === null || typeof x !== "object") && JSON.stringify(item).length <= 70;
        if (!nested || plainList) {
          const text = typeof item === "string" ? item : JSON.stringify(item);
          return h("div", { class: "leaf" }, h("span", { class: "key" }, key), h("span", { class: "value " + (item === null ? "null" : typeof item), title: "Click to copy", onclick: () => copyText(text, String(key)) }, text));
        }
        const isOpen = depth < 1 && Object.keys(item).length <= 30;
        const body = fold(isOpen, () => tree(item, depth + 1));
        const head = h("button", { class: "branch", "aria-expanded": String(isOpen), onclick: () => {
            const on = head.getAttribute("aria-expanded") !== "true";
            head.setAttribute("aria-expanded", String(on));
            body.set(on);
          } }, h("span", { class: "twist" }, "▶"), h("span", { class: "key" }, key), h("span", { class: "hint" }, Array.isArray(item) ? `[${item.length}]` : `{${Object.keys(item).length}}`));
        return h("div", null, head, body);
      }),
      pairs.length > shownPairs.length && h("button", { class: "linkish", onclick: () => whole.replaceWith(tree(value, depth, Infinity)) }, `… show the other ${pairs.length - shownPairs.length}`));
    return whole;
  }

  // --- the comparison -------------------------------------------------------------------------------------------

  function pin(id) {
    if (ui.dock.includes(id)) ui.dock = ui.dock.filter((other) => other !== id);
    else if (ui.dock.length >= MOST_PINNED) return toast(`The comparison holds ${MOST_PINNED} entries at most`);
    else (ui.dock.push(id), (ui.dockOpen = true));
    saveUi();
    decorate();
    renderDock();
  }

  function pinMany(ids) {
    const room = MOST_PINNED - ui.dock.length;
    const fresh = ids.filter((id) => !ui.dock.includes(id));
    ui.dock.push(...fresh.slice(0, room));
    if (fresh.length > room) toast(`The comparison holds ${MOST_PINNED} entries at most`);
    ui.dockOpen = true;
    saveUi();
    decorate();
    renderDock();
  }

  function flat(value, prefix, out) {
    if (value !== null && typeof value === "object" && !Array.isArray(value) && Object.keys(value).length) {
      for (const [key, item] of Object.entries(value)) flat(item, prefix ? `${prefix}.${key}` : key, out);
    } else out.set(prefix, value);
    return out;
  }

  let dockAsked = 0;
  async function renderDock() {
    const mine = ++dockAsked;
    const dock = $("#dock");
    document.body.classList.toggle("docked", ui.dockOpen && ui.dock.length > 0);
    document.body.classList.toggle("dock-wide", ui.dockWide);
    document.body.classList.toggle("diff-only", ui.diffOnly);
    document.documentElement.style.setProperty("--dock", ui.dockWidth + "px");
    $("#dock-count").textContent = ui.dock.length || "";
    if (!ui.dock.length) return dock.replaceChildren();
    // null: datman says there is no such entry (any more). undefined: it could not be asked just now, and the entry stays.
    const asked = await Promise.all(ui.dock.map((id) => (details.has(id) ? details.get(id).data : detail(id).then((got) => got.data).catch((error) => (error.status === 404 && !state.reading ? null : undefined)))));
    if (mine !== dockAsked) return;
    if (asked.includes(null)) {
      ui.dock = ui.dock.filter((id, index) => asked[index] !== null); // gone from this computer
      saveUi();
      return renderDock();
    }
    const found = asked.filter(Boolean);
    if (!found.length) return dock.replaceChildren(h("header", null, h("b", null, "Compare"), h("span", { class: "muted" }, "waiting for datman…")));
    const text = (value) => (value === undefined ? "" : typeof value === "string" ? value : JSON.stringify(value));
    const line = (label, values, plain) => {
      const differs = !plain && new Set(values.map((value) => JSON.stringify(value === undefined ? null : value))).size > 1;
      return h("tr", { class: differs ? "differs" : "same" }, h("th", null, label), values.map((value) => h("td", { title: "Click to copy", onclick: () => text(value) && copyText(text(value), label) }, text(value))));
    };
    const metas = found.map((d) => flat(d.meta || {}, "", new Map()));
    const keys = [...new Set(metas.flatMap((meta) => [...meta.keys()]))].filter(Boolean);
    const ids = found.map((d) => d.id);
    const same = keys.filter((key) => new Set(metas.map((meta) => JSON.stringify(meta.get(key) === undefined ? null : meta.get(key)))).size === 1).length;
    fill(dock,
      h("header", null, h("b", null, `Compare ${found.length}`),
        h("label", { title: `Leave out what all of them share: ${keys.length - same} of ${keys.length} metadata values differ` }, h("input", { type: "checkbox", checked: ui.diffOnly, onchange: (event) => ((ui.diffOnly = event.target.checked), saveUi(), renderDock()) }), "differences only"),
        h("button", { title: "Use the whole window", onclick: () => ((ui.dockWide = !ui.dockWide), saveUi(), renderDock()) }, ui.dockWide ? "⇥ Narrow" : "⇤ Wide"),
        h("button", { onclick: () => ((ui.dock = []), saveUi(), decorate(), renderDock()) }, "Clear"),
        h("button", { class: "plain", title: "Close; the entries stay in the comparison", onclick: () => ((ui.dockOpen = false), saveUi(), renderDock()) }, "✕")),
      h("table", { class: "compare", style: `width: max(100%, ${118 + found.length * 190}px)` },
        h("colgroup", null, h("col", { style: "width: 118px" }), found.map(() => h("col"))),
        h("tr", null, h("th", null, ""), found.map((d) => h("td", { class: "card" },
          d.preview ? h("img", { alt: "", src: picture("preview", d.id), onclick: () => lightbox(d.id, ids.filter((id, index) => found[index].preview)) }) : h("div", { class: "blank" }, "no preview"),
          h("button", { class: "unpin", title: "Take it out of the comparison", onclick: () => pin(d.id) }, "×"),
          h("span", { class: "name" }, (d.priority > 0 ? "★ " : "") + d.name)))),
        line("id", found.map((d) => d.id), true),
        line("project", found.map((d) => d.project)),
        line("created", found.map((d) => d.when)),
        line("tags", found.map((d) => d.tags.join(", "))),
        line("notes", found.map((d) => d.notes.map((note) => note.text).join("\n\n"))),
        h("tr", { class: "part" }, h("th", null, "metadata"), found.map(() => h("td"))),
        keys.map((key) => line(key, metas.map((meta) => meta.get(key)))),
        !keys.length && h("tr", null, h("th", null, ""), h("td", { class: "muted", colSpan: found.length }, "These entries carry no metadata."))));
  }

  // --- wiring ---------------------------------------------------------------------------------------------------

  let typed = 0;
  $("#search").addEventListener("input", (event) => {
    clearTimeout(typed);
    typed = setTimeout(() => change({ q: event.target.value.trim() }), 180);
  });
  const searchNow = (text) => (clearTimeout(typed), text !== view.q && change({ q: text }));
  $("#search").addEventListener("search", (event) => searchNow(event.target.value.trim())); // Enter, or the cross in the field
  $("#search").addEventListener("keydown", (event) => {
    if (event.key !== "Escape") return;
    event.preventDefault(); // the browser would empty the field without a word to anybody
    event.stopPropagation();
    if (event.target.value) ((event.target.value = ""), searchNow(""));
    else event.target.blur();
  });
  $("#fuzzy").addEventListener("change", (event) => change({ fuzzy: event.target.checked }));
  $("#sort").addEventListener("change", (event) => change({ sort: event.target.value }));
  $("#layout").addEventListener("click", (event) => {
    const layout = event.target.dataset.layout;
    if (layout) ((ui.layout = layout), saveUi(), syncControls());
  });
  $("#side-toggle").addEventListener("click", () => ((ui.side = !ui.side), saveUi(), syncControls()));
  $("#brand").addEventListener("click", (event) => (event.preventDefault(), change({ q: "", fuzzy: false, projects: [], tags: [], since: "", until: "", show: "normal", sort: "priority" })));
  $("#dock-toggle").addEventListener("click", () => {
    if (!ui.dock.length) return toast("Nothing to compare yet: drag two or more entries to the right edge");
    ui.dockOpen = !ui.dockOpen;
    saveUi();
    renderDock();
  });
  $("#help").addEventListener("click", (event) => popover(event.currentTarget, h("div", { class: "keys" },
    [["drag ↕", "over entries, or from the empty space: select them"], ["drag →", "an entry to the right edge: compare it"], ["right click", "the menu of an entry"],
     ["/", "search"], ["j  k", "next, previous entry"], ["Enter", "open or close it"], ["x", "select it"], ["s", "star it"], ["p", "compare it"], ["c", "copy its ID"],
     ["Ctrl+Z", "take the last change back"], ["Esc", "clear the selection, close"]].flatMap(([key, what]) => [h("kbd", null, key), h("span", null, what)]))));
  $("#dock-grip").addEventListener("pointerdown", (event) => {
    event.preventDefault();
    const move = (now) => {
      ui.dockWidth = Math.max(280, Math.min(innerWidth - 360, innerWidth - now.clientX));
      document.documentElement.style.setProperty("--dock", ui.dockWidth + "px");
    };
    const stop = () => (removeEventListener("pointermove", move), removeEventListener("pointerup", stop), saveUi());
    addEventListener("pointermove", move);
    addEventListener("pointerup", stop);
  });
  document.addEventListener("pointerdown", (event) => popup && !popup.contains(event.target) && closePopup(), true);
  addEventListener("hashchange", () => (forget(), readAddress(), syncControls(), load(false)));
  new IntersectionObserver((seen) => seen[0].isIntersecting && more(), { root: $("#main"), rootMargin: "600px" }).observe($("#more"));

  function moveCursor(by) {
    const order = rows.map((row) => row.id);
    if (!order.length) return;
    const at = order.indexOf(cursor);
    cursor = order[Math.max(0, Math.min(order.length - 1, at < 0 ? 0 : at + by))];
    decorate();
    made.get(cursor).el.scrollIntoView({ block: "nearest" });
    if (order.indexOf(cursor) > order.length - 10) more();
  }

  document.addEventListener("keydown", (event) => {
    const typing = event.target.matches("input, textarea, select");
    if (event.key === "Escape") {
      if (popup) return closePopup();
      if (typing) return event.target.blur();
      return selected.size ? clearSelection() : ((cursor = null), decorate());
    }
    if (typing || event.altKey) return;
    if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "z") return (event.preventDefault(), undo());
    if (event.ctrlKey || event.metaKey) return;
    const row = rows.find((item) => item.id === cursor);
    const keys = {
      "/": () => $("#search").focus(),
      j: () => moveCursor(1), ArrowDown: () => moveCursor(1),
      k: () => moveCursor(-1), ArrowUp: () => moveCursor(-1),
      Enter: () => row && toggleOpen(row.id), o: () => row && toggleOpen(row.id),
      x: () => row && pick(row.id, event.shiftKey),
      s: () => row && act([row.id], "priority", row.priority > 0 ? 0 : 1),
      p: () => row && pin(row.id),
      c: () => row && copyText(row.id, "the ID"),
    };
    const key = keys[event.key];
    if (key && !(event.key === "Enter" && event.target.matches("button, a"))) (event.preventDefault(), key());
  });

  let source = null;
  function listen() {
    if (source || document.hidden) return;
    source = new EventSource("/api/events?key=" + encodeURIComponent(KEY));
    const live = $("#live");
    source.onopen = () => (live.classList.add("on"), (live.title = "Live: the page follows what is saved and changed"));
    source.onmessage = (event) => {
      live.classList.add("on");
      const version = Number(event.data);
      if (version !== known) ((known = version), refresh());
    };
    source.onerror = () => (live.classList.remove("on"), (live.title = "No answer from datman: is `datman gui` still running? The page tries again by itself."));
  }

  // A browser keeps few connections to one address open. A tab that is not looked at gives its stream back
  // and catches up when it is looked at again: many tabs do not starve each other.
  document.addEventListener("visibilitychange", () => {
    if (!document.hidden) return listen();
    if (source) source.close();
    source = null;
  });

  async function begin() {
    readAddress();
    syncControls();
    try {
      state = await api("/api/state");
      known = state.index;
    } catch (error) {
      trouble = error.message;
    }
    await load(false);
    renderDock();
    listen();
  }

  begin();
})();
