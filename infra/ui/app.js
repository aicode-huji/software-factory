"use strict";
// The screen shows what /api/state says, and asks for changes at /api/do. Everything is put in as text, never as HTML.
const $ = (id) => document.getElementById(id);
let S = null; // the last state from the factory, with your moves that it hasn't confirmed yet
let dragged = null, lastPhase = "";
const issue = (n) => S.issues.find((i) => i.n === n);
const inList = (n) => S.plan.lists.findIndex((l) => l.includes(n)); // 0 is the current sprint, -1 the backlog
// 36 colors: 12 hues that look different, in 3 shades. Neighboring numbers get distant hues.
const HUES = [25, 145, 265, 85, 325, 200, 50, 295, 165, 5, 235, 115], SHADES = ["62% 0.17", "42% 0.13", "80% 0.12"];
const hue = (n) => `--c:oklch(${SHADES[Math.floor(n / 12) % 3]} ${HUES[n % 12]})`;
const onGitHub = () => S.settings.agent !== "practice" && !S.repo.startsWith("practice/");
const LEVELS = ["", "very low", "low", "medium", "high", "very high"]; // priorities, 1 to 5
const rank = (i) => i.priority?.level ?? 2.5; // no priority yet: between medium and low
const drawn = {};
function changed(key, data) { // since the last time this part of the page was drawn
  const text = JSON.stringify(data);
  if (drawn[key] === text) return false;
  drawn[key] = text;
  return true;
}

// --- small parts ---
function el(tag, attrs = {}, ...children) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (k.startsWith("on")) node.addEventListener(k.slice(2), v);
    else if (typeof v === "boolean") node.toggleAttribute(k, v);
    else if (v !== null && v !== undefined) node.setAttribute(k, v);
  }
  node.append(...children.flat().filter((c) => c !== null && c !== undefined && c !== false));
  return node;
}
const button = (text, onclick, cls = "quiet", more = {}) => el("button", { type: "button", class: cls, onclick, ...more }, text);
const row = (...buttons) => el("div", { class: "row" }, ...buttons);
const field = (text, control) => el("label", { class: "field" }, text, control);
const onHub = (text, path) => el("a", { href: `https://github.com/${S.repo}${path}`, target: "_blank", rel: "noopener" }, text);
const titled = (n) => `#${n} ${issue(n)?.title ?? ""}`;
const numbers = (list) => list.map((n) => `#${n}`).join(", ");
const openButton = (n, text = titled(n)) => button(text, () => openIssue(n));
const count = (n, what) => `${n} ${what}${n === 1 ? "" : "s"}`;
const time = (at) => new Date(at * 1000).toLocaleTimeString();
const HOUR = { hour: "2-digit", minute: "2-digit" };
function when(at) { // the hour, and the day if it isn't today
  const d = new Date(at * 1000);
  if (d.toDateString() === new Date().toDateString()) return d.toLocaleTimeString([], HOUR);
  return d.toLocaleString([], { day: "numeric", month: "short", ...HOUR });
}
// What this browser remembers. A private window may refuse: then it remembers nothing.
function recall(key) { try { return localStorage.getItem(key); } catch (e) { return null; } }
function remember(key, value) { try { value === null ? localStorage.removeItem(key) : localStorage.setItem(key, value); } catch (e) { /* private window */ } }

// Simple markdown, built from text nodes only.
function inline(text) {
  return text.split(/(`[^`]+`|\*\*[^*]+\*\*)/).filter(Boolean).map((t) => {
    if (/^`.+`$/.test(t)) return el("code", {}, t.slice(1, -1));
    if (/^\*\*.+\*\*$/.test(t)) return el("b", {}, t.slice(2, -2));
    return t.replace(/\[([^\]]+)\]\([^)]*\)/g, "$1");
  });
}
function marks(text) {
  const out = el("div", { class: "marks" });
  text.split(/^(```[\s\S]*?(?:^```.*$|$(?![\s\S])))/m).forEach((part) => {
    if (part.startsWith("```")) return out.append(el("pre", {}, part.replace(/^```.*\n?/, "").replace(/\n?```.*$/, "")));
    let list = null;
    for (const line of part.split("\n")) {
      const item = line.match(/^\s*(?:[-*]|\d+[.)])\s+(.*)/), head = line.match(/^#+\s+(.*)/);
      if (item) {
        if (!list) out.append((list = el("ul")));
        list.append(el("li", {}, inline(item[1])));
      } else if (list && /^\s{2,}\S/.test(line)) {
        list.lastElementChild.append(" ", ...inline(line.trim()));
      } else {
        list = null;
        if (line.trim()) out.append(head ? el("h4", {}, inline(head[1])) : el("p", {}, inline(line)));
      }
    }
  });
  return out;
}

// --- talking to the factory ---
async function get(path) {
  const r = await (await fetch(path)).json();
  if (r.error) throw new Error(r.error);
  return r;
}
async function send(body) {
  try {
    return await (await fetch("/api/do", { method: "POST", headers: { "Content-Type": "application/json" }, body })).json();
  } catch (e) {
    return { error: `The factory doesn't answer: ${e.message}` };
  }
}
// Every action shows at once on the button that was clicked, and can't be sent twice.
const WORDS = {
  create: "Adding…", comment: "Adding…", edit: "Saving…", settings: "Saving…", reject: "Closing…",
  restore: "Bringing it back…", answer: "Sending…", ask: "Sending…", problem: "Reporting…", accept: "Accepting…",
  skip: "Skipping…", run: "Starting…", pause: "Pausing…", stop: "Stopping…", retest: "Starting…", unrun: "Going back…",
  prioritize: "Starting…",
};
const busy = new Map(), moves = new Map(); // what was sent -> its button; issue -> where you moved it
let clicked = null;
document.addEventListener("click", (e) => {
  const b = e.target.closest("button");
  if (b?.getAttribute("aria-busy")) { e.preventDefault(); return e.stopImmediatePropagation(); }
  clicked = b;
  setTimeout(() => (clicked = null)); // act() runs before this, if the click led to it
}, true);
async function act(action, extra = {}) {
  const body = JSON.stringify({ action, ...extra });
  if (busy.has(body)) return false;
  busy.set(body, { action, button: clicked, find: clicked && where(clicked), at: Date.now() });
  if (action === "plan") { moves.set(extra.issue, extra); S = moved(S); draw(true); }
  markBusy();
  const r = await send(body);
  unmarkBusy(busy.get(body).button);
  busy.delete(body);
  moves.delete(extra.issue);
  if (r.error) { complain(r.error); poll(); return false; }
  S = moved(r);
  draw(true);
  if (action === "reject") agree(`#${extra.issue} is closed, and won't be built.`);
  if (action === "problem") {
    const made = Math.max(...S.issues.map((i) => i.n)), at = inList(made);
    agree(`It's now bug #${made}${at < 0 ? "" : `, in sprint ${S.plan.n + at}`}.`);
  }
  return true;
}
let fading;
function agree(what) { // the company's answer to every complaint
  $("toast").textContent = `You're absolutely right! ${what}`;
  $("toast").hidden = false;
  clearTimeout(fading);
  fading = setTimeout(() => ($("toast").hidden = true), 7000);
}
function markBusy() { // again after each redraw, because it makes new buttons
  for (const one of busy.values()) {
    if (one.action === "plan" || !one.find) continue; // there, the item itself moves at once
    if (!one.button.isConnected) one.button = one.find() || one.button;
    const b = one.button, slow = Date.now() - one.at > 10000 ? " GitHub is slow…" : "";
    const releasing = `Releasing v0.${S.plan.n}…${S.doing ? ` ${S.doing}` : ""}`;
    const text = (one.action === "release" ? releasing : WORDS[one.action] || "Working…") + slow;
    if (!b.getAttribute("aria-busy") || !b.querySelector(".spin")) {
      b.kept = [...b.childNodes];
      b.setAttribute("aria-busy", "true");
      b.replaceChildren(el("span", { class: "spin" }), el("span"));
    }
    if (b.lastChild.textContent !== text) b.lastChild.textContent = text;
  }
}
function unmarkBusy(b) {
  if (!b?.kept) return;
  b.replaceChildren(...b.kept);
  b.kept = null;
  b.removeAttribute("aria-busy");
}
setInterval(markBusy, 500);
function moved(state) { // the plan as it will be, once the factory has confirmed the moves
  const lists = state.plan.lists.map((l) => [...l]);
  for (const { issue: n, to, position } of moves.values()) {
    lists.forEach((l) => l.includes(n) && l.splice(l.indexOf(n), 1));
    if (to === null || to === undefined) continue;
    while (lists.length <= to) lists.push([]);
    lists[to].splice(position ?? lists[to].length, 0, n);
  }
  const points = (n) => ({ small: 1, large: 5 })[state.issues.find((i) => i.n === n)?.complexity?.level] ?? 2;
  return { ...state, plan: { ...state.plan, lists }, loads: lists.map((l) => l.reduce((sum, n) => sum + points(n), 0)) };
}

// --- finding a control again after a redraw ---
const ITEM = "[data-n], [data-box]", CONTROL = "button, textarea, input, select, summary";
const number = (item) => item.dataset.n || item.dataset.box;
const label = (c) => c.getAttribute("aria-label") || (c.kept ? c.kept.map((x) => x.textContent).join("") : c.textContent);
function where(control) {
  if (control.id) return () => $(control.id);
  const home = control.closest("[id]:not(button)")?.id || "", text = label(control);
  const one = control.closest(ITEM), n = one && number(one);
  return () => {
    const place = n ? [...($(home) || document).querySelectorAll(ITEM)].find((i) => number(i) === n) : $(home);
    return place && [place, ...place.querySelectorAll(CONTROL)].find((c) => c.matches(CONTROL) && label(c) === text);
  };
}
function keepFocus() { // a redraw replaces the control you're on: go back to the same one, or to its neighbor
  const was = document.activeElement, home = was?.closest?.("[id]:not(button)"), one = was?.closest?.(ITEM);
  if (!home || was === document.body || $("dialog").contains(was)) return () => {};
  const items = () => [...home.querySelectorAll(ITEM)];
  const at = one ? items().indexOf(one) : 0, k = one ? [...one.querySelectorAll(CONTROL)].indexOf(was) : 0;
  const text = label(was), range = was.tagName === "TEXTAREA" ? [was.selectionStart, was.selectionEnd] : null;
  return () => {
    if (was.isConnected && !was.disabled) return;
    const now = items(), same = one && now.find((i) => number(i) === number(one));
    const place = same || (one && now[Math.min(at, now.length - 1)]) || home;
    const all = [...(place.matches(CONTROL) ? [place] : []), ...place.querySelectorAll(CONTROL)].filter((c) => !c.disabled);
    const next = all.find((c) => label(c) === text) || all[Math.min(k, all.length - 1)];
    next?.focus({ preventScroll: true });
    if (range && next?.tagName === "TEXTAREA") next.setSelectionRange(...range);
  };
}

// --- windows ---
const drafts = {}; // what you typed, by the window's title: kept if you close it, until you send it
let opener = null; // after a window closes, the focus goes back to where you were, even if that was redrawn
$("dialog").addEventListener("close", () => {
  if (document.activeElement === document.body || !document.activeElement) opener?.()?.focus({ preventScroll: true });
});
function complain(text) {
  const error = el("p", { class: "error", role: "alert" }, text);
  if ($("dialog").open) {
    $("dialog-body").querySelector(".error")?.remove();
    $("dialog-body").append(error);
  } else dialog("That didn't work", error);
  return false;
}
function dialog(title, ...content) {
  $("dialog-title").textContent = title;
  $("dialog-body").replaceChildren(...content.flat(Infinity).filter(Boolean));
  if (!$("dialog").open) {
    opener = document.activeElement === document.body ? null : where(document.activeElement);
    $("dialog").showModal();
  }
  const fields = [...$("dialog-body").querySelectorAll("textarea, input:not([type=number])")];
  const what = (f) => (f.type === "checkbox" || f.type === "radio" ? "checked" : "value");
  drafts[title]?.forEach((v, k) => { if (fields[k]) fields[k][what(fields[k])] = v; });
  fields.forEach((f) => f.addEventListener("input", () => (drafts[title] = fields.map((x) => x[what(x)]))));
}
const closing = (action) => async () => { // do it, and close the window if it worked
  const title = $("dialog-title").textContent;
  if (await action()) { delete drafts[title]; $("dialog").close(); }
};

// --- the window of one issue ---
const CLOSE = "Close it: already fixed or not needed", NOT_NEEDED = "The agent found nothing to change: it's already fixed, or not needed.";
async function openIssue(n) {
  let d;
  try { d = await get(`/api/issue?${n}`); } catch (e) { return complain(e.message); }
  const i = issue(n), later = i.state === "waiting" || i.state === "stuck", released = S.plan.candidate || S.plan.releases.length;
  dialog(`#${n} ${d.title}`,
    facts(i),
    themes().length ? field("Theme ", themeMenu(i.theme, { onchange: (e) => setTheme(n, e.target.value) })) : null,
    d.url ? el("p", {}, el("a", { href: d.url, target: "_blank", rel: "noopener" }, "Open on GitHub")) : null,
    el("div", { class: "said" }, el("small", {}, "The issue"), marks(d.body || "(no description)")),
    d.trouble ? el("p", { class: "error", role: "alert" }, `The comments can't be read from GitHub now: ${d.trouble}`) : null,
    d.comments.map(comment),
    stepList(d.steps),
    d.commit ? row(button("See the change", () => openChange(d))) : null,
    replyBox(i, d),
    later ? field("Sprint ", sprintPicker(n)) : null,
    row(later ? button("Edit", () => editIssue(n, d)) : null, later ? button("Reject", () => reject(i)) : null,
      i.state === "merged" && released ? button("Report a problem with this", () => problem(n)) : null));
}
function facts(i) {
  const again = () => openIssue(i.n);
  return el("p", { class: "muted" }, priorityTag(i, again), " ", complexityTag(i, again), ` ${i.kind} · ${i.state}`,
    i.found ? ` · found in ${i.found.version}` : "", i.bugs.length ? ` · bugs found in it: ${numbers(i.bugs)}` : "");
}
function comment(c) {
  if (c.small) return el("p", { class: "aside" }, `${when(c.at)} · ${c.text}`);
  return el("div", { class: `said ${c.factory ? "" : "you"}` }, el("small", {}, `${c.who} · ${when(c.at)}`), marks(c.text));
}
function replyBox(i, d) { // for a comment, or for the answer that a stuck issue waits for
  const n = i.n, stuck = i.state === "stuck";
  const write = el("textarea", { rows: 3, "aria-label": "Write a comment", placeholder: stuck ? "Write your answer, or a comment" : "Write a comment. An agent that works on this issue later will read it." });
  const add = async () => {
    if (await act("comment", { issue: n, text: write.value })) { delete drafts[`#${n} ${d.title}`]; openIssue(n); }
  };
  const answer = closing(() => act("answer", { issue: n, text: write.value.trim() }));
  const close = closing(() => act("reject", { issue: n, why: write.value.trim() || NOT_NEEDED }));
  return [write, row(stuck ? button("Answer, and try again", answer, "") : null, stuck && i.question?.nothing ? button(CLOSE, close) : null,
    button("Add comment", add, stuck ? "quiet" : ""))];
}
async function setTheme(n, theme) {
  clicked = null; // it wasn't a button
  await act("theme", { issue: n, theme });
  openIssue(n);
}
async function openChange(d) {
  try {
    const found = (await get("/api/tree")).commits.find((c) => c.sha === d.commit);
    openCommit(found ?? { sha: d.commit, subject: `${d.title} (#${d.n})` });
  } catch (e) { complain(e.message); }
}
function sprintPicker(n) {
  const p = S.plan, now = inList(n), many = Math.min(20, Math.max(p.lists.length, soon() + 1) + 1);
  const name = (k) => `Sprint ${p.n + k}${k === 0 && p.phase !== "plan" ? ", being built now" : ""}`;
  return el("select", { onchange: (e) => move(n, e.target.value === "" ? null : Number(e.target.value)) },
    el("option", { value: "", selected: now < 0 }, "none: in the backlog"),
    Array.from({ length: many }, (_, k) => el("option", { value: k, selected: k === now }, name(k))));
}
const themes = () => [...new Set([...S.issues].sort((a, b) => a.n - b.n).map((i) => i.theme).filter(Boolean))]; // in the order of the backlog
const themeMenu = (now, attrs = {}) => el("select", attrs, [...themes(), ""].map((t) => el("option", { value: t, selected: t === now }, t || "Other")));

// --- other windows ---
function editIssue(n, d = {}) { // n = 0: a new one
  const title = el("input", { value: d.title || "" }), body = el("textarea", { rows: 6 }, d.body || "");
  const kind = el("select", {}, el("option", {}, "feature"), el("option", {}, "bug")), theme = themeMenu("");
  const save = () => {
    const text = { title: title.value, body: body.value };
    return n ? act("edit", { issue: n, ...text }) : act("create", { kind: kind.value, ...text, theme: theme.value });
  };
  dialog(n ? `Edit #${n}` : "New issue", field("Title", title),
    n ? null : field("Kind ", kind), n || !themes().length ? null : field("Theme ", theme),
    field("Details. The agent reads this, and nobody will be there to answer it", body), row(button("Save", closing(save), "")));
  title.focus();
}
function reject(i) {
  const why = el("textarea", { rows: 3, "aria-label": "Reason" });
  dialog(`Reject #${i.n} ${i.title}?`,
    el("p", {}, "The factory will never build it. You can bring it back. Why not? Whoever asked for it will read this."),
    why, row(button("Reject it", closing(() => act("reject", { issue: i.n, why: why.value })), "")));
  why.focus();
}
function problem(only, words = "") {
  const c = S.plan.candidate, name = c ? c.name : S.plan.releases[0].name;
  const text = el("textarea", { rows: 4, "aria-label": "What happened", placeholder: "What did you do, what happened, and what did you expect?" }, words);
  const changes = new Set(c ? c.issues : S.plan.releases.flatMap((r) => r.issues));
  if (only) changes.add(only);
  const picks = [...changes].map((n) => el("input", { type: "checkbox", value: n, checked: n === only }));
  const line = (...x) => el("label", { class: "line" }, ...x);
  const before = el("input", { type: "radio", name: "when", checked: true });
  const report = () => act("problem", { text: text.value, before_release: before.checked, features: picks.filter((x) => x.checked).map((x) => Number(x.value)) });
  dialog(`Report a problem in ${name}`, text,
    el("h3", {}, "Which changes are involved? One, several, or none if you're not sure"), picks.map((x) => line(x, titled(Number(x.value)))),
    c ? [el("h3", {}, "When should it be fixed?"), line(before, "Before this release"), line(el("input", { type: "radio", name: "when" }), "In the next sprint")]
      : el("p", {}, "It goes into the sprint you're planning now."),
    row(button("Report it", closing(report), "")));
  picks.forEach((x) => { if (Number(x.value) === only) x.checked = true; }); // also if you unticked it in a draft
  text.focus();
}
function getVersion(name, issues) {
  const folder = S.repo.split("/")[1];
  const change = (n) => el("p", {}, openButton(n), issue(n).bugs.length ? ` 🐞 ${numbers(issue(n).bugs)}` : "");
  dialog(`${name}: get it and run it`,
    el("h3", {}, `In the folder of your board, ${folder}`), el("pre", {}, `git fetch --tags\ngit checkout ${name}`),
    el("p", {}, `Setup put that folder next to the factory. If you don't have it: git clone https://github.com/${S.repo}`),
    el("p", {}, "If the board is running, stop it first (Ctrl+C in its terminal). Then follow the product's README. If it doesn't work as written, that's a problem to report too."),
    el("h3", {}, "What changed"), issues.map(change));
}
function verdict(ok, text) { // what a person wants to know first; the output comes after it
  if (!ok) return null;
  const tests = [...text.matchAll(/Ran (\d+) tests?|(\d+) passed/g)].reduce((sum, m) => sum + Number(m[1] ?? m[2]), 0);
  return el("p", {}, el("b", {}, tests ? `Passed: ${count(tests, "test")}` : "Passed"));
}
async function openEvent(id) {
  let e;
  try { e = await get(`/api/event?${id}`); } catch (x) { return complain(x.message); }
  const answer = e.prompt ? [el("h3", {}, "What it answered"), marks(e.answer)]
    : [el("h3", {}, "Output"), verdict(e.ok && /passed/.test(e.text), e.answer), el("pre", {}, e.answer)];
  dialog(e.text, e.issue ? el("p", {}, openButton(e.issue, `#${e.issue}`)) : null, stepList(e.steps), e.answer ? answer : null,
    e.prompt ? [el("h3", {}, "What the agent was told"), el("pre", {}, e.prompt)] : null);
}
function settings() {
  const s = S.settings, pick = (list, now) => el("select", {}, list.map((x) => el("option", { selected: x === now }, x)));
  const agent = pick(["claude", "codex"], s.agent), effort = pick(["low", "medium", "high"], s.effort || "low");
  const model = el("select"), size = el("input", { type: "number", min: 1, max: 60, value: S.plan.size });
  const fill = async () => { // the models of the chosen agent
    const mine = agent.value, now = mine === s.agent ? s.model || "" : "";
    model.disabled = true;
    model.replaceChildren(el("option", { value: now }, "Reading the list…"));
    let list = [];
    try { list = (await get(`/api/models?${mine}`)).models; } catch (e) { complain(e.message); }
    if (agent.value !== mine) return; // changed meanwhile
    if (!list.some((m) => m.id === now)) list.push({ id: now, name: now || "The default" });
    model.replaceChildren(...list.map((m) => el("option", { value: m.id, selected: m.id === now }, m.name)));
    model.disabled = false;
  };
  const save = () => act("settings", { agent: agent.value, effort: effort.value, model: model.value, size: size.value });
  agent.addEventListener("change", fill);
  dialog("Settings", field("Agent on this laptop ", agent), field("Model ", model),
    field("Effort: more is slower, and uses more of your plan ", effort),
    field("How much fits in a sprint (shared). Small counts 1, medium 2, large 5 ", size), row(button("Save", closing(save), "")));
  fill();
}

// --- the control bar ---
const needing = () => S.plan.lists[0].filter((n) => issue(n)?.state === "stuck");
const callWord = (words) => el("span", { class: "call" }, words);
const openChanges = (m) => (m?.changes ?? []).filter((c) => c.status === "open").length;
const objections = () => (S.review === "objections" ? openChanges(S.chat.at(-1)) : 0);
function showNeed(n) {
  const answer = document.querySelector(`#needs [data-n="${n}"] textarea`);
  if (!answer) return openIssue(n);
  answer.scrollIntoView({ block: "center" });
  answer.focus({ preventScroll: true });
}
function blocked() { // nothing more can happen in this sprint until you answer
  const states = S.plan.lists[0].map((n) => issue(n)?.state);
  const goesOn = states.includes("working") || (S.mode === "running" && states.includes("waiting"));
  return S.plan.phase !== "plan" && states.includes("stuck") && !goesOn;
}
function status() { // the title of the bar, and the words after it
  const p = S.plan, sprint = `SPRINT ${p.n}`, stuck = needing();
  const needs = (text) => stuck.map((n) => [button(text(n), () => showNeed(n)), " "]);
  if (S.review === "checking") return [`${sprint}: A LAST CHECK`, "The product manager is looking at the sprint. If nothing is wrong, it starts by itself."];
  if (S.review) return objections() ? [`${sprint}: THE PRODUCT MANAGER OBJECTS`, "See the chat. You decide."] : [`${sprint}: READY`, "Build it now?"];
  if (p.phase === "plan") {
    const before = p.releases.length ? `${p.releases[0].name} is released. ` : "", many = p.lists[0].length;
    return [`${sprint}: PLAN`, before + (many ? `Press Play to build these ${many}.` : "Choose what to build.")];
  }
  if (blocked()) return [callWord("needs you"), [needs(titled), p.phase === "decide" ? `${p.candidate.name} waits until you answer.` : "Nothing is released until you answer."]];
  if (p.phase === "decide") {
    return p.candidate.ok ? [`WAITING FOR YOUR DECISION: ${p.candidate.name}`, "Try it, then release it or report a problem."]
      : [`${p.candidate.name} FAILED ITS TESTS`, "It can't be released like this. See the release track."];
  }
  if (S.mode === "paused") return S.finishing ? ["PAUSING", `Finishing #${S.finishing}. Press Play to go on.`] : ["PAUSED", "Nothing is running on this laptop. Press Play to go on."];
  if (S.mode === "stopped") return ["STOPPED", "This laptop isn't working. Press Play to continue."];
  if (p.phase === "check") return [`TESTING v0.${p.n}`, "Everything is merged. Testing the result."];
  const plan = S.settings.agent === "codex" ? "Codex" : "Claude";
  return [`${sprint}: BUILDING`, stuck.length ? [callWord("needs you"), " ", needs((n) => `#${n}`)] : `The agent is working, and using your ${plan} plan.`];
}
function drawControl() {
  const p = S.plan, working = p.phase === "build" || p.phase === "check", running = working && S.mode === "running";
  const [title, text] = status(), words = [text].flat(3), stuck = needing();
  if (changed("control", [title, ...words].map((x) => x.textContent ?? x))) {
    $("title").replaceChildren(title);
    $("text").replaceChildren(...words);
  }
  drawReview();
  $("control").className = p.phase === "decide" || blocked() || S.review === "objections" ? "decide" : working ? S.mode : "stopped";
  $("run").disabled = Boolean(S.review) || p.phase === "decide" || running || (p.phase === "plan" && !p.lists[0].length);
  $("pause").disabled = !running;
  $("stop").disabled = !((working && S.mode !== "stopped") || S.thinking || S.review === "checking");
  document.title = stuck.length ? `● needs you: ${numbers(stuck)}` : p.phase === "decide" ? `● ${p.candidate.name} is waiting for you` : "LGTM Industries";
  for (const [id, page] of [["github", ""], ["github-tree", "/commits/main"]]) {
    $(id).hidden = !onGitHub();
    $(id).href = `https://github.com/${S.repo}${page}`;
  }
  $("where").textContent = `${S.repo} · laptop ${S.laptop} · ${S.settings.agent}`;
  $("trouble").hidden = !S.trouble;
  $("trouble").textContent = S.trouble;
}
function drawReview() { // the buttons of the check before a sprint
  if (!changed("review", [S.review, objections()])) return;
  const go = S.review === "checking" ? "Skip the check" : objections() ? "Build anyway" : "Build";
  const buttons = [button(go, () => act("run", { anyway: true }), ""), " ", button("Back to the plan", () => act("unrun"))];
  $("review").replaceChildren(...(S.review ? buttons : []));
  if (S.review === "objections") $("pm").open = true;
}

// --- one item of the plan ---
const move = (n, to, position) => act("plan", { issue: n, to, position });
const SIZES = ["small", "medium", "large"], sizeOf = (i) => SIZES.indexOf(i.complexity?.level);
const soon = () => (S.plan.phase === "plan" ? 0 : 1); // the next sprint to start: this one, until it does
function complexityTag(i, after) {
  const c = i.complexity, next = SIZES[(sizeOf(i) + 1) % 3], yours = c?.by === "you";
  const text = c ? `${"▪".repeat(sizeOf(i) + 1)} ${c.level}${yours ? " ✎" : ""}` : "set complexity";
  const title = !c ? "How big a change is it? Click to set" : yours ? "Complexity, set by you"
    : `Complexity. The product manager's estimate, without seeing the code: ${c.why}`;
  const set = async () => { if ((await act("complexity", { issue: i.n, level: next })) && after) after(); };
  return button(text, set, `tag ${c ? "size" : "none"}`, { title, "aria-label": `Complexity of #${i.n}: ${c ? c.level : "not set"}. Make it ${next}` });
}
function priorityTag(i, after) { // a card has room for the number; the issue's window (after) also shows the word
  const p = i.priority, level = p?.level, yours = p?.by === "you", name = (k) => `${k} · ${LEVELS[k]}`;
  const text = level ? `${level === 5 ? "▲ " : ""}${after ? name(level) : level}${yours ? " ✎" : ""}` : "set priority";
  const title = p ? `Priority ${name(level)}. ${yours ? "Set by you" : `Product manager: ${p.why}`}` : "Click to set the priority";
  const menu = el("select", { "aria-label": `Priority of #${i.n}` }, level ? null : el("option", { value: "", selected: true }, "not set"),
    [5, 4, 3, 2, 1].map((k) => el("option", { value: k, selected: k === level }, name(k))));
  const tag = el("span", { class: `tag priority ${level ? `p${level}` : "none"}`, title }, text, menu);
  tag.addEventListener("click", () => { // the menu itself takes no mouse, or it would stop a drag
    menu.focus({ preventScroll: true });
    try { menu.showPicker(); } catch (e) { /* an older browser: the arrow keys work */ }
  });
  menu.addEventListener("change", async () => {
    tag.setAttribute("aria-busy", "true");
    clicked = null; // it wasn't a button
    if ((await act("priority", { issue: i.n, level: Number(menu.value) })) && after) after(); else draw(true);
  });
  return tag;
}
function itemButtons(i, at) { // at: its sprint, or undefined in the backlog
  if (i.state === "working") return el("span", { class: "tag" }, `on ${i.place.laptop}`);
  if (i.state === "merged") return el("span", { class: "tag" }, "merged");
  const small = (text, what, onclick, disabled = false) => button(text, onclick, "quiet", { disabled, "aria-label": what });
  if (at === undefined) {
    return [small("+ Next sprint", `Add #${i.n} to sprint ${S.plan.n + soon()}`, () => move(i.n, soon())), small("Reject", `Reject #${i.n}`, () => reject(i))];
  }
  const list = S.plan.lists[at], pos = list.indexOf(i.n);
  return [small("↑", `Move #${i.n} up`, () => move(i.n, at, pos - 1), pos === 0),
    small("↓", `Move #${i.n} down`, () => move(i.n, at, pos + 1), pos === list.length - 1),
    small("✕", `Take #${i.n} out of the sprint`, () => move(i.n, null))];
}
function item(i, at) {
  const fixed = i.state === "working" || i.state === "merged";
  const news = i.state === "stuck" ? "✋ waiting for you" : i.found ? `found in ${i.found.version}` : i.votes ? `${i.votes} want this` : "";
  const ondragstart = (e) => {
    dragged = i.n;
    e.dataTransfer.setData("text/plain", String(i.n));
    setTimeout(() => document.body.classList.add("dragging"));
  };
  const ondragend = () => { dragged = null; document.body.classList.remove("dragging"); draw(true); };
  const look = { class: `item ${fixed ? "fixed" : ""} ${moves.has(i.n) ? "pending" : ""}`, style: hue(i.n), draggable: fixed ? "false" : "true", "data-n": i.n };
  return el("div", { ...look, ondragstart, ondragend },
    fixed ? null : el("span", { class: "grip", "aria-hidden": "true", title: "Drag me" }, "⠿"),
    el("div", { class: "t" }, button(`#${i.n} ${i.title}`, () => openIssue(i.n), "link"),
      el("small", {}, priorityTag(i), " ", complexityTag(i), " ", el("span", { class: `tag ${i.kind}` }, i.kind), " ", news)),
    el("div", { class: "acts" }, itemButtons(i, at)));
}
function dropZone(zone, drop) { // drop(what you dropped, the item under it)
  const clear = () => {
    zone.classList.remove("over");
    zone.querySelectorAll(".before").forEach((x) => x.classList.remove("before"));
  };
  zone.addEventListener("dragover", (e) => {
    e.preventDefault();
    clear();
    zone.classList.add("over");
    e.target.closest(".item")?.classList.add("before");
  });
  zone.addEventListener("dragleave", clear);
  zone.addEventListener("drop", (e) => {
    e.preventDefault();
    clear();
    document.body.classList.remove("dragging");
    const n = dragged, over = e.target.closest(".item");
    dragged = null;
    if (n !== null) drop(n, over ? Number(over.dataset.n) : null);
  });
  return zone;
}
dropZone($("backlog"), (n) => { if (inList(n) >= 0) move(n, null); });

// --- the backlog and the sprints ---
let folded = []; // themes
try { folded = JSON.parse(recall("factory-folded-themes")) || []; } catch (e) { /* not ours */ }
let showTo = 0; // the last sprint you asked to see
function orders() { // with themes, the order menu offers both ways: grouped by theme, and in one list
  const menu = $("order");
  if (!themes().length || menu.querySelector("optgroup")) return;
  const sorts = [...menu.options].map((o) => [o.value, o.textContent]), now = menu.value;
  menu.replaceChildren(
    el("optgroup", { label: "In themes" }, sorts.map(([value, text]) => el("option", { value }, text))),
    el("optgroup", { label: "In one list" }, sorts.map(([value, text]) => el("option", { value: `flat-${value}` }, `${text}, one list`))));
  menu.value = now;
}
function filters() {
  const order = $("order").value, flat = !themes().length || order.startsWith("flat-");
  return { search: $("search").value.trim().toLowerCase(), kind: $("kind").value, level: $("level").value, size: $("big").value, order: order.replace("flat-", ""), flat };
}
function fits(i, f) {
  const level = i.priority?.level;
  const levelFits = !f.level || (f.level === "none" ? !i.priority : f.level === "4+" ? level >= 4 : level === Number(f.level));
  return `#${i.n} ${i.title}`.toLowerCase().includes(f.search) && (!f.kind || i.kind === f.kind) && levelFits
    && (!f.size || (i.complexity?.level || "none") === f.size);
}
const unrated = (a, b) => (sizeOf(a) < 0) - (sizeOf(b) < 0); // those come last
const SORTS = { // for two that are equal, and for the order "votes": more votes first
  newest: (a, b) => b.n - a.n,
  number: (a, b) => a.n - b.n,
  simple: (a, b) => unrated(a, b) || sizeOf(a) - sizeOf(b),
  complex: (a, b) => unrated(a, b) || sizeOf(b) - sizeOf(a),
  priority: (a, b) => rank(b) - rank(a),
};
function drawPlan(force) {
  const p = S.plan;
  if (p.phase !== lastPhase) { // the backlog is open while you plan; after that, it's as you leave it
    if (p.phase === "plan") $("backlog-window").open = true;
    else if (lastPhase === "plan" || !lastPhase) $("backlog-window").open = false;
    lastPhase = p.phase;
  }
  arrange();
  $("sprints-note").textContent = `Sprint ${p.n} · ${count(p.lists[0].length, "issue")}`;
  orders();
  const f = filters();
  if (!changed("plan", [S.issues, p, S.thinking, f]) && !force) return;
  drawBacklog(f);
  const scrolled = [...document.querySelectorAll("#plan .body, #rejected")].map((b) => [b, b.scrollTop]);
  drawSprints();
  scrolled.forEach(([b, top]) => (b.scrollTop = top));
}
function drawBacklog(f) {
  const free = S.issues.filter((i) => ["waiting", "stuck"].includes(i.state) && inList(i.n) < 0), shown = free.filter((i) => fits(i, f));
  shown.sort((a, b) => SORTS[f.order]?.(a, b) || b.votes - a.votes || a.n - b.n);
  $("count").textContent = shown.length === free.length ? String(free.length) : `${shown.length} of ${free.length}`;
  const bare = free.filter((i) => !i.priority || !i.complexity).length;
  $("prioritize").textContent = S.thinking === "priorities" ? "Rating…" : bare ? `PM: rate ${bare}` : "PM: rate again";
  $("prioritize").disabled = Boolean(S.thinking);
  const y = $("backlog").scrollTop;
  $("backlog").replaceChildren(...(f.flat ? shown.map((i) => item(i)) : grouped(shown, Boolean(f.search))));
  $("backlog").scrollTop = y;
  const no = S.issues.filter((i) => i.state === "rejected");
  $("rejected").hidden = !no.length;
  $("rejected").firstElementChild.textContent = `Rejected (${no.length})`;
  $("rejected").lastElementChild.replaceChildren(...no.map((i) => el("div", { class: "item fixed", style: hue(i.n) },
    el("div", { class: "t" }, `#${i.n} ${i.title}`), button("Bring back", () => act("restore", { issue: i.n })))));
}
function grouped(shown, searching) { // by theme; a search opens them all
  return [...themes(), ""].filter((t) => shown.some((i) => i.theme === t)).map((t) => {
    const name = t || "Other", some = shown.filter((i) => i.theme === t);
    const head = el("summary", { "aria-label": `Theme: ${name}` }, el("b", {}, name), " ", el("span", { class: "muted" }, String(some.length)));
    const group = el("details", { class: "theme", open: searching || !folded.includes(name) }, head, some.map((i) => item(i)));
    head.addEventListener("click", () => {
      if (searching) return;
      folded = group.open ? [...folded, name] : folded.filter((x) => x !== name);
      remember("factory-folded-themes", JSON.stringify(folded));
    });
    return group;
  });
}
function drawSprints() {
  const p = S.plan, last = Math.max(soon(), showTo - p.n, ...p.lists.map((l, k) => (l.length ? k : 0)));
  const addSprint = () => { showTo = p.n + last + 1; draw(true); };
  const more = dropZone(button(`+ Add sprint ${p.n + last + 1}`, addSprint, "quiet more"), (n) => move(n, last + 1));
  $("sprints").replaceChildren(...Array.from({ length: last + 1 }, (_, k) => sprint(p.lists[k] ?? [], k)), more);
}
function sprint(list, k) {
  const p = S.plan, load = S.loads[k] ?? 0;
  const drop = (n, over) => { // before the item under it, or at the end
    if (n !== over) move(n, k, over === null ? undefined : list.filter((x) => x !== n).indexOf(over));
  };
  const inside = list.length ? list.filter(issue).map((n) => item(issue(n), k)) : el("span", { class: "muted" }, "Drag bugs and features here.");
  return el("div", { class: `sprint ${k ? "" : "now"}` },
    el("h2", {}, `Sprint ${p.n + k} `, el("span", { class: "muted" }, `${load} of about ${p.size}${load > p.size ? ": too much?" : ""}`)),
    dropZone(el("div", { class: "drop", "data-at": k }, inside), drop));
}

// --- dividers: each sets one proportion, and style.css keeps every window at a useful size ---
const MAIN = document.querySelector("main");
const inside = (x) => Math.max(0, Math.min(1, x));
function divider(name, first, both, down) { // between `first` and the rest of `both`; down: one above the other
  const bar = $(`split-${name}`), key = `factory-size-${name}`;
  const pad = parseFloat(getComputedStyle(both)[down ? "paddingTop" : "paddingLeft"]);
  const start = () => both.getBoundingClientRect()[down ? "top" : "left"] + pad;
  const whole = () => (down ? both.clientHeight : both.clientWidth - 2 * pad);
  const size = () => first.getBoundingClientRect()[down ? "height" : "width"] / whole(); // the real one, inside the limits
  const set = (p) => (p === null ? MAIN.style.removeProperty(`--${name}`) : MAIN.style.setProperty(`--${name}`, `${p * 100}%`));
  const was = parseFloat(recall(key));
  let part = was > 0 && was < 1 ? was : null; // null: as style.css has it
  const put = (p) => { set(p); part = p === null ? null : size(); set(part); };
  const tell = () => { // what a screen reader says: where the divider is, and how far it can go
    if (!bar.offsetWidth || getComputedStyle(bar).visibility === "hidden") return bar.removeAttribute("aria-valuenow");
    for (const [what, p] of [["min", 0], ["max", 1], ["now", part]]) {
      set(p);
      bar.setAttribute(`aria-value${what}`, Math.round(size() * 100));
    }
  };
  const keep = () => { remember(key, part); tell(); };
  bar.addEventListener("pointerdown", (e) => {
    if (e.button) return;
    bar.setPointerCapture(e.pointerId);
    const at = (m) => (down ? m.clientY : m.clientX), hold = at(e) - bar.getBoundingClientRect()[down ? "top" : "left"];
    let dragging = false;
    const drag = (m) => {
      dragging = true;
      document.body.classList.add("resizing", down ? "down" : "across");
      bar.classList.add("moving");
      put(inside((at(m) - hold - start()) / whole()));
    };
    const end = () => {
      bar.removeEventListener("pointermove", drag);
      bar.removeEventListener("lostpointercapture", end);
      document.body.classList.remove("resizing", "down", "across");
      bar.classList.remove("moving");
      if (dragging) keep();
    };
    bar.addEventListener("pointermove", drag);
    bar.addEventListener("lostpointercapture", end);
  });
  bar.addEventListener("dblclick", () => { put(null); keep(); });
  bar.addEventListener("keydown", (e) => {
    const to = { Home: () => 0, End: () => 1, [down ? "ArrowUp" : "ArrowLeft"]: () => size() - 0.02, [down ? "ArrowDown" : "ArrowRight"]: () => size() + 0.02 }[e.key];
    if (!to) return;
    e.preventDefault();
    put(inside(to()));
    keep();
  });
  set(part);
  return tell;
}
const dividers = [divider("side", $("plan"), MAIN, false), divider("pm", $("pm"), $("plan"), true),
  divider("cols", $("backlog-window"), document.querySelector(".cols"), false)];
const tellDividers = () => dividers.forEach((tell) => tell());
addEventListener("resize", tellDividers);
function arrange() { // a folded window is only its title, and its neighbor gets the room; when all three are, the floor does
  const pm = $("pm").open, backlog = $("backlog-window").open, sprints = $("sprints-window").open, was = MAIN.className;
  const both = backlog && sprints, none = !backlog && !sprints;
  MAIN.className = [both && "wide", !pm && "no-pm", none && (pm ? "no-cols" : "folded")].filter(Boolean).join(" ");
  if (MAIN.className !== was) tellDividers();
}

// --- the product manager ---
const rulesTalk = () => `Let's talk about the rules in DESIGN.md. In a few sentences: which rules are there, and which undecided question matters most for the backlog and for sprint ${S.plan.n + soon()}? Suggest at most 2 rules.`;
function requests() { // what the button says -> what the product manager is asked
  const next = `sprint ${S.plan.n + soon()}, the next sprint to start`;
  return {
    "Suggest next sprint": `Suggest what to put in ${next}.`,
    "Take something out": `What should we take out of ${next}?`,
    "Find clashes": `Which items in ${next}, could clash with each other or with what is already being built?`,
    "Suggest rejections": "Which items in the backlog should we reject?",
    "Suggest features": "Suggest new features that aren't in the backlog.",
    "Talk about the rules": rulesTalk(),
  };
}
let said = -1; // how many messages are on the screen
function drawChat() {
  if (!changed("chat", [S.chat, S.thinking, S.plan.n, S.plan.phase])) return;
  const open = S.chat.reduce((sum, m) => sum + openChanges(m), 0), log = $("log");
  $("pm-note").textContent = S.thinking ? "thinking…" : open ? `${count(open, "suggestion")} for you` : "suggests, you decide";
  const read = log.scrollTop, atEnd = read + log.clientHeight > log.scrollHeight - 20;
  log.replaceChildren(...S.chat.map(message), S.thinking ? el("div", { class: "msg muted" }, "Thinking…") : "");
  log.scrollTop = atEnd || S.chat.length !== said ? log.scrollHeight : read; // stay where you read, until there's a new message
  said = S.chat.length;
  $("chips").replaceChildren(...Object.entries(requests()).map(([text, means]) =>
    button(text, () => act("ask", { text, means }), "quiet", { disabled: Boolean(S.thinking) })));
}
function message(m, k) {
  return el("div", { class: `msg ${m.who}` }, m.who === "you" ? m.text : marks(m.text), m.changes.map((c, j) => suggestion(c, k, j)),
    openChanges(m) > 1 ? row(button("Accept all", () => act("accept", { message: k }), "")) : null);
}
function suggestion(c, k, j) { // number j in message k
  const which = { message: k, change: j };
  const what = c.issue ? titled(c.issue)
    : c.action === "rule" ? [c.old ? el("s", {}, c.old) : null, c.old && c.new ? el("br") : null, c.new] : c.title;
  const buttons = () => [button("Accept", () => act("accept", which), ""),
    c.action === "rule" && c.how !== "remove" ? button("Edit", () => editRule(c, which)) : null, button("Skip", () => act("skip", which))];
  return el("div", { class: "change", style: hue(c.issue) }, el("b", {}, suggests(c)),
    el("div", {}, what, el("small", {}, c.body ? `${c.body} ` : "", c.why)),
    c.status === "open" ? buttons() : el("span", { class: "tag" }, c.status));
}
const RULE = { add: "New rule in DESIGN.md", change: "Change a rule in DESIGN.md", remove: "Remove a rule from DESIGN.md" };
function suggests(c) {
  if (c.action === "rule") return RULE[c.how];
  if (c.action === "create") return `New feature${c.theme ? ` · ${c.theme}` : ""}`;
  if (c.action === "reject") return "Reject";
  return c.action === "backlog" ? "Take out of the sprint" : `Put in sprint ${c.sprint}`;
}
function editRule(c, which) {
  const text = el("textarea", { rows: 3, "aria-label": "The rule" });
  text.value = c.new;
  dialog("Your wording of the rule", text, row(button("Save it in DESIGN.md", closing(() => act("accept", { ...which, text: text.value })), "")));
}

// --- the floor ---
const live = (key) => el("span", { class: "live", "data-live": key }, el("span", { class: "says" }), el("span", { class: "does" }));
function drawLive() { // only the words change, so a box never moves or loses a click
  document.querySelectorAll("[data-live]").forEach((b) => {
    const { says = "", does = "" } = S.live[b.dataset.live] ?? {};
    b.title = [says, does].filter(Boolean).join("\n");
    b.classList.toggle("silent", !says);
    [says, does].forEach((t, k) => { if (b.children[k].textContent !== t) b.children[k].textContent = t; });
  });
}
function stepList(steps) {
  if (!steps?.length) return null;
  return [el("h3", {}, "What the agent said and did"),
    el("ol", { class: "steps" }, steps.map((s) => el("li", { class: s.kind }, el("time", {}, time(s.at)), " ", s.text)))];
}
function box(i) {
  const laptop = i.place?.laptop;
  return el("button", { type: "button", class: `box ${i.state}`, style: hue(i.n), "data-box": i.n, onclick: () => openIssue(i.n) },
    laptop ? el("span", { class: `laptop ${laptop}` }, `laptop ${laptop}`) : null,
    el("b", {}, `#${i.n}`, i.bugs.length ? el("span", { title: `Bugs found in it: ${numbers(i.bugs)}` }, " 🐞") : null),
    i.state === "stuck" ? [" ", callWord("needs you")] : null, el("br"), i.title, i.state === "working" ? live(i.n) : null);
}
const belt = (name, ...stations) => el("div", { class: "track" }, el("b", {}, name), el("div", { class: "belt" }, ...stations));
const station = (name, boxes, cls = "") => el("div", { class: `station ${cls || (boxes.length ? "busy" : "")}` }, el("div", { class: "muted" }, name), boxes);
function drawFloor() {
  const p = S.plan, now = p.lists[0].map(issue).filter(Boolean);
  if (!changed("floor", [S.tracks, now, p])) return;
  const slide = watchBoxes();
  $("floor").replaceChildren(...Object.entries(S.tracks).map(([name, stations]) => track(name, stations, now)));
  const merged = now.filter((i) => i.state === "merged").map(box);
  $("release").replaceChildren(belt("release", station("merged", p.phase === "build" ? merged : []),
    station("tests", p.phase === "check" ? [live("candidate"), ...merged] : []),
    p.phase === "decide" ? decision(p.candidate, merged) : station("waiting for your decision", []), station("released", released(p.releases), "done")));
  slide();
}
function track(name, stations, now) {
  const mine = now.filter((i) => (i.place?.track || i.track) === name), boxes = (state) => mine.filter((i) => i.state === state).map(box);
  const working = mine.filter((i) => i.state === "working"), at = (s) => working.filter((i) => i.place.station === s).map(box);
  const all = new Set([...stations, ...working.map((i) => i.place.station)]); // the other laptop's code may have more stations
  all.delete("starting");
  return belt(name, station("in the queue", [...boxes("waiting"), ...at("starting")], "queue"),
    [...all].map((s) => station(s.replaceAll("-", " "), at(s))), boxes("stuck").length ? station("needs you", boxes("stuck"), "needs") : null);
}
function decision(c, merged) { // the version that waits for you
  const stuck = needing(), said = !c.ok ? "failed its tests" : stuck.length ? "ready, but a question comes first" : "waiting for your decision";
  const output = (r) => dialog(r.name, verdict(r.ok, r.details), el("pre", {}, r.details || "(no output)"));
  const results = c.results.map((r) => el("div", { class: `result ${r.ok ? "" : "bad"}` }, button(`${r.ok ? "✓" : "✗"} ${r.name}`, () => output(r))));
  const failed = c.results.filter((r) => !r.ok).map((r) => `${r.name} failed:\n${r.details}`).join("\n\n");
  const release = stuck.length ? `First answer ${numbers(stuck)}` : `Release v0.${S.plan.n}`;
  return el("div", { class: `station decide ${stuck.length ? "waits" : ""}` }, el("div", { class: "muted" }, said), el("b", {}, c.name), results,
    c.ok ? button("Get it to try", () => getVersion(c.name, c.issues), "big") : null,
    c.ok ? button(release, () => act("release"), "big go", { disabled: stuck.length > 0 }) : null,
    el("div", {}, c.ok ? null : button("Test again", () => act("retest")), " ", button("Report a problem", () => problem(null, c.ok ? "" : failed))),
    merged);
}
function released([last, ...older]) { // only the newest has a place on the floor, so the box stays the same size
  if (!last) return [];
  return [button([el("b", {}, last.name), el("small", {}, count(last.issues.length, "change"))], () => getVersion(last.name, last.issues), "version"),
    older.length ? button(count(older.length, "earlier release"), () => earlier(older)) : null];
}
function earlier(older) {
  dialog("Earlier releases", older.map((r) => [el("h3", {}, r.name),
    el("p", {}, button("Get it and run it", () => getVersion(r.name, r.issues)), onGitHub() ? [" ", onHub("Open on GitHub", `/releases/tag/${r.name}`)] : null),
    r.issues.map((n) => el("p", {}, openButton(n)))]));
}
function watchBoxes() { // call the result after a redraw: each box slides from where it was
  const boxes = () => [...document.querySelectorAll("[data-box]")], was = new Map(boxes().map((b) => [b.dataset.box, b.getBoundingClientRect()]));
  return () => {
    if (matchMedia("(prefers-reduced-motion: reduce)").matches) return;
    for (const b of boxes()) {
      const from = was.get(b.dataset.box), to = b.getBoundingClientRect();
      if (!from || (from.left === to.left && from.top === to.top)) continue;
      const above = { zIndex: 5, position: "relative" }, start = `translate(${from.left - to.left}px, ${from.top - to.top}px)`;
      b.animate([{ transform: start, ...above }, { transform: "none", ...above }], { duration: 900, easing: "ease-in-out" });
    }
  };
}

// --- under the floor: usage, questions, events ---
function drawUsage() {
  if (!changed("usage", [S.usage, S.settings.agent])) return;
  $("usage").hidden = !S.usage || S.settings.agent === "practice";
  const plan = S.settings.agent === "codex" ? "Codex plan" : "Claude plan", level = (left) => (left < 5 ? "critical" : left < 20 ? "low" : "");
  const parts = (S.usage ?? []).map((w) => el("span", { class: `left ${level(w.left)}` }, `${plan}: ${w.left}% left ${w.name}`, w.resets ? ` · resets ${w.resets}` : ""));
  $("usage").replaceChildren(...(parts.length ? parts : [el("span", { class: "left" }, `${plan}: usage unknown`)]));
}
function drawNeeds() {
  const stuck = S.issues.filter((i) => i.state === "stuck");
  $("needs").hidden = !stuck.length;
  if (changed("needs", stuck.map((i) => [i.n, i.question, inList(i.n) === 0]))) $("needs").lastElementChild.replaceChildren(...stuck.map(need));
}
function need(i) { // a question that waits for your answer
  const q = i.question || {}, key = `answer ${i.n}`;
  const text = el("textarea", { rows: 2, "aria-label": `Answer for #${i.n}`, placeholder: "Your answer. The agent reads it on its next try.", oninput: () => (drafts[key] = text.value) });
  text.value = drafts[key] || "";
  const answer = async () => { if (await act("answer", { issue: i.n, text: text.value })) delete drafts[key]; };
  const close = async () => { if (await act("reject", { issue: i.n, why: text.value.trim() || NOT_NEEDED })) delete drafts[key]; };
  return el("div", { class: "ask", "data-n": i.n }, openButton(i.n), el("p", {}, q.text || ""),
    q.answer ? el("details", { open: q.answer.length < 700 }, el("summary", {}, "What the agent answered"), marks(q.answer)) : null, text,
    row(button("Answer, and try again", answer, ""), q.nothing ? button(CLOSE, close) : null,
      inList(i.n) === 0 ? button("Take it out of the sprint", () => move(i.n, null)) : null));
}
function drawEvents() {
  if (!changed("events", S.events.map((e) => e.id))) return;
  const words = (e) => `${e.issue ? `#${e.issue} ` : ""}${e.text}`, last = S.events[0];
  $("latest").textContent = last ? `${time(last.at)} ${words(last)}` : "nothing yet";
  $("events").replaceChildren(...S.events.map((e) => el("li", {}, button(`${time(e.at)}  ${words(e)}`, () => openEvent(e.id), e.ok ? "" : "bad"))));
}

// --- the git tree: each commit gets a lane, and lane 0 is main. An issue that an agent works on now is a dashed branch ---
const ROW = 30, LANE = 18;
let commits = [], treeTrouble = "";
async function readTree() {
  if (!$("tree").open || document.hidden) return;
  try { commits = (await get("/api/tree")).commits; treeTrouble = ""; } catch (e) { treeTrouble = e.message; }
  drawTree();
}
const madeFor = (c) => Number(/\(#(\d+)\)$/.exec(c.subject)?.[1] ?? 0); // the issue in a commit's title, or 0
function setLanes(rows) { // gives each commit its lane, and returns how many there are
  const waiting = [rows.find((c) => c.branches.includes("main"))?.sha ?? null]; // lane -> the commit it leads down to
  const free = () => { const k = waiting.indexOf(null, 1); return k > 0 ? k : waiting.length; };
  for (const c of rows) {
    const found = waiting.indexOf(c.sha);
    c.lane = found >= 0 ? found : free();
    waiting.forEach((sha, k) => { if (sha === c.sha) waiting[k] = null; });
    waiting[c.lane] = c.parents[0] ?? null;
    for (const p of c.parents.slice(1)) if (!waiting.includes(p)) waiting[free()] = p;
  }
  return Math.max(1, waiting.length);
}
function drawTree() {
  if (!S || !$("tree").open) return;
  const now = S.issues.filter((i) => i.state === "working" && i.place?.base).map((i) => ({
    sha: `issue-${i.n}`, parents: [i.place.base], subject: `${i.title} (#${i.n})`, who: `laptop ${i.place.laptop}`, branches: [], tags: [], station: i.place.station }));
  if (!changed("tree", [commits, now, treeTrouble])) return;
  const rows = [...now, ...commits].map((c) => ({ ...c }));
  $("tree").lastElementChild.replaceChildren(treeTrouble ? el("p", { class: "error" }, treeTrouble) : "",
    el("div", { class: "tree" }, picture(rows), el("div", { class: "rows" }, rows.map(treeRow))));
}
function svg(tag, attrs) {
  const node = document.createElementNS("http://www.w3.org/2000/svg", tag);
  for (const [k, v] of Object.entries(attrs)) node.setAttribute(k, v);
  return node;
}
function picture(rows) { // the lines and the dots, to the left of the titles
  const width = setLanes(rows) * LANE + 8, height = ROW * rows.length, row = new Map(rows.map((c, k) => [c.sha, k]));
  const x = (c) => 12 + c.lane * LANE, y = (k) => ROW * (k + 0.5), out = svg("svg", { width, height, "aria-hidden": "true" });
  const line = (c, k, parent, which) => { // which: 0 for the first parent, whose line bends at its end; others bend at once
    const to = row.get(parent), x1 = x(c), y1 = y(k), x2 = to === undefined ? x1 : x(rows[to]), y2 = to === undefined ? height : y(to);
    if (x1 === x2) return `M${x1} ${y1} V${y2}`;
    if (which) return `M${x1} ${y1} C${x1} ${y1 + ROW} ${x2} ${y1} ${x2} ${y1 + ROW} V${y2}`;
    return `M${x1} ${y1} V${y2 - ROW} C${x1} ${y2} ${x2} ${y2 - ROW} ${x2} ${y2}`;
  };
  rows.forEach((c, k) => c.parents.forEach((p, which) => out.append(svg("path", { d: line(c, k, p, which), class: c.station ? "now" : "" }))));
  rows.forEach((c, k) => {
    const n = madeFor(c);
    out.append(svg("circle", { cx: x(c), cy: y(k), r: 6, style: n ? hue(n) : "", class: `${c.station ? "now" : ""} ${n ? "issue" : ""}` }));
  });
  return out;
}
function treeRow(c) {
  const at = c.at && new Date(c.at * 1000).toLocaleTimeString([], HOUR);
  return el("button", { type: "button", onclick: () => (c.station ? openIssue(madeFor(c)) : openCommit(c)) },
    c.branches.map((b) => el("span", { class: "tag branch" }, b)), c.tags.map((t) => el("span", { class: "tag version-tag" }, t)),
    c.station ? el("span", { class: "tag" }, `now: ${c.station.replaceAll("-", " ")}`) : null,
    el("span", { class: "subject" }, c.subject),
    el("span", { class: "muted" }, c.who.replace("factory, ", ""), c.at ? ` · ${at} · ${c.sha.slice(0, 7)}` : ""));
}
async function openCommit(c) {
  let text;
  try { ({ text } = await get(`/api/commit?${c.sha}`)); } catch (e) { return complain(e.message); }
  const n = madeFor(c), sha = c.sha.slice(0, 7);
  dialog(c.subject, el("p", { class: "muted" }, c.at ? `${sha} · ${c.who} · ${when(c.at)}` : sha,
    issue(n) ? [" · ", openButton(n, `Issue #${n}`)] : null, onGitHub() ? [" · ", onHub("View on GitHub ↗", `/commit/${c.sha}`)] : null),
    el("pre", {}, text || "(no change in files)"));
}

// --- the whole page ---
function draw(force) {
  if (!S || dragged !== null || document.body.classList.contains("resizing")) return;
  const back = keepFocus();
  drawControl();
  drawFloor();
  drawLive();
  drawPlan(force);
  drawChat();
  drawNeeds();
  drawEvents();
  drawTree();
  drawUsage();
  back();
  markBusy();
}
async function poll() {
  try {
    S = moved(await get("/api/state"));
    draw();
  } catch (e) {
    $("trouble").hidden = false;
    $("trouble").textContent = `The factory doesn't answer. Is it still running in the terminal? (${e.message})`;
  }
}
async function openDesign() {
  let text;
  try { ({ text } = await get("/api/design")); } catch (e) { return complain(e.message); }
  const talk = closing(() => act("ask", { text: "Talk about the rules", means: rulesTalk() }));
  dialog("DESIGN.md: what this product is", el("pre", {}, text), row(button("Talk about the rules", talk, "", { disabled: Boolean(S.thinking) })));
}

for (const id of ["run", "pause", "stop", "prioritize"]) $(id).onclick = () => act(id);
$("new-issue").onclick = () => editIssue(0);
$("settings").onclick = settings;
$("help").onclick = () => $("welcome").showModal();
$("design").onclick = openDesign;
for (const id of ["search", "kind", "level", "big", "order"]) $(id).addEventListener("input", () => draw(true));
$("ask").addEventListener("submit", async (e) => {
  e.preventDefault();
  const t = $("ask-text");
  if (t.value.trim() && !S.thinking && (await act("ask", { text: t.value }))) t.value = "";
});
$("ask-text").addEventListener("keydown", (e) => {
  if (e.key !== "Enter" || e.shiftKey) return;
  e.preventDefault();
  $("ask").requestSubmit();
});
$("welcome").addEventListener("close", () => remember("factory-welcome", "seen"));
if (recall("factory-welcome") !== "seen") $("welcome").showModal();
for (const id of ["pm", "sprints-window", "happened", "tree"]) { // this browser remembers what you folded
  const was = recall(`factory-window-${id}`);
  if (was) $(id).open = was === "open";
  $(id).addEventListener("toggle", () => remember(`factory-window-${id}`, $(id).open ? "open" : "folded"));
}
for (const id of ["pm", "backlog-window", "sprints-window"]) $(id).addEventListener("toggle", arrange);
arrange();
tellDividers();
$("tree").addEventListener("toggle", readTree);
poll();
setInterval(poll, 1200);
setInterval(readTree, 4000);
