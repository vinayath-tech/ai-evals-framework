// Error-discovery review app.
//
// Four views:
//   Open coding  - read a trace, select text, write a free-text note
//   Map          - PCA projection of all records, coloured by cluster
//   Axial coding - failure modes the agent built from your notes, plus
//                  agent suggestions waiting for accept / dismiss
//   Label        - Pass / Fail per trace and failure mode (judge calibration)
//
// Every annotation is anchored to (record_id, segment, start, end), where
// start/end are character offsets into that segment's text as written by
// prepare_samples.py. Text is always rendered with textContent, never as HTML.

"use strict";

const POLL_MS = 4000;
const BACKUP_KEY = "error-discovery-backup-v1";
const INDEX_KEY = "error-discovery-index-v1";
const LABELS_BACKUP_KEY = "error-discovery-labels-v1";
const NOTE_GAP = 8;

// Cluster colours deliberately leave out orange: orange marks "annotated" on the map.
const CLUSTER_COLOURS = ["#4C78A8", "#54A24B", "#B279A2", "#E45756", "#72B7B2",
                         "#9D755D", "#D4B11E", "#FF9DA6", "#8C8C8C", "#3B5B92"];
const ANNOTATED_COLOUR = "#f97316";
const SHAPES = ["circle", "square", "diamond", "triangle"];

const state = {
  records: {},          // id -> record
  samples: [],          // [{record_id, reason, batch}]
  annotations: [],      // reviewer notes
  viewed: {},           // record_id -> ISO time first opened
  suggestions: [],      // agent suggestions
  patterns: { updated_at: null, modes: {} },
  graph: { clusters: 0, points: [] },
  index: 0,
  view: "content",
  segTexts: {},         // segment id -> text, for the record on screen
  detailsOpen: {},      // "record|segment" -> bool, remembers expand/collapse
  pending: null,        // {recordId, segment, start, end, editId}
  refreshWhenIdle: false,
  labels: {},           // record_id -> {failure mode: "pass" | "fail"}
  modeOpen: {},         // failure mode -> expanded in Axial coding?
  judges: [],           // HW5 judges with dev (and, once frozen, test) predictions
  splitOf: {},          // trace id -> train / dev / test
  judgeId: "",          // judge shown in the Label tab ("" = none)
  disagreeOnly: false,  // Label tab: only rows where judge and human differ
};

// ---------------------------------------------------------------------------
// Small helpers
// ---------------------------------------------------------------------------

function $(id) {
  return document.getElementById(id);
}

function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined && text !== null) node.textContent = text;
  return node;
}

function svgEl(tag, attrs) {
  const node = document.createElementNS("http://www.w3.org/2000/svg", tag);
  for (const name in attrs) {
    node.setAttribute(name, attrs[name]);
  }
  return node;
}

function truncate(text, max) {
  if (!text) return "";
  const flat = text.replace(/\s+/g, " ").trim();
  return flat.length > max ? flat.slice(0, max - 1) + "…" : flat;
}

function nowIso() {
  return new Date().toISOString();
}

function newId(prefix) {
  return prefix + Date.now().toString(36) + Math.random().toString(36).slice(2, 6);
}

function toast(message, warn) {
  const box = el("div", warn ? "toast warn" : "toast", message);
  $("toasts").appendChild(box);
  setTimeout(function () { box.remove(); }, 6000);
}

function setStatus(message, isError) {
  const status = $("save-status");
  status.textContent = message;
  status.classList.toggle("error", Boolean(isError));
}

async function getJson(path) {
  const response = await fetch(path, { cache: "no-store" });
  if (!response.ok) throw new Error(path + " returned " + response.status);
  return response.json();
}

async function postJson(path, body) {
  const response = await fetch(path, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  if (!response.ok) throw new Error(path + " returned " + response.status);
  return response.json();
}

function currentRecord() {
  const sample = state.samples[state.index];
  return sample ? state.records[sample.record_id] : null;
}

function annotationsFor(recordId) {
  const found = [];
  for (const annotation of state.annotations) {
    if (annotation.record_id === recordId) found.push(annotation);
  }
  return found;
}

function pendingSuggestionsFor(recordId) {
  const found = [];
  for (const suggestion of state.suggestions) {
    if (suggestion.status === "pending" && suggestion.record_id === recordId) found.push(suggestion);
  }
  return found;
}

function pendingSuggestionCount() {
  let count = 0;
  for (const suggestion of state.suggestions) {
    if (suggestion.status === "pending") count += 1;
  }
  return count;
}

// ---------------------------------------------------------------------------
// Saving
// ---------------------------------------------------------------------------

let saveTimer = null;

function saveAnnotations() {
  // Browser backup first, so a dead server never loses a note.
  localStorage.setItem(BACKUP_KEY, JSON.stringify({
    annotations: state.annotations, viewed: state.viewed, at: nowIso(),
  }));
  clearTimeout(saveTimer);
  saveTimer = setTimeout(sendAnnotations, 150);
  fillSampleSelect();
}

async function sendAnnotations() {
  setStatus("Saving…");
  try {
    await postJson("/api/annotations", { annotations: state.annotations, viewed: state.viewed });
    setStatus("Saved " + new Date().toLocaleTimeString());
  } catch (error) {
    setStatus("Save failed: kept in browser", true);
  }
}

// ---------------------------------------------------------------------------
// Navigation and views
// ---------------------------------------------------------------------------

function fillSampleSelect() {
  const select = $("sample-select");
  const annotatedIds = new Set();
  for (const annotation of state.annotations) annotatedIds.add(annotation.record_id);

  select.textContent = "";
  for (let i = 0; i < state.samples.length; i++) {
    const sample = state.samples[i];
    const record = state.records[sample.record_id];
    let marker = "  ";
    if (annotatedIds.has(sample.record_id)) marker = "● ";
    else if (state.viewed[sample.record_id]) marker = "✓ ";
    const title = record ? truncate(record.title, 50) : "(missing record)";
    const option = el("option", null, (i + 1) + ". " + marker + sample.record_id + " · " + title);
    option.value = String(i);
    select.appendChild(option);
  }
  select.value = String(state.index);
  fillTraceList(annotatedIds);
}

// Traces in numerical order (pilot-0001, pilot-0002, ...) instead of the
// order they were added to the review sample. "numeric" compares the digits
// as numbers, so pilot-9 would still sort before pilot-10.
function sortedSamples(samples) {
  const copy = samples.slice();
  copy.sort(function (a, b) { return a.record_id.localeCompare(b.record_id, "en", { numeric: true }); });
  return copy;
}

// Left-hand list of every trace in the sample, in the same order as the
// dropdown, so clicking one is the same as choosing it there.
function fillTraceList(annotatedIds) {
  const list = $("trace-list");
  list.textContent = "";
  $("trace-count").textContent = "(" + state.samples.length + ")";
  for (let i = 0; i < state.samples.length; i++) {
    const sample = state.samples[i];
    const record = state.records[sample.record_id];
    const button = el("button", "trace-item");
    button.type = "button";
    button.dataset.index = String(i);

    // Same markers as the dropdown: ● has notes, ✓ opened, blank not seen.
    let mark = "";
    let markClass = "trace-mark";
    if (annotatedIds.has(sample.record_id)) {
      mark = "●";
      markClass += " noted";
    } else if (state.viewed[sample.record_id]) {
      mark = "✓";
    }
    button.appendChild(el("span", markClass, mark));
    button.appendChild(el("span", "trace-id", sample.record_id));
    const title = record ? record.title : "(missing record)";
    const titleNode = el("span", "trace-title", title);
    titleNode.title = title;
    button.appendChild(titleNode);

    button.addEventListener("click", function () { goToIndex(i); });
    const item = el("li");
    item.appendChild(button);
    list.appendChild(item);
  }
  markActiveTrace();
}

// Highlight the trace on screen and keep it visible in the list.
function markActiveTrace() {
  const buttons = $("trace-list").querySelectorAll(".trace-item");
  for (const button of buttons) {
    const active = button.dataset.index === String(state.index);
    button.classList.toggle("active", active);
    if (active) button.scrollIntoView({ block: "nearest" });
  }
}

function goToIndex(index) {
  if (state.samples.length === 0) return;
  closePopover(false);
  state.index = Math.max(0, Math.min(state.samples.length - 1, index));
  localStorage.setItem(INDEX_KEY, String(state.index));
  $("sample-select").value = String(state.index);
  markActiveTrace();
  renderContent();
  window.scrollTo(0, 0);
}

function setView(view) {
  state.view = view;
  for (const tab of document.querySelectorAll(".tab")) {
    tab.classList.toggle("active", tab.dataset.view === view);
  }
  $("view-content").classList.toggle("hidden", view !== "content");
  $("view-map").classList.toggle("hidden", view !== "map");
  $("view-progress").classList.toggle("hidden", view !== "progress");
  $("view-labels").classList.toggle("hidden", view !== "labels");
  if (view === "content") renderContent();
  if (view === "map") renderMap();
  if (view === "progress") renderProgress();
  if (view === "labels") loadJudges().then(renderLabels);
}

// Jump to a note or suggestion: switch record, expand its block, flash it.
function goToItem(recordId, itemId) {
  let index = -1;
  for (let i = 0; i < state.samples.length; i++) {
    if (state.samples[i].record_id === recordId) index = i;
  }
  if (index < 0) {
    toast(recordId + " is not in the review sample yet.");
    return;
  }
  state.index = index;
  localStorage.setItem(INDEX_KEY, String(index));
  $("sample-select").value = String(index);
  markActiveTrace();
  setView("content");

  const pieces = $("article").querySelectorAll('.hl[data-ids~="' + itemId + '"]');
  if (pieces.length === 0) return;
  const details = pieces[0].closest("details");
  if (details && !details.open) {
    details.open = true;  // the toggle handler re-lays out the margin
  }
  pieces[0].scrollIntoView({ block: "center" });
  for (const piece of pieces) {
    piece.classList.remove("flash");
    void piece.offsetWidth;  // restart the animation
    piece.classList.add("flash");
  }
}

// ---------------------------------------------------------------------------
// Content view: header + trace
// ---------------------------------------------------------------------------

function renderHeader(record, sample) {
  const header = $("record-header");
  header.textContent = "";
  header.appendChild(el("h1", null, record.title || record.id));

  const row = el("div", "meta-row");
  row.appendChild(el("span", "badge group-" + record.group, record.group));
  for (const badge of record.badges || []) {
    const chip = el("span", "badge");
    chip.appendChild(el("span", "k", badge.field.replace(/_/g, " ") + ": "));
    chip.appendChild(document.createTextNode(badge.value.replace(/_/g, " ")));
    row.appendChild(chip);
  }
  for (const flag of record.flags || []) {
    row.appendChild(el("span", "badge flag", flag));
  }
  if (record.status && record.status !== "complete") {
    row.appendChild(el("span", "badge flag", "status: " + record.status));
  }
  header.appendChild(row);

  header.appendChild(el("div", "meta-small",
    record.id + " · cluster " + (record.cluster + 1) + " · " + (record.model || "") +
    " · in sample because: " + sample.reason + " (batch " + sample.batch + ")"));

  if (record.user_goal || record.expected) {
    const context = el("dl", "context");
    if (record.user_goal) {
      context.appendChild(el("dt", null, "User goal (simulated customer)"));
      let goal = record.user_goal;
      if (record.followup_goals && record.followup_goals.length) {
        goal += "  Then: " + record.followup_goals.join(" / ");
      }
      context.appendChild(el("dd", null, goal));
    }
    if (record.expected) {
      context.appendChild(el("dt", null, "Expected"));
      context.appendChild(el("dd", null, record.expected));
    }
    header.appendChild(context);
  }
}

function makeSegText(segment, text, isCode) {
  state.segTexts[segment] = text;
  const node = el("div", isCode ? "seg-text code" : "seg-text");
  node.dataset.seg = segment;
  return node;
}

function makeDetails(record, segment, summaryNodes, body, openByDefault) {
  const details = el("details");
  const key = record.id + "|" + segment;
  details.open = key in state.detailsOpen ? state.detailsOpen[key] : openByDefault;
  const summary = el("summary");
  for (const node of summaryNodes) summary.appendChild(node);
  details.appendChild(summary);
  details.appendChild(body);
  details.addEventListener("toggle", function () {
    state.detailsOpen[key] = details.open;
    layoutMargin();
  });
  return details;
}

function renderTool(record, block) {
  const box = el("div", block.is_error ? "tool is-error" : "tool");
  const name = el("div", "tool-name");
  name.appendChild(el("span", "role", "Tool call"));
  name.appendChild(document.createTextNode(block.name));
  if (block.is_error) name.appendChild(el("span", "badge flag", "is_error"));
  box.appendChild(name);

  const inputText = makeSegText(block.input.segment, block.input.text, true);
  // Short parameters stay open; they're usually the first thing to check.
  box.appendChild(makeDetails(record, block.input.segment,
    [el("span", "part-label", "Input ")], inputText, block.input.text.length < 160));

  const resultText = makeSegText(block.result.segment, block.result.text, true);
  box.appendChild(makeDetails(record, block.result.segment,
    [el("span", "part-label", "Result "), el("span", "sum-text", "· " + block.result.summary +
      " · " + block.result.text.length + " chars")],
    resultText, !block.result.collapsed));
  return box;
}

function renderMessage(kind, label, segment, text, aside) {
  const block = el("div", "block " + kind);
  const role = el("div", "role", label);
  if (aside) role.appendChild(el("span", "aside", "  " + aside));
  block.appendChild(role);
  block.appendChild(makeSegText(segment, text, false));
  return block;
}

function renderContent() {
  const record = currentRecord();
  const article = $("article");
  article.textContent = "";
  $("margin").textContent = "";
  state.segTexts = {};
  if (!record) {
    $("record-header").textContent = "No samples yet. Run prepare_samples.py.";
    return;
  }
  renderHeader(record, state.samples[state.index]);

  if (record.error_text) {
    article.appendChild(renderMessage("error", "Run error", "error", record.error_text));
  }

  for (const turn of record.turns) {
    const turnBox = el("div", "turn");
    if (record.turns.length > 1) {
      turnBox.appendChild(el("div", "turn-label", "Turn " + (turn.index + 1)));
    }
    for (const block of turn.blocks) {
      if (block.kind === "user") {
        turnBox.appendChild(renderMessage("user", "User", block.segment, block.text));
      } else if (block.kind === "tool") {
        turnBox.appendChild(renderTool(record, block));
      } else if (block.kind === "assistant") {
        const aside = block.stop_reason && block.stop_reason !== "end_turn" ? "stop_reason: " + block.stop_reason : "";
        turnBox.appendChild(renderMessage("assistant", "Assistant", block.segment, block.text, aside));
      }
    }
    article.appendChild(turnBox);
  }

  refreshHighlights();

  if (!state.viewed[record.id]) {
    state.viewed[record.id] = nowIso();
    saveAnnotations();
  }
}

// ---------------------------------------------------------------------------
// Highlights
// ---------------------------------------------------------------------------

function rangesFor(recordId, segment, textLength) {
  const ranges = [];
  function add(id, start, end, kind) {
    if (start >= 0 && end <= textLength && start < end) ranges.push({ id: id, start: start, end: end, kind: kind });
  }
  for (const annotation of state.annotations) {
    if (annotation.record_id === recordId && annotation.segment === segment) {
      add(annotation.id, annotation.start, annotation.end, "human");
    }
  }
  for (const suggestion of state.suggestions) {
    if (suggestion.status === "pending" && suggestion.record_id === recordId && suggestion.segment === segment) {
      add(suggestion.id, suggestion.start, suggestion.end, "agent");
    }
  }
  const pending = state.pending;
  if (pending && !pending.editId && pending.recordId === recordId && pending.segment === segment) {
    add("pending", pending.start, pending.end, "pending");
  }
  return ranges;
}

// Rebuild one segment's text as plain text runs and highlight spans.
// Overlapping ranges are handled by cutting the text at every range edge,
// so each piece knows every annotation that covers it (data-ids).
function paintSegment(segNode) {
  const record = currentRecord();
  const segment = segNode.dataset.seg;
  const text = state.segTexts[segment] || "";
  const ranges = rangesFor(record.id, segment, text.length);

  const cutSet = new Set([0, text.length]);
  for (const range of ranges) {
    cutSet.add(range.start);
    cutSet.add(range.end);
  }
  const cuts = Array.from(cutSet).sort(function (a, b) { return a - b; });

  segNode.textContent = "";
  for (let i = 0; i < cuts.length - 1; i++) {
    const from = cuts[i];
    const to = cuts[i + 1];
    const piece = text.slice(from, to);
    const ids = [];
    const kinds = new Set();
    for (const range of ranges) {
      if (range.start <= from && range.end >= to) {
        ids.push(range.id);
        kinds.add(range.kind);
      }
    }
    if (ids.length === 0) {
      segNode.appendChild(document.createTextNode(piece));
    } else {
      const span = el("span", "hl " + Array.from(kinds).join(" "), piece);
      span.dataset.ids = ids.join(" ");
      segNode.appendChild(span);
    }
  }
}

function refreshHighlights() {
  for (const segNode of $("article").querySelectorAll(".seg-text")) {
    paintSegment(segNode);
  }
  layoutMargin();
}

// ---------------------------------------------------------------------------
// Margin notes
// ---------------------------------------------------------------------------

function anchorFor(itemId) {
  const piece = $("article").querySelector('.hl[data-ids~="' + itemId + '"]');
  if (!piece) return null;
  // Inside a collapsed block: pin the note to the block's summary line.
  const details = piece.closest("details");
  if (details && !details.open) return details.querySelector("summary");
  return piece;
}

function buildHumanNote(annotation) {
  const note = el("div", "note human");
  note.dataset.id = annotation.id;
  if (annotation.source === "agent") note.appendChild(el("div", "tag", "accepted suggestion"));
  note.appendChild(el("div", "quote", "“" + truncate(annotation.quote, 110) + "”"));
  note.appendChild(el("div", "body", annotation.note));
  const actions = el("div", "actions");
  const edit = el("button", null, "Edit");
  edit.addEventListener("click", function () { startEdit(annotation.id); });
  const remove = el("button", null, "Delete");
  remove.addEventListener("click", function () { deleteAnnotation(annotation.id); });
  actions.appendChild(edit);
  actions.appendChild(remove);
  note.appendChild(actions);
  return note;
}

function buildSuggestionNote(suggestion) {
  const note = el("div", "note agent");
  note.dataset.id = suggestion.id;
  note.appendChild(el("div", "tag", "Agent suggestion · " + (suggestion.mode || "unnamed")));
  note.appendChild(el("div", "quote", "“" + truncate(suggestion.text, 110) + "”"));
  if (suggestion.note) note.appendChild(el("div", "body", suggestion.note));
  const actions = el("div", "actions");
  const accept = el("button", "accept", "Accept");
  accept.addEventListener("click", function () { decideSuggestions([suggestion.id], "accepted"); });
  const dismiss = el("button", "dismiss", "Dismiss");
  dismiss.addEventListener("click", function () { decideSuggestions([suggestion.id], "dismissed"); });
  actions.appendChild(accept);
  actions.appendChild(dismiss);
  note.appendChild(actions);
  return note;
}

function layoutMargin() {
  const record = currentRecord();
  const margin = $("margin");
  margin.textContent = "";
  if (!record || state.view !== "content") return;

  const items = [];
  for (const annotation of annotationsFor(record.id)) {
    items.push({ id: annotation.id, node: buildHumanNote(annotation) });
  }
  for (const suggestion of pendingSuggestionsFor(record.id)) {
    items.push({ id: suggestion.id, node: buildSuggestionNote(suggestion) });
  }

  // Offset of each anchor relative to the margin column. Both rects are
  // viewport-relative, so their difference is already scroll-independent.
  const marginTop = margin.getBoundingClientRect().top;
  for (const item of items) {
    const anchor = anchorFor(item.id);
    item.top = anchor ? anchor.getBoundingClientRect().top - marginTop : 0;
  }
  items.sort(function (a, b) { return a.top - b.top; });

  let nextFree = 0;
  for (const item of items) {
    margin.appendChild(item.node);
    const top = Math.max(item.top, nextFree);
    item.node.style.top = top + "px";
    nextFree = top + item.node.offsetHeight + NOTE_GAP;

    item.node.addEventListener("mouseenter", function () { setLinked([item.id], true); });
    item.node.addEventListener("mouseleave", function () { setLinked([item.id], false); });
  }
  margin.style.minHeight = nextFree + "px";
}

function setLinked(ids, on) {
  for (const id of ids) {
    for (const piece of $("article").querySelectorAll('.hl[data-ids~="' + id + '"]')) {
      piece.classList.toggle("linked", on);
    }
    const note = $("margin").querySelector('.note[data-id="' + id + '"]');
    if (note) note.classList.toggle("linked", on);
  }
}

let linkedIds = [];

function onArticleHover(event) {
  const piece = event.target.closest ? event.target.closest(".hl") : null;
  const ids = piece ? piece.dataset.ids.split(" ") : [];
  if (ids.join(" ") === linkedIds.join(" ")) return;
  setLinked(linkedIds, false);
  linkedIds = ids.filter(function (id) { return id !== "pending"; });
  setLinked(linkedIds, true);
}

// ---------------------------------------------------------------------------
// Selecting text and the note popover
// ---------------------------------------------------------------------------

// Characters of text inside `root` that come before `target` in document order.
function textBefore(root, target) {
  const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
  let total = 0;
  let node = walker.nextNode();
  while (node) {
    if (node === target) break;
    const position = target.compareDocumentPosition(node);
    if (!(position & Node.DOCUMENT_POSITION_PRECEDING)) break;
    total += node.length;
    node = walker.nextNode();
  }
  return total;
}

// Turn a DOM (node, offset) selection point into an offset in the segment text.
function textOffset(root, node, offset) {
  if (node.nodeType === Node.TEXT_NODE) {
    return textBefore(root, node) + offset;
  }
  // For element nodes the offset counts child nodes, not characters.
  let total = node === root ? 0 : textBefore(root, node);
  for (let i = 0; i < offset && i < node.childNodes.length; i++) {
    total += node.childNodes[i].textContent.length;
  }
  return total;
}

function segOf(node) {
  const element = node.nodeType === Node.TEXT_NODE ? node.parentElement : node;
  return element ? element.closest(".seg-text") : null;
}

function onArticleMouseUp() {
  if (popoverIsOpen()) return;
  const selection = window.getSelection();
  if (!selection || selection.isCollapsed || selection.rangeCount === 0) return;
  const range = selection.getRangeAt(0);
  const startSeg = segOf(range.startContainer);
  const endSeg = segOf(range.endContainer);
  if (!startSeg || startSeg !== endSeg) {
    if (startSeg || endSeg) toast("Select text inside a single block to annotate it.");
    return;
  }

  const segment = startSeg.dataset.seg;
  const text = state.segTexts[segment];
  let start = textOffset(startSeg, range.startContainer, range.startOffset);
  let end = textOffset(startSeg, range.endContainer, range.endOffset);
  // Trim surrounding whitespace so quotes stay tidy.
  while (start < end && /\s/.test(text[start])) start += 1;
  while (end > start && /\s/.test(text[end - 1])) end -= 1;
  if (end <= start) return;

  state.pending = { recordId: currentRecord().id, segment: segment, start: start, end: end, editId: null };
  // Paint a temporary highlight BEFORE focusing the input: focusing clears
  // the browser's own selection, and the reviewer must still see the span.
  selection.removeAllRanges();
  paintSegment(startSeg);
  const anchor = startSeg.querySelector('.hl[data-ids~="pending"]');
  openPopover(anchor || startSeg, text.slice(start, end), "");
}

function onArticleClick(event) {
  if (popoverIsOpen()) return;
  const selection = window.getSelection();
  if (selection && !selection.isCollapsed) return;
  const piece = event.target.closest ? event.target.closest(".hl.human") : null;
  if (!piece) return;
  // Click a yellow highlight to edit its (first) note.
  for (const id of piece.dataset.ids.split(" ")) {
    for (const annotation of state.annotations) {
      if (annotation.id === id) {
        startEdit(id);
        return;
      }
    }
  }
}

function popoverIsOpen() {
  return !$("popover").classList.contains("hidden");
}

function openPopover(anchor, quote, initialText) {
  const popover = $("popover");
  $("popover-quote").textContent = "“" + truncate(quote, 160) + "”";
  const input = $("popover-input");
  input.value = initialText;
  popover.classList.remove("hidden");

  const rect = anchor.getBoundingClientRect();
  const pageWidth = document.documentElement.clientWidth;
  let left = rect.left + window.scrollX;
  left = Math.min(left, window.scrollX + pageWidth - popover.offsetWidth - 12);
  popover.style.left = Math.max(8, left) + "px";
  popover.style.top = (rect.bottom + window.scrollY + 6) + "px";
  input.focus();
  input.setSelectionRange(input.value.length, input.value.length);
}

function closePopover(repaint) {
  const hadPending = state.pending;
  $("popover").classList.add("hidden");
  state.pending = null;
  if (repaint && hadPending) refreshHighlights();
  if (state.refreshWhenIdle) {
    state.refreshWhenIdle = false;
    refreshHighlights();
  }
}

function startEdit(annotationId) {
  let annotation = null;
  for (const candidate of state.annotations) {
    if (candidate.id === annotationId) annotation = candidate;
  }
  if (!annotation) return;
  state.pending = { recordId: annotation.record_id, segment: annotation.segment,
                    start: annotation.start, end: annotation.end, editId: annotation.id };
  const anchor = anchorFor(annotation.id) || $("article");
  openPopover(anchor, annotation.quote, annotation.note);
}

function savePopover() {
  const pending = state.pending;
  const note = $("popover-input").value.trim();
  if (!pending || !note) {
    closePopover(true);
    return;
  }
  if (pending.editId) {
    for (const annotation of state.annotations) {
      if (annotation.id === pending.editId) {
        annotation.note = note;
        annotation.updated_at = nowIso();
      }
    }
  } else {
    const text = state.segTexts[pending.segment];
    state.annotations.push({
      id: newId("a-"),
      record_id: pending.recordId,
      segment: pending.segment,
      start: pending.start,
      end: pending.end,
      quote: text.slice(pending.start, pending.end),
      note: note,
      source: "human",
      created_at: nowIso(),
    });
  }
  closePopover(true);
  saveAnnotations();
}

function deleteAnnotation(annotationId) {
  const kept = [];
  for (const annotation of state.annotations) {
    if (annotation.id !== annotationId) kept.push(annotation);
  }
  state.annotations = kept;
  refreshHighlights();
  saveAnnotations();
}

// ---------------------------------------------------------------------------
// Suggestions: accept turns one into an annotation, dismiss hides it
// ---------------------------------------------------------------------------

async function decideSuggestions(ids, decision) {
  if (ids.length === 0) return;
  const wanted = new Set(ids);
  for (const suggestion of state.suggestions) {
    if (!wanted.has(suggestion.id) || suggestion.status !== "pending") continue;
    suggestion.status = decision;
    if (decision === "accepted") {
      state.annotations.push({
        id: newId("a-"),
        record_id: suggestion.record_id,
        segment: suggestion.segment,
        start: suggestion.start,
        end: suggestion.end,
        quote: suggestion.text,
        note: suggestion.note ? suggestion.mode + ": " + suggestion.note : suggestion.mode,
        source: "agent",
        suggestion_id: suggestion.id,
        suggested_mode: suggestion.mode,
        created_at: nowIso(),
      });
    }
  }
  if (decision === "accepted") saveAnnotations();
  updatePendingBadge();
  if (state.view === "content") refreshHighlights();
  if (state.view === "progress") renderProgress();
  try {
    await postJson("/api/suggestions/decide", { ids: ids, decision: decision });
  } catch (error) {
    toast("Couldn't record the decision on the server. It will be retried on reload.", true);
  }
}

function updatePendingBadge() {
  const badge = $("pending-count");
  const count = pendingSuggestionCount();
  badge.textContent = String(count);
  badge.classList.toggle("hidden", count === 0);
}

// ---------------------------------------------------------------------------
// Map view
// ---------------------------------------------------------------------------

function convexHull(points) {
  // Monotone chain. Points are [x, y] in screen space.
  const sorted = points.slice().sort(function (a, b) { return a[0] - b[0] || a[1] - b[1]; });
  if (sorted.length < 3) return sorted;
  function cross(o, a, b) {
    return (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0]);
  }
  const lower = [];
  for (const point of sorted) {
    while (lower.length >= 2 && cross(lower[lower.length - 2], lower[lower.length - 1], point) <= 0) lower.pop();
    lower.push(point);
  }
  const upper = [];
  for (let i = sorted.length - 1; i >= 0; i--) {
    const point = sorted[i];
    while (upper.length >= 2 && cross(upper[upper.length - 2], upper[upper.length - 1], point) <= 0) upper.pop();
    upper.push(point);
  }
  upper.pop();
  lower.pop();
  return lower.concat(upper);
}

function shapeNode(shape, x, y, size, attrs) {
  if (shape === "circle") return svgEl("circle", Object.assign({ cx: x, cy: y, r: size }, attrs));
  if (shape === "square") {
    return svgEl("rect", Object.assign({ x: x - size, y: y - size, width: size * 2, height: size * 2 }, attrs));
  }
  let d;
  if (shape === "diamond") {
    const s = size * 1.3;
    d = "M" + x + " " + (y - s) + "L" + (x + s) + " " + y + "L" + x + " " + (y + s) + "L" + (x - s) + " " + y + "Z";
  } else {
    const s = size * 1.3;
    d = "M" + x + " " + (y - s) + "L" + (x + s) + " " + (y + s * 0.8) + "L" + (x - s) + " " + (y + s * 0.8) + "Z";
  }
  return svgEl("path", Object.assign({ d: d }, attrs));
}

function renderMap() {
  const svg = $("map-svg");
  svg.textContent = "";
  const points = state.graph.points;
  if (points.length === 0) return;

  const width = svg.clientWidth || 800;
  const height = svg.clientHeight || 620;
  const pad = 50;
  let minX = Infinity, maxX = -Infinity, minY = Infinity, maxY = -Infinity;
  for (const point of points) {
    minX = Math.min(minX, point.x); maxX = Math.max(maxX, point.x);
    minY = Math.min(minY, point.y); maxY = Math.max(maxY, point.y);
  }
  function sx(value) { return pad + (value - minX) / ((maxX - minX) || 1) * (width - pad * 2); }
  function sy(value) { return height - pad - (value - minY) / ((maxY - minY) || 1) * (height - pad * 2); }

  const sampleReasons = {};
  for (const sample of state.samples) sampleReasons[sample.record_id] = sample.reason;
  const noteCounts = {};
  for (const annotation of state.annotations) {
    noteCounts[annotation.record_id] = (noteCounts[annotation.record_id] || 0) + 1;
  }
  const groups = [];
  for (const point of points) if (groups.indexOf(point.group) < 0) groups.push(point.group);
  groups.sort();

  // Cluster hulls: a thick round-joined stroke pads the hull outward.
  const byCluster = {};
  for (const point of points) {
    if (!byCluster[point.cluster]) byCluster[point.cluster] = [];
    byCluster[point.cluster].push([sx(point.x), sy(point.y)]);
  }
  for (const cluster in byCluster) {
    const hull = convexHull(byCluster[cluster]);
    let d = "M" + hull[0][0] + " " + hull[0][1];
    for (let i = 1; i < hull.length; i++) d += "L" + hull[i][0] + " " + hull[i][1];
    if (hull.length === 1) d += "L" + hull[0][0] + " " + hull[0][1];
    d += "Z";
    const colour = CLUSTER_COLOURS[cluster % CLUSTER_COLOURS.length];
    svg.appendChild(svgEl("path", {
      d: d, fill: colour, "fill-opacity": 0.12, stroke: colour, "stroke-opacity": 0.16,
      "stroke-width": 44, "stroke-linejoin": "round", "stroke-linecap": "round",
    }));
  }

  const tooltip = $("map-tooltip");
  for (const point of points) {
    const inSample = point.id in sampleReasons;
    const annotated = (noteCounts[point.id] || 0) > 0;
    const shape = SHAPES[groups.indexOf(point.group) % SHAPES.length];
    const node = shapeNode(shape, sx(point.x), sy(point.y), inSample ? 8 : 5, {
      fill: annotated ? ANNOTATED_COLOUR : CLUSTER_COLOURS[point.cluster % CLUSTER_COLOURS.length],
      stroke: inSample ? "#111827" : "#fff",
      "stroke-width": inSample ? 2 : 1,
      class: inSample ? "node sample" : "node",
    });
    node.addEventListener("mousemove", function (event) {
      tooltip.textContent = "";
      tooltip.appendChild(el("div", null, point.title));
      let meta = point.id + " · " + point.group + " · cluster " + (point.cluster + 1);
      for (const badge of point.badges || []) {
        if (badge.field === "intent" || badge.field === "difficulty") meta += " · " + badge.value;
      }
      tooltip.appendChild(el("div", "muted", meta));
      tooltip.appendChild(el("div", "muted",
        (noteCounts[point.id] || 0) + " notes · " +
        (inSample ? "in sample (" + sampleReasons[point.id] + ")" : "not in sample") +
        (state.viewed[point.id] ? " · viewed" : "")));
      tooltip.style.left = (event.clientX + 14) + "px";
      tooltip.style.top = (event.clientY + 14) + "px";
      tooltip.classList.remove("hidden");
    });
    node.addEventListener("mouseleave", function () { tooltip.classList.add("hidden"); });
    if (inSample) {
      node.addEventListener("click", function () {
        tooltip.classList.add("hidden");
        for (let i = 0; i < state.samples.length; i++) {
          if (state.samples[i].record_id === point.id) state.index = i;
        }
        $("sample-select").value = String(state.index);
        setView("content");
        window.scrollTo(0, 0);
      });
    }
    svg.appendChild(node);
  }

  renderMapLegend(groups);
}

function renderMapLegend(groups) {
  const legend = $("map-legend");
  legend.textContent = "";
  legend.appendChild(el("h3", null, "Clusters (colour)"));
  const sizes = {};
  for (const point of state.graph.points) sizes[point.cluster] = (sizes[point.cluster] || 0) + 1;
  for (let c = 0; c < state.graph.clusters; c++) {
    const row = el("div", "row");
    const swatch = el("span", "chip", " ");
    swatch.style.background = CLUSTER_COLOURS[c % CLUSTER_COLOURS.length];
    row.appendChild(swatch);
    row.appendChild(document.createTextNode("Cluster " + (c + 1) + " (" + (sizes[c] || 0) + ")"));
    legend.appendChild(row);
  }
  legend.appendChild(el("h3", null, "Scenario group (shape)"));
  for (let i = 0; i < groups.length; i++) {
    const row = el("div", "row");
    const icon = svgEl("svg", { width: 18, height: 18 });
    icon.appendChild(shapeNode(SHAPES[i % SHAPES.length], 9, 9, 6, { fill: "#9ca3af" }));
    row.appendChild(icon);
    row.appendChild(document.createTextNode(groups[i]));
    legend.appendChild(row);
  }
  legend.appendChild(el("h3", null, "Status"));
  const annotatedRow = el("div", "row");
  const annotatedIcon = svgEl("svg", { width: 18, height: 18 });
  annotatedIcon.appendChild(svgEl("circle", { cx: 9, cy: 9, r: 6, fill: ANNOTATED_COLOUR }));
  annotatedRow.appendChild(annotatedIcon);
  annotatedRow.appendChild(document.createTextNode("has notes"));
  legend.appendChild(annotatedRow);
  const sampleRow = el("div", "row");
  const sampleIcon = svgEl("svg", { width: 18, height: 18 });
  sampleIcon.appendChild(svgEl("circle", { cx: 9, cy: 9, r: 7, fill: "#fff", stroke: "#111827", "stroke-width": 2 }));
  sampleRow.appendChild(sampleIcon);
  sampleRow.appendChild(document.createTextNode("in sample (click to open)"));
  legend.appendChild(sampleRow);
}

// ---------------------------------------------------------------------------
// Axial coding view: coverage, failure-mode list, suggestion queue
// ---------------------------------------------------------------------------

function renderCoverage() {
  const box = $("coverage");
  box.textContent = "";
  const annotatedIds = new Set();
  for (const annotation of state.annotations) annotatedIds.add(annotation.record_id);
  let viewedInSample = 0;
  for (const sample of state.samples) if (state.viewed[sample.record_id]) viewedInSample += 1;

  function stat(value, label) {
    const node = el("div", "stat");
    node.appendChild(el("b", null, String(value)));
    node.appendChild(document.createTextNode(label));
    box.appendChild(node);
  }
  stat(viewedInSample + " / " + state.samples.length, "samples viewed");
  stat(annotatedIds.size, "records with notes");
  stat(state.annotations.length, "notes");
  stat(Object.keys(state.patterns.modes || {}).length, "failure modes");

  // Viewed records per cluster, so gaps in coverage are obvious.
  const chips = el("div", "stat");
  chips.appendChild(el("b", null, "Clusters"));
  const row = el("div", "cluster-chips");
  const total = {};
  const seen = {};
  for (const point of state.graph.points) {
    total[point.cluster] = (total[point.cluster] || 0) + 1;
    if (state.viewed[point.id]) seen[point.cluster] = (seen[point.cluster] || 0) + 1;
  }
  for (let c = 0; c < state.graph.clusters; c++) {
    const chip = el("span", "chip", (c + 1) + ": " + (seen[c] || 0) + "/" + (total[c] || 0));
    chip.style.background = CLUSTER_COLOURS[c % CLUSTER_COLOURS.length];
    chip.style.opacity = seen[c] ? 1 : 0.45;
    row.appendChild(chip);
  }
  chips.appendChild(row);
  box.appendChild(chips);
}

// "No failure (works as expected)" holds positive notes; it isn't a failure mode.
function isNonFailureMode(name) {
  return /^no failure/i.test(name);
}

// Failure modes with their notes, most notes first, non-failure groups last.
function orderedModes() {
  const annotationById = {};
  for (const annotation of state.annotations) annotationById[annotation.id] = annotation;
  const modes = state.patterns.modes || {};
  const items = [];
  for (const name of Object.keys(modes)) {
    const mode = modes[name];
    const notes = [];
    for (const id of mode.annotation_ids || []) {
      if (annotationById[id]) notes.push(annotationById[id]);
    }
    const records = new Set();
    for (const note of notes) records.add(note.record_id);
    items.push({ name: name, mode: mode, notes: notes, recordCount: records.size,
                 isFailure: !isNonFailureMode(name) });
  }
  items.sort(function (a, b) {
    if (a.isFailure !== b.isFailure) return a.isFailure ? -1 : 1;
    return b.notes.length - a.notes.length;
  });
  return items;
}

function compareNotes(a, b) {
  if (a.record_id !== b.record_id) return a.record_id < b.record_id ? -1 : 1;
  if (a.segment !== b.segment) return a.segment < b.segment ? -1 : 1;
  return a.start - b.start;
}

// A readable table of notes: trace, quoted text, note. Rows jump to the note.
function notesTable(notes) {
  const table = el("table", "notes-table");
  const head = el("tr");
  head.appendChild(el("th", "col-trace", "Trace"));
  head.appendChild(el("th", "col-quote", "Quoted text"));
  head.appendChild(el("th", "col-note", "Note"));
  const thead = el("thead");
  thead.appendChild(head);
  table.appendChild(thead);

  const tbody = el("tbody");
  const sorted = notes.slice().sort(compareNotes);
  let previousRecord = null;
  for (const note of sorted) {
    const row = el("tr");
    // Show each trace id once, so notes from the same trace read as a group.
    const traceCell = el("td", "col-trace", note.record_id === previousRecord ? "" : note.record_id);
    if (note.record_id !== previousRecord && previousRecord !== null) row.classList.add("new-trace");
    previousRecord = note.record_id;
    row.appendChild(traceCell);
    row.appendChild(el("td", "col-quote", "“" + truncate(note.quote, 220) + "”"));
    const noteCell = el("td", "col-note", note.note);
    if (note.source === "agent") noteCell.appendChild(el("span", "from-agent", " accepted suggestion"));
    row.appendChild(noteCell);
    row.title = "Open " + note.record_id + " at this note";
    row.addEventListener("click", function () { goToItem(note.record_id, note.id); });
    tbody.appendChild(row);
  }
  table.appendChild(tbody);
  return table;
}

function renderModes() {
  const container = $("modes");
  container.textContent = "";
  const items = orderedModes();
  const categorised = new Set();
  let maxNotes = 1;
  for (const item of items) {
    maxNotes = Math.max(maxNotes, item.notes.length);
    for (const note of item.notes) categorised.add(note.id);
  }

  if (items.length === 0) {
    container.appendChild(el("div", "empty",
      "No failure modes yet. Add notes in Open coding; the agent groups them into modes here as they come in."));
  }

  for (const item of items) {
    const card = el("details", item.isFailure ? "mode-card" : "mode-card non-failure");
    const key = item.name;
    card.open = key in state.modeOpen ? state.modeOpen[key] : true;
    card.addEventListener("toggle", function () { state.modeOpen[key] = card.open; });

    let suggested = 0;
    for (const suggestion of state.suggestions) {
      if (suggestion.status === "pending" && suggestion.mode === item.name) suggested += 1;
    }

    const summary = el("summary", "mode-head");
    summary.appendChild(el("span", "mode-name", item.name));
    let stats = item.notes.length + " note" + (item.notes.length === 1 ? "" : "s") +
                " · " + item.recordCount + " trace" + (item.recordCount === 1 ? "" : "s");
    if (suggested) stats += " · " + suggested + " suggested";
    summary.appendChild(el("span", "mode-stats", stats));
    const bar = el("span", "mode-bar");
    const fill = el("span", "mode-fill");
    fill.style.width = Math.round(100 * item.notes.length / maxNotes) + "%";
    bar.appendChild(fill);
    summary.appendChild(bar);
    card.appendChild(summary);

    if (item.mode.description) card.appendChild(el("p", "mode-desc", item.mode.description));
    if (item.notes.length > 0) {
      card.appendChild(notesTable(item.notes));
    } else {
      // Fall back to example quotes if the agent didn't list annotation ids.
      for (const quote of item.mode.example_quotes || []) {
        card.appendChild(el("p", "mode-desc", "“" + truncate(quote, 160) + "”"));
      }
    }
    container.appendChild(card);
  }

  // Notes the agent hasn't placed in a mode yet.
  const uncategorised = $("uncategorised");
  uncategorised.textContent = "";
  const waiting = [];
  for (const annotation of state.annotations) {
    if (!categorised.has(annotation.id)) waiting.push(annotation);
  }
  if (waiting.length > 0) {
    const card = el("div", "mode-card uncat");
    const head = el("div", "mode-head");
    head.appendChild(el("span", "mode-name", "Not in a failure mode yet"));
    head.appendChild(el("span", "mode-stats", waiting.length + " notes · the agent will group these"));
    card.appendChild(head);
    card.appendChild(notesTable(waiting));
    uncategorised.appendChild(card);
  }
}

// ---------------------------------------------------------------------------
// Label view: Pass / Fail per trace and failure mode, for judge calibration
// ---------------------------------------------------------------------------

let labelsTimer = null;

function saveLabels() {
  localStorage.setItem(LABELS_BACKUP_KEY, JSON.stringify(state.labels));
  clearTimeout(labelsTimer);
  labelsTimer = setTimeout(async function () {
    setStatus("Saving…");
    try {
      await postJson("/api/labels", { labels: state.labels });
      setStatus("Saved " + new Date().toLocaleTimeString());
    } catch (error) {
      setStatus("Save failed: kept in browser", true);
    }
  }, 150);
}

function labelFor(recordId, mode) {
  const row = state.labels[recordId];
  return row && row[mode] ? row[mode] : "";
}

function setLabel(recordId, mode, value) {
  if (!state.labels[recordId]) state.labels[recordId] = {};
  if (value) {
    state.labels[recordId][mode] = value;
  } else {
    delete state.labels[recordId][mode];
  }
}

// How many notes link each trace to each mode: counts[record][mode].
function noteCountsByRecordAndMode(items) {
  const counts = {};
  for (const item of items) {
    for (const note of item.notes) {
      if (!counts[note.record_id]) counts[note.record_id] = {};
      counts[note.record_id][item.name] = (counts[note.record_id][item.name] || 0) + 1;
    }
  }
  return counts;
}

function failureModeItems() {
  const failures = [];
  for (const item of orderedModes()) {
    if (item.isFailure) failures.push(item);
  }
  return failures;
}

function updateLabelsSummary(modeNames) {
  let pass = 0, fail = 0, total = 0;
  for (const sample of state.samples) {
    for (const mode of modeNames) {
      total += 1;
      const value = labelFor(sample.record_id, mode);
      if (value === "pass") pass += 1;
      if (value === "fail") fail += 1;
    }
  }
  $("labels-summary").textContent = (pass + fail) + " of " + total + " cells labelled · " +
    fail + " fail · " + pass + " pass";
}

async function loadJudges() {
  try {
    const data = await getJson("/api/judges");
    state.judges = data.judges || [];
    state.splitOf = data.split_of || {};
  } catch (error) {
    state.judges = [];
  }
  const select = $("judge-select");
  select.textContent = "";
  const none = el("option", null, "No judge shown");
  none.value = "";
  select.appendChild(none);
  for (const judge of state.judges) {
    const option = el("option", null, "v" + judge.version + " · " + judge.judge_model +
                      (judge.frozen ? " · frozen" : "") + " · " + judge.judge_id);
    option.value = judge.judge_id;
    select.appendChild(option);
  }
  let stillThere = false;
  for (const judge of state.judges) if (judge.judge_id === state.judgeId) stillThere = true;
  if (!stillThere && state.judges.length > 0) state.judgeId = state.judges[state.judges.length - 1].judge_id;
  if (!stillThere && state.judges.length === 0) state.judgeId = "";
  select.value = state.judgeId;
}

function selectedJudge() {
  for (const judge of state.judges) if (judge.judge_id === state.judgeId) return judge;
  return null;
}

// Judge verdict + critique under the human label, for the judge's own mode.
function judgeCellInfo(judge, recordId) {
  const box = el("div", "judge-info");
  const split = state.splitOf[recordId] || "";
  const prediction = judge.predictions[recordId];
  if (!prediction) {
    let reason = "not judged";
    if (split === "train") reason = "train: used as prompt example";
    if (split === "test") reason = "test: hidden until frozen";
    box.appendChild(el("span", "judge-none", reason));
    return { node: box, disagrees: false };
  }
  const human = labelFor(recordId, judge.mode_name);
  const verdict = prediction.verdict === 1 ? "pass" : prediction.verdict === 0 ? "fail" : "invalid";
  const disagrees = human !== "" && human !== verdict;
  const badge = el("span", "judge-badge " + verdict, "Judge: " + verdict);
  box.appendChild(badge);
  box.appendChild(el("span", disagrees ? "judge-agree no" : "judge-agree yes", disagrees ? "✗ disagrees" : "✓ agrees"));
  const details = el("details", "judge-critique");
  details.appendChild(el("summary", null, "critique"));
  details.appendChild(el("p", null, prediction.critique));
  box.appendChild(details);
  return { node: box, disagrees: disagrees };
}

function renderLabels() {
  const table = $("labels-table");
  table.textContent = "";
  const items = failureModeItems();
  const modeNames = [];
  for (const item of items) modeNames.push(item.name);
  const counts = noteCountsByRecordAndMode(items);

  if (items.length === 0) {
    const row = el("tr");
    row.appendChild(el("td", "empty", "No failure modes yet. They appear in Axial coding first."));
    table.appendChild(row);
    updateLabelsSummary(modeNames);
    return;
  }

  const head = el("tr");
  head.appendChild(el("th", "trace-head", "Trace"));
  for (const item of items) {
    const th = el("th", "mode-col", item.name);
    th.title = item.mode.description || item.name;
    head.appendChild(th);
  }
  const thead = el("thead");
  thead.appendChild(head);
  table.appendChild(thead);

  const judge = selectedJudge();
  const tbody = el("tbody");
  for (const sample of state.samples) {
    const record = state.records[sample.record_id];
    if (!record) continue;
    const row = el("tr");
    let rowDisagrees = false;
    const traceCell = el("th", "trace-cell");
    const link = el("button", "trace-link", record.id);
    link.addEventListener("click", function () {
      for (let i = 0; i < state.samples.length; i++) {
        if (state.samples[i].record_id === record.id) state.index = i;
      }
      $("sample-select").value = String(state.index);
      setView("content");
      window.scrollTo(0, 0);
    });
    traceCell.appendChild(link);
    traceCell.appendChild(el("div", "trace-title", truncate(record.title, 70)));
    if (state.splitOf[record.id]) traceCell.appendChild(el("span", "split-tag " + state.splitOf[record.id], state.splitOf[record.id]));
    row.appendChild(traceCell);

    for (const mode of modeNames) {
      const cell = el("td", "label-cell");
      const select = el("select", "label-select");
      const choices = [["", "—"], ["pass", "Pass"], ["fail", "Fail"]];
      for (const choice of choices) {
        const option = el("option", null, choice[1]);
        option.value = choice[0];
        select.appendChild(option);
      }
      select.value = labelFor(record.id, mode);
      select.className = "label-select " + (select.value || "unset");
      select.setAttribute("aria-label", record.id + ": " + mode);
      select.addEventListener("change", function () {
        setLabel(record.id, mode, select.value);
        select.className = "label-select " + (select.value || "unset");
        updateLabelsSummary(modeNames);
        saveLabels();
      });
      cell.appendChild(select);
      // A changed human label changes agreement, so redraw the judge column.
      if (judge && mode === judge.mode_name) {
        select.addEventListener("change", function () { renderLabels(); });
      }
      const noteCount = counts[record.id] ? counts[record.id][mode] || 0 : 0;
      if (noteCount > 0) {
        cell.appendChild(el("span", "note-hint", noteCount + " note" + (noteCount === 1 ? "" : "s")));
      }
      if (judge && mode === judge.mode_name) {
        cell.classList.add("judged");
        const info = judgeCellInfo(judge, record.id);
        cell.appendChild(info.node);
        if (info.disagrees) {
          rowDisagrees = true;
          cell.classList.add("disagree");
        }
      }
      row.appendChild(cell);
    }
    if (state.disagreeOnly && judge && !rowDisagrees) continue;
    tbody.appendChild(row);
  }
  table.appendChild(tbody);
  updateLabelsSummary(modeNames);
}

function fillLabelsFromNotes() {
  const items = failureModeItems();
  const counts = noteCountsByRecordAndMode(items);
  let filled = 0;
  for (const sample of state.samples) {
    for (const item of items) {
      if (labelFor(sample.record_id, item.name)) continue;
      const hasNotes = counts[sample.record_id] && counts[sample.record_id][item.name];
      setLabel(sample.record_id, item.name, hasNotes ? "fail" : "pass");
      filled += 1;
    }
  }
  if (filled === 0) {
    toast("Every cell already has a label.");
    return;
  }
  saveLabels();
  renderLabels();
  toast(filled + " blank cells filled. Review them: a trace with no notes isn't always a pass.");
}

function csvField(value) {
  const text = String(value === undefined || value === null ? "" : value);
  if (/[",\n\r]/.test(text)) return '"' + text.replace(/"/g, '""') + '"';
  return text;
}

function downloadLabelsCsv() {
  const items = failureModeItems();
  const header = ["record_id", "title"];
  for (const item of items) header.push(item.name);
  const lines = [];
  const headerFields = [];
  for (const field of header) headerFields.push(csvField(field));
  lines.push(headerFields.join(","));
  for (const sample of state.samples) {
    const record = state.records[sample.record_id];
    if (!record) continue;
    const fields = [csvField(record.id), csvField(record.title)];
    for (const item of items) fields.push(csvField(labelFor(record.id, item.name)));
    lines.push(fields.join(","));
  }
  const blob = new Blob([lines.join("\r\n") + "\r\n"], { type: "text/csv;charset=utf-8" });
  const link = document.createElement("a");
  link.href = URL.createObjectURL(blob);
  link.download = "labels.csv";
  document.body.appendChild(link);
  link.click();
  link.remove();
  URL.revokeObjectURL(link.href);
}

function renderSuggestionQueue() {
  const list = $("suggest-list");
  list.textContent = "";
  $("select-all").checked = false;
  let pending = 0, accepted = 0, dismissed = 0;
  for (const suggestion of state.suggestions) {
    if (suggestion.status === "pending") pending += 1;
    if (suggestion.status === "accepted") accepted += 1;
    if (suggestion.status === "dismissed") dismissed += 1;
  }
  $("suggest-summary").textContent = pending + " pending · " + accepted + " accepted · " + dismissed + " dismissed";

  if (pending === 0) {
    list.appendChild(el("div", "suggest-empty",
      "No suggestions waiting. After you've annotated about 5 records, the agent scans every record for each failure mode and queues matches here."));
    return;
  }
  for (const suggestion of state.suggestions) {
    if (suggestion.status !== "pending") continue;
    const row = el("div", "suggest-row");
    const box = el("input");
    box.type = "checkbox";
    box.dataset.id = suggestion.id;
    row.appendChild(box);
    row.appendChild(el("span", "mode", suggestion.mode || "unnamed"));
    const link = el("button", "quote-link", "“" + truncate(suggestion.text, 180) + "”");
    if (suggestion.note) link.appendChild(el("span", "snote", suggestion.note));
    link.addEventListener("click", function () { goToItem(suggestion.record_id, suggestion.id); });
    row.appendChild(link);
    row.appendChild(el("span", "rid", suggestion.record_id));
    list.appendChild(row);
  }
}

function selectedSuggestionIds() {
  const ids = [];
  for (const box of $("suggest-list").querySelectorAll("input[type=checkbox]")) {
    if (box.checked) ids.push(box.dataset.id);
  }
  return ids;
}

function renderProgress() {
  renderCoverage();
  renderModes();
  renderSuggestionQueue();
}

// ---------------------------------------------------------------------------
// Polling for agent updates
// ---------------------------------------------------------------------------

async function poll() {
  let samples, suggestions, patterns;
  try {
    const results = await Promise.all([
      getJson("/api/samples"), getJson("/api/suggestions"), getJson("/api/patterns"),
    ]);
    samples = results[0];
    suggestions = results[1];
    patterns = results[2];
  } catch (error) {
    setStatus("Server unreachable", true);
    return;
  }
  if ($("save-status").classList.contains("error") && $("save-status").textContent === "Server unreachable") {
    setStatus("Reconnected");
  }

  // New samples are appended, so the current index still points at the same record.
  const known = new Set();
  for (const sample of state.samples) known.add(sample.record_id);
  const added = [];
  for (const sample of samples.samples) if (!known.has(sample.record_id)) added.push(sample);
  if (added.length > 0) {
    // Sorting can move the trace on screen to a new position, so find it again.
    const onScreen = currentRecord();
    state.samples = sortedSamples(samples.samples);
    if (onScreen) {
      for (let i = 0; i < state.samples.length; i++) {
        if (state.samples[i].record_id === onScreen.id) state.index = i;
      }
    }
    fillSampleSelect();
    toast(added.length + " new sample" + (added.length === 1 ? "" : "s") + " added: " + added[0].reason);
  }

  const knownSuggestions = new Set();
  for (const suggestion of state.suggestions) knownSuggestions.add(suggestion.id);
  let newPending = 0;
  let changed = suggestions.suggestions.length !== state.suggestions.length;
  for (const suggestion of suggestions.suggestions) {
    if (!knownSuggestions.has(suggestion.id)) {
      changed = true;
      if (suggestion.status === "pending") newPending += 1;
    }
  }
  if (changed) {
    state.suggestions = suggestions.suggestions;
    updatePendingBadge();
    if (newPending > 0) toast(newPending + " new agent suggestion" + (newPending === 1 ? "" : "s") + " to review");
    if (state.view === "content") {
      // Don't repaint under an open note: it would drop the pending highlight.
      if (popoverIsOpen()) state.refreshWhenIdle = true;
      else refreshHighlights();
    }
  }

  const patternsChanged = patterns.updated_at !== state.patterns.updated_at;
  if (patternsChanged) {
    state.patterns = patterns;
    toast("Failure modes updated (" + Object.keys(patterns.modes || {}).length + ")");
  }
  if (state.view === "progress" && (changed || patternsChanged || added.length > 0)) renderProgress();
  // New or renamed failure modes change the label columns.
  if (state.view === "labels" && (patternsChanged || added.length > 0)) renderLabels();
}

// ---------------------------------------------------------------------------
// Start-up
// ---------------------------------------------------------------------------

async function init() {
  let results;
  try {
    results = await Promise.all([
      getJson("/api/records"), getJson("/api/samples"), getJson("/api/annotations"),
      getJson("/api/graph"), getJson("/api/patterns"), getJson("/api/suggestions"),
      getJson("/api/labels"),
    ]);
  } catch (error) {
    setStatus("Couldn't load data", true);
    return;
  }
  for (const record of results[0].records) state.records[record.id] = record;
  state.samples = sortedSamples(results[1].samples);
  state.annotations = results[2].annotations || [];
  state.viewed = results[2].viewed || {};
  state.graph = results[3];
  state.patterns = results[4];
  state.suggestions = results[5].suggestions;
  state.labels = results[6].labels || {};

  // If the server file is empty but the browser has notes, offer them back.
  const backup = JSON.parse(localStorage.getItem(BACKUP_KEY) || "null");
  if (state.annotations.length === 0 && backup && backup.annotations && backup.annotations.length > 0) {
    if (window.confirm("The server has no notes, but this browser has " + backup.annotations.length +
                       " saved. Restore them?")) {
      state.annotations = backup.annotations;
      state.viewed = backup.viewed || {};
      sendAnnotations();
    }
  }

  const savedIndex = parseInt(localStorage.getItem(INDEX_KEY) || "0", 10);
  state.index = Math.min(isNaN(savedIndex) ? 0 : savedIndex, Math.max(0, state.samples.length - 1));

  fillSampleSelect();
  updatePendingBadge();
  setStatus("Ready");
  setView("content");
  setInterval(poll, POLL_MS);
}

function wireEvents() {
  for (const tab of document.querySelectorAll(".tab")) {
    tab.addEventListener("click", function () { setView(tab.dataset.view); });
  }
  $("prev").addEventListener("click", function () { goToIndex(state.index - 1); });
  $("next").addEventListener("click", function () { goToIndex(state.index + 1); });
  $("sample-select").addEventListener("change", function (event) {
    goToIndex(parseInt(event.target.value, 10));
  });

  const article = $("article");
  article.addEventListener("mouseup", onArticleMouseUp);
  article.addEventListener("click", onArticleClick);
  article.addEventListener("mouseover", onArticleHover);
  article.addEventListener("mouseleave", function () {
    setLinked(linkedIds, false);
    linkedIds = [];
  });

  const input = $("popover-input");
  input.addEventListener("keydown", function (event) {
    if (event.key === "Enter" && !event.shiftKey) {
      event.preventDefault();
      savePopover();
    } else if (event.key === "Escape") {
      event.preventDefault();
      closePopover(true);
    }
  });
  // Clicking anywhere outside the popover cancels it.
  document.addEventListener("mousedown", function (event) {
    if (popoverIsOpen() && !$("popover").contains(event.target)) closePopover(true);
  });

  document.addEventListener("keydown", function (event) {
    const tag = event.target.tagName;
    if (tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT") return;
    if (state.view !== "content") return;
    if (event.key === "ArrowLeft") goToIndex(state.index - 1);
    if (event.key === "ArrowRight") goToIndex(state.index + 1);
  });

  $("select-all").addEventListener("change", function (event) {
    for (const box of $("suggest-list").querySelectorAll("input[type=checkbox]")) {
      box.checked = event.target.checked;
    }
  });
  $("accept-selected").addEventListener("click", function () {
    decideSuggestions(selectedSuggestionIds(), "accepted");
  });
  $("dismiss-selected").addEventListener("click", function () {
    decideSuggestions(selectedSuggestionIds(), "dismissed");
  });
  $("labels-fill").addEventListener("click", fillLabelsFromNotes);
  $("labels-csv").addEventListener("click", downloadLabelsCsv);
  $("judge-select").addEventListener("change", function (event) {
    state.judgeId = event.target.value;
    renderLabels();
  });
  $("disagree-only").addEventListener("change", function (event) {
    state.disagreeOnly = event.target.checked;
    renderLabels();
  });

  let resizeTimer = null;
  window.addEventListener("resize", function () {
    clearTimeout(resizeTimer);
    resizeTimer = setTimeout(function () {
      if (state.view === "content") layoutMargin();
      if (state.view === "map") renderMap();
    }, 150);
  });
}

wireEvents();
init();
