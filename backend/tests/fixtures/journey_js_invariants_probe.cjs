/* Direct regression probe for Blocker 2, Blocker 3, Blocker 4, and Nit 1. */
const vm = require("node:vm");
const fs = require("node:fs");
const path = require("node:path");
const assert = require("node:assert/strict");

const [, , draftsPath, manualEntryPath, drawerPath] = process.argv;
const draftsSrc = fs.readFileSync(draftsPath, "utf8");
const manualSrc = fs.readFileSync(manualEntryPath, "utf8");
const drawerSrc = fs.readFileSync(drawerPath, "utf8");
const fundingSrc = fs.readFileSync(path.join(path.dirname(manualEntryPath), "expense-funding.js"), "utf8");
const ackSrc = fs.readFileSync(path.join(path.dirname(manualEntryPath), "manual-draft-ack.js"), "utf8");

function createStorage(entries, state) {
  return {
    get length() { return entries.size; },
    key: i => [...entries.keys()][i],
    getItem: k => entries.get(k) ?? null,
    setItem: (k, v) => {
      if (state.allowThrow && state.throwOnPersist) throw new Error("QuotaExceededError");
      entries.set(k, v);
    },
    removeItem: k => entries.delete(k),
  };
}

function createManualElements(refA, withTimeFields) {
  const names = ["amount_major", "currency_code", "merchant", "category", "spent_at", "note", "home_currency_code"];
  const defaults = ["18.50", "CNY", "茶馆", "餐饮", "2026-10-08T12:00", "", "CNY"];
  const elements = Object.fromEntries(names.map((n, i) => [n, {
    name: n, value: defaults[i], tagName: n === "currency_code" ? "SELECT" : "INPUT",
    type: "text", disabled: false, readOnly: false, addEventListener() {},
  }]));
  elements.client_ref = { name: "client_ref", value: refA, tagName: "INPUT" };
  elements.category_choice = { name: "category_choice", value: "", tagName: "INPUT", disabled: false, readOnly: false, addEventListener() {} };
  elements.category_manual = { name: "category_manual", value: "", tagName: "INPUT", disabled: false, readOnly: false, addEventListener() {} };
  elements.category_initial = { name: "category_initial", value: "餐饮", tagName: "INPUT", disabled: false, readOnly: false, addEventListener() {} };
  elements.category_one_off = { name: "category_one_off", value: "1", tagName: "INPUT", type: "checkbox", checked: false, disabled: false, readOnly: false, addEventListener() {} };
  elements.category_one_off_present = { name: "category_one_off_present", value: "1", tagName: "INPUT", disabled: false, readOnly: false, addEventListener() {} };
  if (withTimeFields) {
    elements.time_precision = { name: "time_precision", value: "date_only", tagName: "SELECT" };
    elements.calendar_revision = { name: "calendar_revision", value: "1", tagName: "INPUT" };
    elements.user_local_date = { name: "user_local_date", value: "2026-11-27", tagName: "INPUT" };
    elements.source_timezone = { name: "source_timezone", value: "UTC", tagName: "INPUT" };
    const offsetChildren = [];
    elements.source_utc_offset_seconds = {
      name: "source_utc_offset_seconds", value: "0", tagName: "SELECT", children: offsetChildren,
      replaceChildren: () => { offsetChildren.length = 0; },
      appendChild: opt => { offsetChildren.push(opt); },
    };
    elements.accounting_date = { name: "accounting_date", value: "2026-11-27", tagName: "INPUT" };
  }
  return elements;
}

function createManualNodes(elements, scope) {
  const fields = { disabled: false };
  const submit = { disabled: false };
  const continueBtn = { tagName: "BUTTON", hidden: false, disabled: false };
  const status = { textContent: "", hidden: false };
  const savedText = { textContent: "" };
  const savedLink = { hidden: true, href: "" };
  const savedBanner = { hidden: true, querySelector: sel => sel.includes("text") ? savedText : savedLink };
  const errorBox = { hidden: true, textContent: "" };
  const result = { hidden: true, href: "" };
  const summary = { textContent: "" };
  const options = { open: false, dataset: { startExpanded: "false" }, querySelector: () => summary, contains: () => false };
  const actions = { hidden: true };
  const shelf = { hidden: true, querySelector: sel => sel.includes("list") ? { replaceChildren() {}, appendChild() {} } : { textContent: "" } };
  const recentBox = {
    hidden: true, children: [],
    get childElementCount() { return this.children.length; },
    replaceChildren() { this.children.length = 0; },
    appendChild(node) { this.children.push(node); },
  };
  const hasTimeFields = Boolean(elements.time_precision);
  const timeZoneSummary = hasTimeFields
    ? { textContent: "发生地区与账务归属" + (elements.source_timezone?.value ? " · " + elements.source_timezone.value : "") }
    : null;
  const timeDisclosure = hasTimeFields ? { open: false } : null;
  const dateSummary = { textContent: "" };
  const selectorMap = [
    ["[data-manual-legacy-time]", null],
    ["[data-manual-modern-time-template]", null],
    ["[data-manual-time] .product-disclosure > summary", timeZoneSummary],
    ["[data-manual-time] .product-disclosure", timeDisclosure],
    ["[data-manual-date-value]", dateSummary],
    ["manual-original", null], ["edit-fields", fields], ["manual-next-entry", continueBtn],
    ["submit", submit], ["status", status], ["result", result],
    ["funding-editor", null], ["recent-merchants", recentBox], ["category-one-off", null],
  ];
  const formListeners = {}, buckets = {};
  const form = {
    action: "https://ticketbox.test/web/expenses/new",
    dataset: { manualDraftScope: JSON.stringify(scope), manualDraftResult: "" },
    elements: { namedItem: n => elements[n] || null },
    appendChild: node => { if (node && node.name) elements[node.name] = node; },
    listeners: formListeners,
    addEventListener: (ev, fn) => {
      (buckets[ev] ||= []).push(fn);
      formListeners[ev] = arg => buckets[ev].forEach(f => f(arg));
    },
    dispatchEvent: ev => { if (formListeners[ev.type]) formListeners[ev.type](ev); },
    checkValidity: () => true,
    reportValidity: () => true,
    querySelectorAll: sel => (sel === ".manual-expense-options" ? [options] : []),
    querySelector: sel => {
      const hit = selectorMap.find(([key]) => sel.includes(key));
      return hit ? hit[1] : options;
    },
  };
  return {
    form, fields, submit, actions, shelf, status, savedBanner, errorBox, continueBtn, recentBox,
    timeZoneSummary, timeDisclosure, dateSummary,
  };
}

class FakeManualDOMParser {
  parseFromString(html) {
    return {
      querySelector: sel => {
        if (sel === "[data-manual-draft-ack]" && html.includes("data-manual-draft-ack")) {
          const m = html.match(/data-manual-draft-ack='([^']+)'/);
          return { getAttribute: () => (m ? m[1] : null) };
        }
        if (sel === "[data-manual-receipt-check]" && html.includes("data-manual-receipt-check")) {
          const m = html.match(/data-manual-receipt-check='([^']+)'/);
          return { getAttribute: () => (m ? m[1] : null) };
        }
        if (sel === ".money-value" && html.includes("money-value")) {
          const m = html.match(/class="money-value">([^<]+)</);
          return m ? { textContent: m[1] } : null;
        }
        if (sel === "[data-manual-result-surface]" && html.includes("data-manual-result-surface")) {
          const surfMatch = html.match(/<section[^>]*data-manual-result-surface[^>]*>([\s\S]*?)<\/section>/);
          const innerHtml = surfMatch ? surfMatch[1] : "";
          return {
            querySelector: innerSel => {
              if (innerSel === "[data-manual-result-detail]") {
                const dm = innerHtml.match(/data-manual-result-detail[^>]*href="([^"]+)"/);
                return dm ? { getAttribute: () => dm[1] } : null;
              }
              return null;
            },
          };
        }
        return null;
      },
    };
  }
}

function makeManualHarness(opts) {
  const scope = { datasetId: "ds", clientGeneration: "g1", accountId: "acc", ledgerId: "ldg", deviceId: "dev" };
  const refA = "a".repeat(32);
  const refB = "b".repeat(32);
  const entries = new Map();
  const state = {
    allowThrow: false, throwOnPersist: Boolean(opts.throwOnPersist), fetchCalls: 0,
    resolveBody: null, resolveContinue: null, formDataCurrencyDisabled: null,
  };
  const elements = createManualElements(refA, Boolean(opts.withTimeFields));
  const nodes = createManualNodes(elements, scope);
  const hash = opts.switchBeforeBody || opts.legacyOmittedDraft ? "#manual-" + refA : "";
  const winListeners = {};
  const document = {
    querySelector: sel => (
      sel.includes("scope") ? nodes.form : sel.includes("actions") ? nodes.actions :
      sel.includes("saved-banner") ? nodes.savedBanner : sel.includes("manual-error") ? nodes.errorBox : nodes.shelf
    ),
    createElement: () => {
      const node = { textContent: "", dataset: {}, append() {}, setAttribute() {} };
      node.closest = sel => (sel === "[data-recent-merchant]" && node.dataset.recentMerchant !== undefined ? node : null);
      return node;
    },
  };
  const window = {
    localStorage: createStorage(entries, state),
    DOMParser: FakeManualDOMParser,
    FormData: class {
      constructor() { state.formDataCurrencyDisabled = elements.currency_code.disabled; }
      set() {}
    },
    crypto: { randomUUID: () => "f".repeat(8) + "-1111-4111-8111-" + "e".repeat(12) },
    location: { href: "https://ticketbox.test/web/expenses/new" + hash, hash },
    history: { replaceState() {} },
    listeners: winListeners,
    addEventListener: (ev, fn) => { winListeners[ev] = fn; },
    setTimeout: fn => fn(),
    navigator: opts.noWebLocks ? {} : {
      locks: {
        request: (_k, optsOrCb, maybeCb) => Promise.resolve().then(() => (typeof optsOrCb === "function" ? optsOrCb : maybeCb)({})),
      },
    },
    fetch: async url => {
      state.fetchCalls += 1;
      if (String(url).includes("/result")) {
        return { ok: true, text: () => new Promise(r => { state.resolveBody = r; }) };
      }
      if (state.customContinueResponse) {
        return state.customContinueResponse();
      }
      if (opts.holdContinueFetch) {
        await new Promise(r => { state.resolveContinue = r; });
      }
      if (opts.deleteBeforeAck) entries.clear();
      return {
        ok: true,
        json: async () => ({
          ack: { clientRef: elements.client_ref.value, scope },
          next_client_ref: refB, saved_summary: "18.50 CNY · 茶馆", detail_href: "/web/expenses/1/edit",
          spent_at: "2026-11-28T00:30:00", user_local_date: "2026-11-28",
          time_form: opts.timeFormPayload || undefined,
          funding_accounts: [], recent_merchants: [],
        }),
      };
    },
  };
  vm.runInNewContext(draftsSrc, { window });
  if (opts.switchBeforeBody) {
    window.TicketboxManualDrafts.save(scope, refA, "submitted", {
      amount_major: "18.50", currency_code: "CNY", home_currency_code: "CNY",
      merchant: "茶馆", category: "餐饮", spent_at: "2026-10-08T12:00", note: "",
    });
  } else if (opts.legacyOmittedDraft) {
    window.TicketboxManualDrafts.save(scope, refA, "editing", {
      amount_major: "18.50", currency_code: "CNY", home_currency_code: "CNY",
      merchant: "旧草稿茶馆", category: "餐饮", spent_at: "2026-10-08T12:00", note: "",
    });
  }
  if (opts.seedRecentChip) {
    nodes.recentBox.children.push({ dataset: { recentMerchant: "茶馆", recentCategory: "餐饮" } });
  }
  if (!opts.skipAutoMount) {
    vm.runInNewContext(manualSrc, { window, document, URL, CustomEvent: class { constructor(t) { this.type = t; } } });
  }
  return { window, scope, refA, refB, elements, ...nodes, state };
}

class FakeDrawerDOMParser {
  parseFromString(html) {
    return {
      querySelector: sel => {
        if (sel === "[data-expense-confirmation]" && html.includes("data-expense-confirmation")) {
          return { querySelector: s => ({ textContent: s === ".money-value" ? "12.00" : "已确认" }) };
        }
        if (sel === "[data-confirmation-next-link]" && html.includes("data-confirmation-next-link")) {
          const m = html.match(/href="([^"]+)"/);
          return { getAttribute: k => (k === "href" && m ? m[1] : null) };
        }
        return sel === "[data-drawer-form]" && html.includes("data-drawer-form") ? {} : null;
      },
    };
  }
}

function makeDrawerRows(liveRows, check43, hiddenSnap43, withOutOfBatchRow99, omitRow43 = false) {
  let row42Click = null;
  const row42Link = {
    dataset: { expenseId: "42" },
    getAttribute: k => (k === "data-fragment-url" ? "/web/expenses/42/edit?fragment=1" : "/web/expenses/42/edit"),
    setAttribute() {}, addEventListener: (ev, fn) => { if (ev === "click") row42Click = fn; }, closest: () => row42,
    triggerClick: () => row42Click && row42Click({ target: { tagName: "SPAN" }, preventDefault() {} }),
  };
  const row99Link = {
    dataset: { expenseId: "99" },
    getAttribute: k => (k === "data-fragment-url" ? "/web/expenses/99/edit?fragment=1" : "/web/expenses/99/edit"),
    setAttribute() {}, addEventListener() {}, closest: () => row99,
  };
  const row43Link = {
    dataset: { expenseId: "43" },
    getAttribute: k => (k === "data-fragment-url" ? "/web/expenses/43/edit?fragment=1" : "/web/expenses/43/edit"),
    setAttribute() {}, addEventListener() {}, closest: () => row43,
  };
  const row42 = {
    dataset: { expenseId: "42" }, getAttribute: () => "42", classList: { remove() {}, add() {} },
    querySelector: () => row42Link, querySelectorAll: () => [],
    remove() { liveRows.splice(liveRows.indexOf(row42), 1); },
  };
  const row99 = {
    dataset: { expenseId: "99" }, getAttribute: () => "99", classList: { remove() {}, add() {} },
    querySelector: () => row99Link, querySelectorAll: () => [],
    remove() { liveRows.splice(liveRows.indexOf(row99), 1); },
  };
  const row43 = {
    dataset: { expenseId: "43" }, getAttribute: () => "43", classList: { remove() {}, add() {} },
    querySelector: sel => (sel === ".row-check" ? check43 : row43Link),
    querySelectorAll: () => [hiddenSnap43],
    remove() { liveRows.splice(liveRows.indexOf(row43), 1); },
  };
  if (omitRow43) liveRows.push(row42, row99);
  else if (withOutOfBatchRow99) liveRows.push(row42, row99, row43);
  else liveRows.push(row42, row43);
  return { row42Link, row99Link, row43Link };
}

function makeDrawerHarness(withOutOfBatchRow99 = false, failRow42Fetch = false, omitRow43 = false) {
  const state = { assignedHref: null, bulkArg: null, onAccepted: null, acceptedFn: null, version: "4", html: "", positionText: "" };
  const fragmentFetches = [];
  const prepended = [];
  const check43 = { value: "43:4", attrs: {}, setAttribute(k, v) { this.attrs[k] = v; } };
  const hiddenSnap43 = { value: "43:4" };
  const liveRows = [];
  const { row42Link, row99Link, row43Link } = makeDrawerRows(liveRows, check43, hiddenSnap43, withOutOfBatchRow99, omitRow43);
  const posNode = { get textContent() { return state.positionText; }, set textContent(v) { state.positionText = v; } };
  const drawerForm = {
    dataset: {}, getAttribute: () => null, setAttribute() {}, addEventListener() {},
    querySelector: () => ({ value: state.version }),
  };
  const drawer = {
    inert: false,
    get innerHTML() { return state.html; },
    set innerHTML(v) {
      state.html = v;
      const m = String(v).match(/value="(\d+)"/);
      if (m) state.version = m[1];
      prepended.length = 0;
    },
    prepend(n) { prepended.push(n); }, replaceChildren() {},
    classList: { contains: () => true, add() {}, remove() {} },
    setAttribute() {}, closest: () => null, focus() {},
    querySelector: sel => (
      sel.includes("expected_row_version") ? { value: state.version } :
      sel === "[data-drawer-form]" && state.html.includes("data-drawer-form") ? drawerForm : null
    ),
    querySelectorAll: sel => (sel === "[data-review-position]" ? [posNode] : []),
  };
  const document = {
    activeElement: null, body: {}, contains: () => false,
    getElementById: id => (id === "drawer" ? drawer : { classList: { add() {}, remove() {} }, addEventListener() {} }),
    querySelector: () => null,
    querySelectorAll: sel => (sel.includes("detail") ? liveRows.map(r => r.querySelector("a")) : [...liveRows]),
    addEventListener() {},
    createElement: () => ({ className: "", textContent: "", href: "", setAttribute() {}, append() {} }),
  };
  const window = {
    DOMParser: FakeDrawerDOMParser,
    TicketboxWeb: { bindReviewFields() {}, initCategoryChoices() {}, initRecognizedEvents() {}, refreshBulkBar: a => { state.bulkArg = a; } },
    TicketboxExpenseReview: { mount: (_f, o) => { state.onAccepted = o.onAccepted; return { dispose() {}, hasUnretainedInput: () => false }; }, refreshShelf() {} },
    matchMedia: () => ({ matches: true, addEventListener() {} }),
    location: { pathname: "/web/pending", search: "", hash: "", href: "https://ticketbox.test/web/pending", assign: u => { state.assignedHref = u; } },
    history: { state: {}, replaceState() {} }, addEventListener() {}, clearTimeout() {},
    fetch: async url => {
      const u = String(url);
      fragmentFetches.push(u);
      if (u.includes("/42/edit")) {
        if (failRow42Fetch) return { ok: false, redirected: false, text: async () => "" };
        return { ok: true, redirected: false, text: async () => '<form data-drawer-form><input name="expected_row_version" value="4"></form>' };
      }
      if (u.includes("/43/edit")) return { ok: true, redirected: false, text: async () => '<form data-drawer-form><input name="expected_row_version" value="9"></form>' };
      if (u.includes("/99/edit")) return { ok: true, redirected: false, text: async () => '<form data-drawer-form><input name="expected_row_version" value="5"></form>' };
      return state.acceptedFn(u);
    },
  };
  vm.runInNewContext(drawerSrc, { window, document, URL, fetch: window.fetch, DOMParser: window.DOMParser });
  window.TicketboxWeb.initDrawer();
  return { window, state, row42Link, row99Link, row43Link, check43, hiddenSnap43, prepended, fragmentFetches };
}

(async function main() {
  const flush = async () => { for (let i = 0; i < 16; i++) await Promise.resolve(); };

  const hQuota = makeManualHarness({ throwOnPersist: true });
  await flush();
  hQuota.state.allowThrow = true;
  hQuota.form.listeners.submit({ submitter: hQuota.continueBtn, preventDefault() {} });
  await flush();
  assert.equal(hQuota.state.fetchCalls, 0);
  assert.ok(hQuota.status.textContent.includes("草稿尚未保留"));

  const hUnack = makeManualHarness({ deleteBeforeAck: true });
  await flush();
  const initialRef = hUnack.elements.client_ref.value;
  hUnack.form.listeners.submit({ submitter: hUnack.continueBtn, preventDefault() {} });
  await flush();
  assert.equal(hUnack.savedBanner.hidden, true);
  assert.equal(hUnack.elements.client_ref.value, initialRef);

  const hRace = makeManualHarness({ switchBeforeBody: true });
  await flush();
  hRace.window.TicketboxManualDrafts.save(hRace.scope, hRace.refB, "editing", {
    amount_major: "99.00", currency_code: "CNY", home_currency_code: "CNY",
    merchant: "新草稿正在输入", category: "餐饮", spent_at: "2026-10-08T12:00", note: "",
  });
  hRace.window.location.hash = "#manual-" + hRace.refB;
  hRace.window.listeners.hashchange();
  await flush();
  assert.equal(hRace.elements.client_ref.value, hRace.refB);
  hRace.state.resolveBody(`<div data-manual-draft-ack='${JSON.stringify({ clientRef: hRace.refA, scope: hRace.scope })}'></div>`);
  await flush();
  assert.equal(hRace.elements.client_ref.value, hRace.refB);
  assert.equal(hRace.elements.merchant.value, "新草稿正在输入");

  const dLogin = makeDrawerHarness();
  dLogin.window.TicketboxWeb.drawerApi.open(dLogin.row42Link);
  await flush();
  dLogin.state.acceptedFn = async () => ({ ok: true, redirected: false, text: async () => "<html><body>确认本机身份</body></html>" });
  await dLogin.state.onAccepted({ next: new URL("https://ticketbox.test/web/expenses/42/confirmation/k1"), values: { command_action: "confirm" } });
  assert.equal(dLogin.state.assignedHref, "https://ticketbox.test/web/expenses/42/confirmation/k1");
  assert.equal(dLogin.prepended.length, 0);

  const dAdvance = makeDrawerHarness();
  dAdvance.window.TicketboxWeb.drawerApi.open(dAdvance.row42Link);
  await flush();
  assert.equal(dAdvance.fragmentFetches.filter(u => u.includes("/43/edit")).length, 1);
  dAdvance.state.acceptedFn = async () => ({
    ok: true, redirected: false,
    text: async () => '<section data-expense-confirmation><a href="/web/expenses/43/edit" data-confirmation-next-link>继续核对下一张</a></section>',
  });
  await dAdvance.state.onAccepted({ next: new URL("https://ticketbox.test/web/expenses/42/confirmation/k2"), values: { command_action: "confirm" } });
  assert.equal(dAdvance.fragmentFetches.filter(u => u.includes("/43/edit")).length, 1);
  assert.equal(dAdvance.check43.value, "43:9");
  assert.equal(dAdvance.hiddenSnap43.value, "43:9");
  assert.deepEqual({ ...dAdvance.state.bulkArg }, { id: "43", rowVersion: "9" });

  const hTz = makeManualHarness({
    withTimeFields: true,
    timeFormPayload: {
      wall_time: "2026-11-28T00:30:00",
      time_precision: "instant",
      calendar_revision: "2",
      user_local_date: "2026-11-28",
      source_timezone: "Asia/Shanghai",
      source_utc_offset_seconds: "28800",
      accounting_date: "",
      offset_options: [],
      wall_input_type: "datetime-local",
    },
  });
  await flush();
  hTz.elements.category_choice.value = "manual";
  hTz.form.listeners.submit({ submitter: hTz.continueBtn, preventDefault() {} });
  await flush();
  assert.equal(hTz.elements.client_ref.value, hTz.refB);
  assert.equal(hTz.elements.category_choice.value, "");
  assert.equal(hTz.elements.spent_at.value, "2026-11-28T00:30:00");
  assert.equal(hTz.elements.spent_at.type, "datetime-local");
  assert.equal(hTz.elements.time_precision.value, "instant");
  assert.equal(hTz.elements.calendar_revision.value, "2");
  assert.equal(hTz.elements.user_local_date.value, "2026-11-28");
  assert.equal(hTz.elements.source_timezone.value, "Asia/Shanghai");
  assert.equal(hTz.elements.source_utc_offset_seconds.value, "28800");
  assert.equal(hTz.elements.accounting_date.value, "");

  const hLegacyTz = makeManualHarness({
    withTimeFields: true,
    legacyOmittedDraft: true,
    timeFormPayload: {
      wall_time: "2026-11-28T00:30:00",
      time_precision: "instant",
      calendar_revision: "3",
      user_local_date: "2026-11-28",
      source_timezone: "UTC",
      source_utc_offset_seconds: "0",
      accounting_date: "",
      offset_options: [],
      wall_input_type: "datetime-local",
    },
  });
  await flush();
  assert.equal(hLegacyTz.elements.source_timezone.disabled, true);
  hLegacyTz.form.listeners.submit({ submitter: hLegacyTz.continueBtn, preventDefault() {} });
  await flush();
  assert.equal(hLegacyTz.elements.client_ref.value, hLegacyTz.refB);
  assert.equal(hLegacyTz.elements.source_timezone.disabled, false);
  assert.equal(hLegacyTz.elements.source_timezone.value, "UTC");
  assert.equal(hLegacyTz.elements.source_utc_offset_seconds.value, "0");
  assert.equal(hLegacyTz.elements.calendar_revision.value, "3");
  assert.equal(hLegacyTz.elements.time_precision.value, "instant");

  const dBatch = makeDrawerHarness(true);
  dBatch.window.TicketboxWeb.drawerApi.openBatch(dBatch.row42Link, ["42", "43"]);
  await flush();
  dBatch.row42Link.triggerClick();
  await flush();
  assert.equal(dBatch.state.positionText, "第 1 / 2 张");
  assert.ok(dBatch.fragmentFetches[0].includes("return_batch_ids=42%2C43"));
  dBatch.state.acceptedFn = async () => ({
    ok: true, redirected: false,
    text: async () => '<section data-expense-confirmation><a href="/web/expenses/43/edit?return_batch_ids=42,43" data-confirmation-next-link>继续核对下一张</a></section>',
  });
  await dBatch.state.onAccepted({ next: new URL("https://ticketbox.test/web/expenses/42/confirmation/kb1"), values: { command_action: "confirm" } });
  assert.equal(dBatch.window.TicketboxWeb.drawerApi.currentRow(), dBatch.row43Link);
  assert.equal(dBatch.state.positionText, "第 2 / 2 张");
  assert.equal(dBatch.fragmentFetches.filter(u => u.includes("/99/edit")).length, 0);
  dBatch.state.acceptedFn = async () => ({ ok: true, redirected: false, text: async () => "<section data-expense-confirmation></section>" });
  await dBatch.state.onAccepted({ next: new URL("https://ticketbox.test/web/expenses/43/confirmation/kb2"), values: { command_action: "confirm" } });
  assert.equal(dBatch.window.TicketboxWeb.drawerApi.currentRow(), null);
  assert.equal(dBatch.fragmentFetches.filter(u => u.includes("/99/edit")).length, 0);

  const dOrder = makeDrawerHarness(true);
  dOrder.window.TicketboxWeb.drawerApi.openBatch(dOrder.row42Link, ["42", "43", "99"]);
  await flush();
  dOrder.state.acceptedFn = async () => ({
    ok: true, redirected: false,
    text: async () => '<section data-expense-confirmation><a href="/web/expenses/43/edit?return_batch_ids=42,43,99" data-confirmation-next-link>继续核对下一张</a></section>',
  });
  await dOrder.state.onAccepted({ next: new URL("https://ticketbox.test/web/expenses/42/confirmation/ko1"), values: { command_action: "confirm" } });
  assert.equal(dOrder.window.TicketboxWeb.drawerApi.currentRow(), dOrder.row43Link);
  assert.equal(dOrder.state.positionText, "第 2 / 3 张");

  const dPartial = makeDrawerHarness(true, false, true);
  dPartial.window.TicketboxWeb.drawerApi.openBatch(dPartial.row42Link, ["42", "43"]);
  await flush();
  let partialAcceptedUrl = "";
  dPartial.state.acceptedFn = async u => {
    partialAcceptedUrl = u;
    return { ok: true, redirected: false, text: async () => '<section data-expense-confirmation><a data-confirmation-next-link href="/web/expenses/43/edit?return_batch_ids=42,43">继续核对下一张</a></section>' };
  };
  await dPartial.state.onAccepted({ next: new URL("https://ticketbox.test/web/expenses/42/confirmation/kp1"), values: { command_action: "confirm" } });
  assert.ok(partialAcceptedUrl.includes("return_batch_ids=42%2C43"));
  assert.ok(dPartial.state.html.includes("data-confirmation-next-link"));

  const dPartialThree = makeDrawerHarness(true, false, true);
  dPartialThree.window.TicketboxWeb.drawerApi.openBatch(dPartialThree.row42Link, ["42", "43", "99"]);
  await flush();
  dPartialThree.state.acceptedFn = async () => ({
    ok: true, redirected: false,
    text: async () => '<section data-expense-confirmation><a data-confirmation-next-link href="/web/expenses/43/edit?return_batch_ids=42,43,99">继续核对下一张</a></section>',
  });
  await dPartialThree.state.onAccepted({ next: new URL("https://ticketbox.test/web/expenses/42/confirmation/kp3"), values: { command_action: "confirm" } });
  assert.equal(dPartialThree.window.TicketboxWeb.drawerApi.currentRow(), null);
  assert.equal(dPartialThree.state.positionText, "第 1 / 3 张");
  assert.ok(dPartialThree.state.html.includes("/web/expenses/43/edit?return_batch_ids=42,43,99"));

  const dFallback = makeDrawerHarness(true, true);
  dFallback.window.TicketboxWeb.drawerApi.openBatch(dFallback.row42Link, ["42", "43"]);
  await flush();
  assert.ok(String(dFallback.window.location.href).includes("return_batch_ids=42%2C43"));

  const hSelectLock = makeManualHarness({ holdContinueFetch: true, withTimeFields: true });
  await flush();
  hSelectLock.form.listeners.submit({ submitter: hSelectLock.continueBtn, preventDefault() {} });
  await flush();
  assert.equal(hSelectLock.state.formDataCurrencyDisabled, false);
  assert.equal(hSelectLock.elements.currency_code.disabled, true);
  assert.equal(hSelectLock.elements.source_utc_offset_seconds.disabled, true);
  hSelectLock.state.resolveContinue();
  await flush();
  assert.equal(hSelectLock.elements.currency_code.disabled, false);

  function makeDomNode(tag) {
    const node = {
      tagName: tag.toUpperCase(), children: [], parent: null, dataset: {}, listeners: {}, options: [],
      value: "", type: "", checked: false, disabled: false, readOnly: false, textContent: "",
      add(opt) { this.options.push(opt); },
      append(...items) {
        for (const item of items.filter(x => typeof x === "object" && x)) {
          item.parent = this;
          this.children.push(item);
        }
      },
      remove() {
        if (this.parent) this.parent.children = this.parent.children.filter(c => c !== this);
      },
      replaceChildren() { this.children.length = 0; },
      addEventListener(ev, fn) { this.listeners[ev] = fn; },
      dispatchEvent(ev) { if (this.listeners[ev.type]) this.listeners[ev.type](ev); },
      closest: () => null,
      get childElementCount() { return this.children.length; },
      querySelector(sel) { return this.querySelectorAll(sel)[0] || null; },
      querySelectorAll(sel) {
        const out = [];
        const match = n => (
          (sel === '[data-funding-amount-key="expense_amount"]' && n.dataset?.fundingAmountKey === "expense_amount") ||
          (sel === '[data-funding-amount-key="account_amount"]' && n.dataset?.fundingAmountKey === "account_amount") ||
          (sel === "[data-funding-confirm-legacy]" && Boolean(n.dataset?.fundingConfirmLegacy)) ||
          (sel === "select" && n.tagName === "SELECT") ||
          (sel === "button" && n.tagName === "BUTTON") ||
          (sel === "input, select, button" && ["INPUT", "SELECT", "BUTTON"].includes(n.tagName))
        );
        const walk = cur => {
          for (const ch of cur.children || []) {
            if (match(ch)) out.push(ch);
            walk(ch);
          }
        };
        walk(this);
        return out;
      },
    };
    return node;
  }

  const rawInput = makeDomNode("input"); rawInput.value = "[]";
  const amountInput = makeDomNode("input"); amountInput.value = "12.00";
  const currencySelect = makeDomNode("select"); currencySelect.value = "CNY";
  const holder = makeDomNode("div");
  const addBtn = makeDomNode("button");
  const editor = makeDomNode("div");
  editor.dataset.accounts = JSON.stringify([
    { public_id: "acc_cny", name: "人民币卡甲", currency_code: "CNY", row_version: 1, credit_kind: null },
    { public_id: "acc_cny_b", name: "人民币卡乙", currency_code: "CNY", row_version: 3, credit_kind: null },
    { public_id: "acc_usd", name: "美元卡", currency_code: "USD", row_version: 2, credit_kind: null },
  ]);
  editor.querySelector = sel => (sel === "[data-funding-rows]" ? holder : sel === "[data-funding-add]" ? addBtn : null);
  const fForm = makeDomNode("form");
  fForm.dataset = {};
  fForm.elements = {
    namedItem: k => ({ funding_json: rawInput, amount_major: amountInput, currency_code: currencySelect }[k] || null),
  };
  const fFormListeners = {};
  fForm.addEventListener = (ev, fn) => { fFormListeners[ev] = fn; };
  fForm.dispatchEvent = ev => { if (fFormListeners[ev.type]) fFormListeners[ev.type](ev); };
  editor.closest = () => fForm;
  const fDoc = {
    querySelectorAll: sel => (sel === "[data-funding-editor]" ? [editor] : []),
    createElement: tag => makeDomNode(tag),
    createTextNode: text => ({ text }),
  };
  vm.runInNewContext(fundingSrc, {
    window: {}, document: fDoc, Event: class { constructor(t) { this.type = t; } },
    Option: class { constructor(t, v) { this.text = t; this.value = v; } },
    crypto: { randomUUID: () => "cid-1" },
  });
  addBtn.onclick();
  const picker1 = holder.querySelector("select");
  picker1.value = "acc_cny";
  picker1.listeners.change();
  assert.equal(JSON.parse(rawInput.value)[0].account_amount, "12.00");
  currencySelect.value = "USD";
  currencySelect.listeners.change();
  const switchedCross = JSON.parse(rawInput.value)[0];
  assert.equal(switchedCross.expense_currency, "USD");
  assert.equal(switchedCross.account_currency, "CNY");
  assert.equal(switchedCross.expense_amount, "12.00");
  assert.equal(switchedCross.account_amount, "");
  assert.equal(holder.querySelector('[data-funding-amount-key="account_amount"]').value, "");
  currencySelect.value = "CNY";
  currencySelect.listeners.change();
  assert.equal(JSON.parse(rawInput.value)[0].account_amount, "12.00");
  const picker2 = holder.querySelector("select");
  picker2.value = "acc_usd";
  picker2.listeners.change();
  const switchedAccount = JSON.parse(rawInput.value)[0];
  assert.equal(switchedAccount.expense_currency, "CNY");
  assert.equal(switchedAccount.account_currency, "USD");
  assert.equal(switchedAccount.account_amount, "");

  // Multi-row split -> switch currency -> remove second row -> swap CNY card A -> CNY card B
  const pickerReset = holder.querySelector("select");
  pickerReset.value = "acc_cny";
  pickerReset.listeners.change();
  assert.equal(JSON.parse(rawInput.value)[0].account_amount, "12.00");
  addBtn.onclick();
  assert.equal(JSON.parse(rawInput.value).length, 2);
  currencySelect.value = "USD";
  currencySelect.listeners.change();
  assert.equal(JSON.parse(rawInput.value)[0].expense_currency, "USD");
  assert.equal(JSON.parse(rawInput.value)[0].account_amount, "");
  const removeBtns = holder.querySelectorAll("button");
  removeBtns[removeBtns.length - 1].onclick();
  assert.equal(JSON.parse(rawInput.value).length, 1);
  const pickerSwap = holder.querySelector("select");
  pickerSwap.value = "acc_cny_b";
  pickerSwap.listeners.change();
  const afterSplitCollapse = JSON.parse(rawInput.value)[0];
  assert.equal(afterSplitCollapse.expense_currency, "USD");
  assert.equal(afterSplitCollapse.account_currency, "CNY");
  assert.equal(afterSplitCollapse.account_public_id, "acc_cny_b");
  assert.equal(afterSplitCollapse.account_amount, "");

  // Legacy baseline editing draft (no account_amount_explicit) clears unverified cross-currency debit on restore,
  // while submitted commands preserve their original payload and explicit Candidate inputs stay retained.
  const legacyBaselineJson = JSON.stringify([{
    component_id: "legacy-1", account_public_id: "acc_cny_b", account_row_version: 3,
    account_currency: "CNY", account_name: "人民币卡乙", expense_currency: "USD",
    expense_amount: "12.00", account_amount: "12.00",
  }]);
  fForm.dataset.manualDraftPhase = "submitted";
  rawInput.value = legacyBaselineJson;
  fForm.dispatchEvent({ type: "ticketbox:manual-restored" });
  assert.equal(rawInput.value, legacyBaselineJson);

  fForm.dataset.manualDraftPhase = "editing";
  fForm.dispatchEvent({ type: "ticketbox:manual-restored" });
  assert.equal(JSON.parse(rawInput.value)[0].account_amount, "");
  assert.equal(holder.querySelector('[data-funding-amount-key="account_amount"]').value, "");

  const crossInput = holder.querySelector('[data-funding-amount-key="account_amount"]');
  crossInput.value = "86.40";
  crossInput.listeners.input();
  const explicitSavedJson = rawInput.value;
  assert.equal(JSON.parse(explicitSavedJson)[0].account_amount_explicit, true);
  rawInput.value = "[]";
  fForm.dispatchEvent({ type: "ticketbox:manual-restored" });
  rawInput.value = explicitSavedJson;
  fForm.dispatchEvent({ type: "ticketbox:manual-restored" });
  assert.equal(JSON.parse(rawInput.value)[0].account_amount, "86.40");
  assert.equal(holder.querySelector('[data-funding-amount-key="account_amount"]').value, "86.40");

  // Full integrated 3-script (manual-drafts + manual-entry + expense-funding) single mount
  const hInt = makeManualHarness({ skipAutoMount: true });
  const intHolder = makeDomNode("div");
  const intAdd = makeDomNode("button");
  const intEditor = makeDomNode("div");
  intEditor.dataset.accounts = editor.dataset.accounts;
  intEditor.querySelector = sel => (sel === "[data-funding-rows]" ? intHolder : sel === "[data-funding-add]" ? intAdd : null);
  intEditor.closest = () => hInt.form;
  hInt.elements.funding_json = {
    name: "funding_json", value: "[]", tagName: "INPUT", type: "hidden", disabled: false, readOnly: false,
    dispatchEvent() {},
    closest: sel => (sel === "fieldset:disabled" && hInt.fields.disabled ? hInt.fields : null),
  };
  vm.runInNewContext(manualSrc, {
    window: hInt.window,
    document: {
      querySelector: sel => (
        sel.includes("scope") ? hInt.form : sel.includes("actions") ? hInt.actions :
        sel.includes("saved-banner") ? hInt.savedBanner : sel.includes("manual-error") ? hInt.errorBox : hInt.shelf
      ),
      createElement: tag => makeDomNode(tag),
    },
    URL,
    CustomEvent: class { constructor(t) { this.type = t; } },
  });
  vm.runInNewContext(fundingSrc, {
    window: hInt.window,
    document: { querySelectorAll: sel => (sel === "[data-funding-editor]" ? [intEditor] : []), createElement: tag => makeDomNode(tag), createTextNode: text => ({ text }) },
    Event: class { constructor(t) { this.type = t; } },
    Option: class { constructor(t, v) { this.text = t; this.value = v; } },
    crypto: { randomUUID: () => "cid-int" },
  });
  await flush();

  const refLegacyEdit = "c".repeat(32);
  hInt.window.TicketboxManualDrafts.save(hInt.scope, refLegacyEdit, "editing", {
    amount_major: "12.00", currency_code: "USD", home_currency_code: "USD",
    merchant: "跨境旧稿", category: "餐饮", spent_at: "2026-10-08T12:00", note: "",
    funding_json: legacyBaselineJson,
  });
  hInt.window.location.hash = "#manual-" + refLegacyEdit;
  hInt.window.listeners.hashchange();
  await flush();
  assert.equal(hInt.fields.disabled, false);
  assert.equal(JSON.parse(hInt.elements.funding_json.value)[0].account_amount, "");
  assert.equal(intHolder.querySelector('[data-funding-amount-key="account_amount"]').value, "");
  hInt.form.listeners.submit({ submitter: hInt.submit, preventDefault() {} });
  assert.equal(JSON.parse(hInt.window.TicketboxManualDrafts.read(refLegacyEdit).values.funding_json)[0].account_amount, "");

  const refLegacySub = "d".repeat(32);
  hInt.window.TicketboxManualDrafts.save(hInt.scope, refLegacySub, "submitted", {
    amount_major: "12.00", currency_code: "USD", home_currency_code: "USD",
    merchant: "已提交旧命令", category: "餐饮", spent_at: "2026-10-08T12:00", note: "",
    funding_json: legacyBaselineJson,
  });
  hInt.window.location.hash = "#manual-" + refLegacySub;
  hInt.window.listeners.hashchange();
  await flush();
  assert.equal(hInt.elements.funding_json.value, legacyBaselineJson);

  const refExplicitEdit = "e".repeat(32);
  hInt.window.TicketboxManualDrafts.save(hInt.scope, refExplicitEdit, "editing", {
    amount_major: "12.00", currency_code: "USD", home_currency_code: "USD",
    merchant: "显式跨币稿", category: "餐饮", spent_at: "2026-10-08T12:00", note: "",
    funding_json: explicitSavedJson,
  });
  hInt.window.location.hash = "#manual-" + refExplicitEdit;
  hInt.window.listeners.hashchange();
  await flush();
  assert.equal(JSON.parse(hInt.elements.funding_json.value)[0].account_amount, "86.40");
  assert.equal(intHolder.querySelector('[data-funding-amount-key="account_amount"]').value, "86.40");

  // R27-A1: Pre-upgrade Baseline editing draft with manually entered cross-currency account_amount="86.40"
  // (no account_amount_explicit) keeps 86.40 visible & recoverable even after editing ONLY note and reloading!
  const refBaselineManualCross = "9".repeat(32);
  const baselineManualCrossJson = JSON.stringify([{
    component_id: "legacy-manual-cross", account_public_id: "acc_cny_b", account_row_version: 3,
    account_currency: "CNY", account_name: "人民币卡乙", expense_currency: "USD",
    expense_amount: "12.00", account_amount: "86.40",
  }]);
  hInt.window.TicketboxManualDrafts.save(hInt.scope, refBaselineManualCross, "editing", {
    amount_major: "12.00", currency_code: "USD", home_currency_code: "USD",
    merchant: "基线手填跨币店", category: "餐饮", spent_at: "2026-10-08T12:00", note: "",
    funding_json: baselineManualCrossJson,
  });
  hInt.window.location.hash = "#manual-" + refBaselineManualCross;
  hInt.window.listeners.hashchange();
  await flush();
  // Unconfirmed account_amount stays "" for submission validation, while legacy_unconfirmed_account_amount keeps "86.40":
  assert.equal(JSON.parse(hInt.elements.funding_json.value)[0].account_amount, "");
  assert.equal(JSON.parse(hInt.elements.funding_json.value)[0].legacy_unconfirmed_account_amount, "86.40");
  // User edits ONLY note -> persist("editing") writes to localStorage:
  hInt.elements.note.value = "只改备注不丢失原手填扣款额";
  hInt.form.listeners.input({ target: hInt.elements.note });
  await flush();
  const persistedAfterNote = JSON.parse(hInt.window.TicketboxManualDrafts.read(refBaselineManualCross).values.funding_json)[0];
  assert.equal(persistedAfterNote.account_amount, "");
  assert.equal(persistedAfterNote.legacy_unconfirmed_account_amount, "86.40");
  // Bounce away and reopen #manual-<ref> to simulate reload:
  hInt.window.location.hash = "#manual-" + refExplicitEdit;
  hInt.window.listeners.hashchange();
  await flush();
  hInt.window.location.hash = "#manual-" + refBaselineManualCross;
  hInt.window.listeners.hashchange();
  await flush();
  const reopenedInput = intHolder.querySelector('[data-funding-amount-key="account_amount"]');
  const confirmLegacyBtn = intHolder.querySelector("[data-funding-confirm-legacy]");
  assert.equal(hInt.elements.note.value, "只改备注不丢失原手填扣款额");
  assert.equal(reopenedInput.value, "");
  assert.ok(reopenedInput.placeholder.includes("86.40"));
  assert.ok(confirmLegacyBtn && confirmLegacyBtn.textContent.includes("86.40 CNY"));
  // Clicking confirm button restores "86.40" as explicit and persists to localStorage:
  confirmLegacyBtn.onclick();
  hInt.form.listeners.input({ target: hInt.elements.funding_json });
  await flush();
  assert.equal(intHolder.querySelector('[data-funding-amount-key="account_amount"]').value, "86.40");
  assert.equal(intHolder.querySelector("[data-funding-confirm-legacy]"), null);
  const confirmedStored = JSON.parse(hInt.window.TicketboxManualDrafts.read(refBaselineManualCross).values.funding_json)[0];
  assert.equal(confirmedStored.account_amount, "86.40");
  assert.equal(confirmedStored.account_amount_explicit, true);
  assert.equal(confirmedStored.legacy_unconfirmed_account_amount, undefined);

  // R28-N1: Typing a manual replacement ("90.00") immediately removes [data-funding-confirm-legacy] from DOM:
  const refReplaceCross = "7".repeat(32);
  hInt.window.TicketboxManualDrafts.save(hInt.scope, refReplaceCross, "editing", {
    amount_major: "12.00", currency_code: "USD", home_currency_code: "USD",
    merchant: "改填跨币店", category: "餐饮", spent_at: "2026-10-08T12:00", note: "",
    funding_json: baselineManualCrossJson,
  });
  hInt.window.location.hash = "#manual-" + refReplaceCross;
  hInt.window.listeners.hashchange();
  await flush();
  assert.notEqual(intHolder.querySelector("[data-funding-confirm-legacy]"), null);
  const replaceInput = intHolder.querySelector('[data-funding-amount-key="account_amount"]');
  replaceInput.value = "90.00";
  replaceInput.listeners.input();
  hInt.form.listeners.input({ target: hInt.elements.funding_json });
  await flush();
  assert.equal(intHolder.querySelector("[data-funding-confirm-legacy]"), null);
  assert.equal(JSON.parse(hInt.window.TicketboxManualDrafts.read(refReplaceCross).values.funding_json)[0].account_amount, "90.00");
  // R29-N1: Subsequently clearing "90.00" -> "" must NOT re-show the stale "原草稿已填 86.40，请确认或重填" placeholder:
  replaceInput.value = "";
  replaceInput.listeners.input();
  hInt.form.listeners.input({ target: hInt.elements.funding_json });
  await flush();
  assert.equal(replaceInput.placeholder || "", "");
  assert.equal(intHolder.querySelector("[data-funding-confirm-legacy]"), null);

  async function verifyRound11CategoryInvariants() {
    const hCat = makeManualHarness({ seedRecentChip: true });
    await flush();
    assert.equal(hCat.elements.category_one_off_present.disabled, true);
    assert.equal(hCat.elements.category_initial.disabled, true);
    assert.equal(hCat.recentBox.hidden, false);

    const hNoLocks = makeManualHarness({ noWebLocks: true, seedRecentChip: true });
    await flush();
    assert.equal(hNoLocks.recentBox.hidden, true);
    assert.equal(hNoLocks.elements.category_one_off_present.disabled, false);
    assert.equal(hNoLocks.elements.category_initial.disabled, false);
    hNoLocks.elements.category.value = "商务招待";
    hNoLocks.form.listeners.input({ isTrusted: true, target: hNoLocks.elements.category });
    hNoLocks.elements.category_one_off.checked = true;
    hNoLocks.form.listeners.input({ isTrusted: true, target: hNoLocks.elements.category_one_off });
    assert.equal(hNoLocks.elements.category_manual.value, "1");
    assert.equal(hNoLocks.elements.category_choice.value, "one_off");
    hNoLocks.elements.category_one_off.checked = false;
    hNoLocks.form.listeners.input({ isTrusted: true, target: hNoLocks.elements.category_one_off });
    assert.equal(hNoLocks.elements.category_choice.value, "manual");

    // R11-B1: manual pick -> check one_off -> 422 rejected -> uncheck one_off restores "manual"
    hCat.elements.category.value = "商务招待";
    hCat.form.listeners.input({ isTrusted: true, target: hCat.elements.category });
    assert.equal(hCat.elements.category_choice.value, "manual");
    assert.equal(hCat.elements.category_manual.value, "1");

    hCat.elements.category_one_off.checked = true;
    hCat.form.listeners.input({ isTrusted: true, target: hCat.elements.category_one_off });
    assert.equal(hCat.elements.category_choice.value, "one_off");
    assert.equal(hCat.elements.category_manual.value, "1");

    hCat.state.customContinueResponse = () => ({
      ok: false,
      json: async () => ({ error: "金额格式不正确", draft_result: "rejected" }),
    });
    hCat.form.listeners.submit({ submitter: hCat.continueBtn, preventDefault() {} });
    await flush();
    assert.equal(hCat.elements.category_choice.value, "one_off");
    assert.equal(hCat.elements.category_one_off.checked, true);

    hCat.elements.category_one_off.checked = false;
    hCat.form.listeners.input({ isTrusted: true, target: hCat.elements.category_one_off });
    assert.equal(hCat.elements.category_choice.value, "manual");

    // Also across pageshow (bfcache / draft restore) while checked as one_off
    hCat.elements.category_one_off.checked = true;
    hCat.form.listeners.input({ isTrusted: true, target: hCat.elements.category_one_off });
    hCat.window.listeners.pagehide({ persisted: true });
    hCat.window.listeners.pageshow({ persisted: true });
    await flush();
    assert.equal(hCat.elements.category_one_off.checked, true);
    hCat.elements.category_one_off.checked = false;
    hCat.form.listeners.input({ isTrusted: true, target: hCat.elements.category_one_off });
    assert.equal(hCat.elements.category_choice.value, "manual");

    // Continue to Entry #2 (carried category "商务招待"): check & 422 & uncheck keeps "" (no fabricated manual)
    hCat.state.customContinueResponse = () => ({
      ok: true,
      json: async () => ({
        ack: { clientRef: hCat.elements.client_ref.value, scope: hCat.scope },
        next_client_ref: "9".repeat(32), saved_summary: "21.00 CNY · 会所", detail_href: "/web/expenses/9/edit",
        spent_at: "2026-11-28T01:00:00", user_local_date: "2026-11-28",
        funding_accounts: [],
        recent_merchants: [{ merchant: "新会所", category: "" }, { merchant: "地铁", category: "交通" }],
      }),
    });
    hCat.form.listeners.submit({ submitter: hCat.continueBtn, preventDefault() {} });
    await flush();
    assert.equal(hCat.elements.category.value, "商务招待");
    assert.equal(hCat.elements.category_choice.value, "");
    assert.equal(hCat.elements.category_manual.value, "");

    hCat.elements.category_one_off.checked = true;
    hCat.form.listeners.input({ isTrusted: true, target: hCat.elements.category_one_off });
    hCat.state.customContinueResponse = () => ({
      ok: false,
      json: async () => ({ error: "金额格式不正确", draft_result: "rejected" }),
    });
    hCat.form.listeners.submit({ submitter: hCat.continueBtn, preventDefault() {} });
    await flush();
    hCat.elements.category_one_off.checked = false;
    hCat.form.listeners.input({ isTrusted: true, target: hCat.elements.category_one_off });
    assert.equal(hCat.elements.category_choice.value, "");

    // R11-B3: clicking recent merchant whose prior category was one_off (category === "") fills merchant without leaking category
    const [chipOneOff, chipMetro] = hCat.recentBox.children;
    hCat.form.listeners.click({ target: chipMetro });
    assert.equal(hCat.elements.merchant.value, "地铁");
    assert.equal(hCat.elements.category.value, "交通");
    assert.equal(hCat.elements.category_choice.value, "");

    hCat.form.listeners.click({ target: chipOneOff });
    assert.equal(hCat.elements.merchant.value, "新会所");
    assert.equal(hCat.elements.category.value, "其他");
    assert.equal(hCat.elements.category_choice.value, "");

    hCat.elements.category.value = "办公";
    hCat.form.listeners.input({ isTrusted: true, target: hCat.elements.category });
    hCat.form.listeners.click({ target: chipOneOff });
    assert.equal(hCat.elements.merchant.value, "新会所");
    assert.equal(hCat.elements.category.value, "办公");
    assert.equal(hCat.elements.category_choice.value, "manual");
  }

  async function verifyConflictedDraftNeverAutoDeletes() {
    const hConf = makeManualHarness({});
    await flush();
    const conflictRef = hConf.elements.client_ref.value;
    hConf.elements.amount_major.value = "22.00";
    hConf.form.listeners.input({ isTrusted: true, target: hConf.elements.amount_major });
    hConf.state.customContinueResponse = () => ({
      ok: false,
      json: async () => ({
        error: "幂等键已被另一请求使用，请勿复用。",
        error_code: "idempotency_key_reused",
        draft_result: "blocked",
      }),
    });
    hConf.form.listeners.submit({ submitter: hConf.continueBtn, preventDefault() {} });
    await flush();
    assert.equal(hConf.form.dataset.manualDraftState, "blocked");
    assert.equal(hConf.window.TicketboxManualDrafts.read(conflictRef).phase, "blocked");
    assert.equal(hConf.window.TicketboxManualDrafts.read(conflictRef).serverResult, "conflict");
    assert.equal(hConf.window.TicketboxManualDrafts.acknowledge({ scope: hConf.scope, clientRef: conflictRef }), false);

    // Reopen via pageshow while /result would return an 11.00 CNY receipt for the same client_ref:
    const callsBeforeConflictReopen = hConf.state.fetchCalls;
    hConf.window.location.hash = "#manual-" + conflictRef;
    hConf.window.listeners.pagehide({ persisted: true });
    hConf.window.listeners.pageshow({ persisted: true });
    await flush();
    assert.equal(hConf.state.fetchCalls, callsBeforeConflictReopen);
    assert.equal(hConf.form.dataset.manualDraftState, "blocked");
    assert.equal(hConf.savedBanner.hidden, true);
    assert.equal(hConf.elements.amount_major.value, "22.00");
    assert.equal(hConf.window.TicketboxManualDrafts.read(conflictRef).values.amount_major, "22.00");

    // R17-B1: Unproven or conflicted receipt check (different funding account, date, or manual->one_off)
    // MUST NEVER delete draft on either manual-entry.js OR manual-draft-ack.js.
    const refDiffAcct = "7".repeat(32);
    const acctBJson = JSON.stringify([{
      component_id: "c1", account_public_id: "acc_b", account_row_version: 1,
      account_currency: "CNY", account_name: "卡B", expense_currency: "CNY", expense_amount: "18.50", account_amount: "18.50",
    }]);
    hConf.window.TicketboxManualDrafts.save(hConf.scope, refDiffAcct, "submitted", {
      amount_major: "18.50", currency_code: "CNY", home_currency_code: "CNY",
      merchant: "茶馆", category: "餐饮", spent_at: "2026-10-08T12:00", note: "", funding_json: acctBJson,
    });
    // Landing ack with unproven check and no verification proof -> fail-closed, preserves draft!
    let handoffCalls = 0;
    const ackNode = { getAttribute: () => JSON.stringify({ scope: hConf.scope, clientRef: refDiffAcct }) };
    const unprovenNode = { getAttribute: () => JSON.stringify({ status: "unproven", verifyHref: "", checkedValues: "" }) };
    vm.runInNewContext(ackSrc, {
      window: { ...hConf.window, TicketboxManualOriginal: { handoff: async () => { handoffCalls += 1; return ""; } }, TicketboxDraftFiles: { remove: async () => {} } },
      document: {
        querySelector: sel => (sel === "[data-manual-draft-ack]" ? ackNode : sel === "[data-manual-receipt-check]" ? unprovenNode : { hidden: true }),
      },
      URL,
    });
    await flush();
    assert.equal(handoffCalls, 0);
    assert.equal(JSON.parse(hConf.window.TicketboxManualDrafts.read(refDiffAcct).values.funding_json)[0].account_public_id, "acc_b");

    // R18-B1 + R18-B3 + R19-N1: Stale /result link whose initial HTML has status="matched" for Account A
    // MUST NOT trust Account A's status when in-lock localStorage holds Account B, and MUST sync topbar label + href!
    const staleAcctAValues = JSON.stringify({
      ...hConf.window.TicketboxManualDrafts.read(refDiffAcct).values,
      funding_json: JSON.stringify([{ component_id: "c1", account_public_id: "acc_a", account_row_version: 1 }]),
    });
    const staleOrigHref = "https://ticketbox.test/web/expenses/new#manual-" + refDiffAcct;
    const staleMatchedNode = {
      getAttribute: () => JSON.stringify({
        status: "matched", checkedValues: staleAcctAValues,
        verifyHref: "https://ticketbox.test/web/expenses/new/result",
        originalHref: staleOrigHref,
        returnHref: "/web/confirmed?ledger_id=ldg",
        returnLabel: "返回流水",
      }),
    };
    const resMark = { hidden: false };
    const resHeading = { textContent: "这笔记录，已保存" };
    const resNotice = { hidden: true, textContent: "" };
    const resCaption = { hidden: true };
    let retryClickHandler = null;
    const resRetry = {
      hidden: true,
      href: "",
      addEventListener: (ev, fn) => { if (ev === "click") retryClickHandler = fn; },
    };
    const resPrimary = { href: "/web/confirmed?ledger_id=ldg", textContent: "完成并返回" };
    const resTopbarLabel = { textContent: "返回流水" };
    const resTopbar = { href: "/web/confirmed?ledger_id=ldg", querySelector: s => (s === "[data-task-return-label]" ? resTopbarLabel : null) };
    const resAckStatus = { hidden: true, textContent: "" };
    const makeResultDoc = checkNodeObj => ({
      querySelector: sel => (
        sel === "[data-manual-draft-ack]" ? ackNode :
        sel === "[data-manual-receipt-check]" ? checkNodeObj :
        sel === "[data-manual-result-mark]" ? resMark :
        sel === "[data-manual-result-heading]" ? resHeading :
        sel === "[data-manual-result-conflict-notice]" ? resNotice :
        sel === "[data-manual-result-receipt-caption]" ? resCaption :
        sel === "[data-manual-result-retry]" ? resRetry :
        sel === "[data-manual-result-primary-action]" ? resPrimary :
        sel === ".product-topbar a.product-button" ? resTopbar :
        sel === "[data-manual-draft-ack-status]" ? resAckStatus : { hidden: true }
      ),
    });
    let verifyFetchCount = 0;
    const staleWindow = {
      ...hConf.window,
      fetch: async u => {
        verifyFetchCount += 1;
        const dv = new URL(u).searchParams.get("draft_values") || "";
        const payload = JSON.stringify({ status: "conflict", checkedValues: dv });
        return { ok: true, text: async () => `<span data-manual-receipt-check='${payload}'></span>` };
      },
      TicketboxManualOriginal: { handoff: async () => { handoffCalls += 1; return ""; } },
      TicketboxDraftFiles: { remove: async () => {} },
    };
    vm.runInNewContext(ackSrc, { window: staleWindow, document: makeResultDoc(staleMatchedNode), URL });
    await flush();
    assert.equal(verifyFetchCount, 1);
    assert.equal(handoffCalls, 0);
    assert.equal(hConf.window.TicketboxManualDrafts.read(refDiffAcct).serverResult, "conflict");
    assert.equal(JSON.parse(hConf.window.TicketboxManualDrafts.read(refDiffAcct).values.funding_json)[0].account_public_id, "acc_b");
    assert.equal(resMark.hidden, true);
    assert.equal(resHeading.textContent, "这份草稿与已保存回执不一致，尚未保存");
    assert.equal(resNotice.hidden, false);
    assert.equal(resCaption.hidden, false);
    assert.equal(resRetry.hidden, true);
    assert.equal(resPrimary.textContent, "返回原稿");
    assert.equal(resPrimary.href, staleOrigHref);
    assert.equal(resTopbarLabel.textContent, "返回原稿");
    assert.equal(resTopbar.href, staleOrigHref);

    // R19-B3 (HTTP 503 + network throw): Stale matched /result when secondary verification fails MUST show unproven,
    // preserve Account B unmarked, expose retry + return to draft, and NEVER claim saved!
    for (const mode of ["http503", "netThrow"]) {
      const recReset = JSON.parse(hConf.window.localStorage.getItem(hConf.window.TicketboxManualDrafts.key(refDiffAcct)));
      delete recReset.serverResult;
      recReset.phase = "submitted";
      hConf.window.localStorage.setItem(hConf.window.TicketboxManualDrafts.key(refDiffAcct), JSON.stringify(recReset));
      resMark.hidden = false;
      resHeading.textContent = "这笔记录，已保存";
      resNotice.hidden = true;
      resCaption.hidden = true;
      resRetry.hidden = true;
      resPrimary.href = "/web/confirmed?ledger_id=ldg";
      resPrimary.textContent = "完成并返回";
      resTopbar.href = "/web/confirmed?ledger_id=ldg";
      resTopbarLabel.textContent = "返回流水";
      resAckStatus.hidden = true;
      resAckStatus.textContent = "";
      vm.runInNewContext(ackSrc, {
        window: {
          ...hConf.window,
          fetch: async () => {
            if (mode === "netThrow") throw new TypeError("Failed to fetch");
            return { ok: false, status: 503, text: async () => "unavailable" };
          },
          TicketboxManualOriginal: { handoff: async () => { handoffCalls += 1; return ""; } },
          TicketboxDraftFiles: { remove: async () => {} },
        },
        document: makeResultDoc(staleMatchedNode),
        URL,
      });
      await flush();
      assert.equal(handoffCalls, 0);
      assert.equal(hConf.window.TicketboxManualDrafts.read(refDiffAcct).phase, "submitted");
      assert.equal(hConf.window.TicketboxManualDrafts.read(refDiffAcct).serverResult, undefined);
      assert.equal(resMark.hidden, true);
      assert.equal(resHeading.textContent, "当前草稿尚未核实保存结果");
      assert.equal(resNotice.hidden, false);
      assert.ok(resNotice.textContent.includes("尚未完成与首次回执的核对"));
      assert.equal(resCaption.hidden, false);
      assert.equal(resRetry.hidden, false);
      assert.ok(resRetry.href.includes("draft_values="));
      assert.equal(resPrimary.textContent, "返回原稿");
      assert.equal(resPrimary.href, staleOrigHref);
      assert.equal(resTopbarLabel.textContent, "返回原稿");
      assert.equal(resTopbar.href, staleOrigHref);
      assert.equal(resAckStatus.hidden, true);
      assert.ok(!resAckStatus.textContent.includes("账单已保存"));
    }

    // R20-B1 + R20-B2: While waiting on Web Lock OR while secondary fetch is in-flight, page MUST show
    // "正在核实当前草稿保存结果" + "返回原稿" (NEVER "这笔记录，已保存"); persistent 503 retry click prevents
    // navigation and keeps recovery surface, then clearing 503 + clicking retry resolves terminal state!
    {
      const recWait = JSON.parse(hConf.window.localStorage.getItem(hConf.window.TicketboxManualDrafts.key(refDiffAcct)));
      delete recWait.serverResult;
      recWait.phase = "submitted";
      hConf.window.localStorage.setItem(hConf.window.TicketboxManualDrafts.key(refDiffAcct), JSON.stringify(recWait));
      resMark.hidden = false;
      resHeading.textContent = "这笔记录，已保存";
      resNotice.hidden = true;
      resCaption.hidden = true;
      resRetry.hidden = true;
      resPrimary.href = "/web/confirmed?ledger_id=ldg";
      resPrimary.textContent = "完成并返回";
      resTopbar.href = "/web/confirmed?ledger_id=ldg";
      resTopbarLabel.textContent = "返回流水";
      retryClickHandler = null;

      let releaseContendedLock = null;
      let resolveSecondaryFetch = null;
      let r20Fetches = 0;
      let serverDown = true;
      vm.runInNewContext(ackSrc, {
        window: {
          ...hConf.window,
          navigator: {
            locks: {
              request: (_k, optsOrCb, maybeCb) => {
                if (typeof optsOrCb === "object" && optsOrCb && optsOrCb.ifAvailable && !releaseContendedLock) {
                  return Promise.resolve().then(() => maybeCb(null));
                }
                const cb = typeof optsOrCb === "function" ? optsOrCb : maybeCb;
                if (!releaseContendedLock) {
                  return new Promise(r => { releaseContendedLock = () => Promise.resolve().then(() => cb({})).then(r); });
                }
                return Promise.resolve().then(() => cb({}));
              },
            },
          },
          fetch: u => {
            r20Fetches += 1;
            if (r20Fetches === 1) {
              return new Promise(r => {
                resolveSecondaryFetch = () => r({ ok: false, status: 503, text: async () => "unavailable" });
              });
            }
            if (serverDown) return Promise.resolve({ ok: false, status: 503, text: async () => "unavailable" });
            const dv = new URL(u).searchParams.get("draft_values") || "";
            const payload = JSON.stringify({ status: "conflict", checkedValues: dv });
            return Promise.resolve({ ok: true, text: async () => `<span data-manual-receipt-check='${payload}'></span>` });
          },
          TicketboxManualOriginal: { handoff: async () => { handoffCalls += 1; return ""; } },
          TicketboxDraftFiles: { remove: async () => {} },
        },
        document: makeResultDoc(staleMatchedNode),
        URL,
      });
      await flush();
      // 1) Waiting on contended Web Lock:
      assert.equal(r20Fetches, 0);
      assert.equal(handoffCalls, 0);
      assert.equal(resMark.hidden, true);
      assert.equal(resHeading.textContent, "正在核实当前草稿保存结果");
      assert.equal(resCaption.hidden, false);
      assert.equal(resRetry.hidden, true);
      assert.equal(resPrimary.textContent, "返回原稿");
      assert.equal(resPrimary.href, staleOrigHref);
      assert.equal(resTopbarLabel.textContent, "返回原稿");
      assert.equal(resTopbar.href, staleOrigHref);

      // 2) Lock released -> secondary fetch in-flight:
      releaseContendedLock();
      await flush();
      assert.equal(r20Fetches, 1);
      assert.equal(resHeading.textContent, "正在核实当前草稿保存结果");
      assert.equal(resPrimary.textContent, "返回原稿");
      assert.equal(resRetry.hidden, true);

      // 3) Secondary fetch returns 503:
      resolveSecondaryFetch();
      await flush();
      assert.equal(resHeading.textContent, "当前草稿尚未核实保存结果");
      assert.equal(resRetry.hidden, false);
      assert.equal(resPrimary.textContent, "返回原稿");

      // 4) Persistent 503 -> click retry prevents full-page navigation and stays on recovery surface:
      let prevented = false;
      retryClickHandler({ preventDefault: () => { prevented = true; } });
      await flush();
      assert.equal(prevented, true);
      assert.equal(r20Fetches, 2);
      assert.equal(resHeading.textContent, "当前草稿尚未核实保存结果");
      assert.equal(resCaption.hidden, false);
      assert.equal(resRetry.hidden, false);
      assert.equal(resPrimary.textContent, "返回原稿");
      assert.equal(hConf.window.TicketboxManualDrafts.read(refDiffAcct).phase, "submitted");

      // 5) Server recovers -> click retry resolves conflict in-place:
      serverDown = false;
      retryClickHandler({ preventDefault: () => {} });
      await flush();
      assert.equal(r20Fetches, 3);
      assert.equal(resHeading.textContent, "这份草稿与已保存回执不一致，尚未保存");
      assert.equal(resRetry.hidden, true);
      assert.equal(resPrimary.textContent, "返回原稿");
      assert.equal(hConf.window.TicketboxManualDrafts.read(refDiffAcct).serverResult, "conflict");
    }

    // R19-B2: Stale conflict /result URL (carrying Account B) while in-lock draft & receipt are Account A
    // MUST switch UI from conflict to proven saved and retire the Account A draft!
    const refStaleConf = "9".repeat(32);
    const acctADraftVals = {
      ...hConf.window.TicketboxManualDrafts.read(refDiffAcct).values,
      funding_json: JSON.stringify([{ component_id: "c1", account_public_id: "acc_a", account_row_version: 1 }]),
    };
    const staleAcctBValsRaw = JSON.stringify(hConf.window.TicketboxManualDrafts.read(refDiffAcct).values);
    hConf.window.TicketboxManualDrafts.save(hConf.scope, refStaleConf, "submitted", acctADraftVals);
    const staleConflictCheckNode = {
      getAttribute: () => JSON.stringify({
        status: "conflict", checkedValues: staleAcctBValsRaw,
        verifyHref: "https://ticketbox.test/web/expenses/new/result",
        originalHref: "https://ticketbox.test/web/expenses/new#manual-" + refStaleConf,
        returnHref: "/web/confirmed?ledger_id=ldg",
        returnLabel: "返回流水",
      }),
    };
    const ackStaleConfNode = { getAttribute: () => JSON.stringify({ scope: hConf.scope, clientRef: refStaleConf }) };
    resMark.hidden = true;
    resHeading.textContent = "这份草稿与已保存回执不一致，尚未保存";
    resNotice.hidden = false;
    resCaption.hidden = false;
    resRetry.hidden = true;
    resPrimary.href = "https://ticketbox.test/web/expenses/new#manual-" + refStaleConf;
    resPrimary.textContent = "返回原稿";
    resTopbar.href = resPrimary.href;
    resTopbarLabel.textContent = "返回原稿";
    let r19b2Fetches = 0;
    vm.runInNewContext(ackSrc, {
      window: {
        ...hConf.window,
        fetch: async u => {
          r19b2Fetches += 1;
          const dv = new URL(u).searchParams.get("draft_values") || "";
          const payload = JSON.stringify({ status: "matched", checkedValues: dv });
          return { ok: true, text: async () => `<span data-manual-receipt-check='${payload}'></span>` };
        },
        TicketboxManualOriginal: { handoff: async () => "" },
        TicketboxDraftFiles: { remove: async () => {} },
      },
      document: {
        querySelector: sel => (sel === "[data-manual-draft-ack]" ? ackStaleConfNode : makeResultDoc(staleConflictCheckNode).querySelector(sel)),
      },
      URL,
    });
    await flush();
    assert.equal(r19b2Fetches, 1);
    assert.equal(hConf.window.TicketboxManualDrafts.read(refStaleConf), null);
    assert.equal(resMark.hidden, false);
    assert.equal(resHeading.textContent, "这笔记录，已保存");
    assert.equal(resNotice.hidden, true);
    assert.equal(resCaption.hidden, true);
    assert.equal(resRetry.hidden, true);
    assert.equal(resPrimary.textContent, "完成并返回");
    assert.equal(resPrimary.href, "/web/confirmed?ledger_id=ldg");
    assert.equal(resTopbarLabel.textContent, "返回流水");
    assert.equal(resTopbar.href, "/web/confirmed?ledger_id=ldg");

    // R18-B2 + R21-B1 + R21-B2: Cross-binding draft on /edit and /result (0 requests, retry preserved, unreadable->foreign),
    // plus empty-draft lock-release on conflict SSR and empty-draft retry on unproven SSR!
    const refForeign = "6".repeat(32);
    const oldScope = { ...hConf.scope, clientGeneration: "old_gen" };
    hConf.window.TicketboxManualDrafts.save(oldScope, refForeign, "submitted", {
      amount_major: "99.00", currency_code: "CNY", home_currency_code: "CNY",
      merchant: "旧代际草稿", category: "餐饮", spent_at: "2026-10-08T12:00", note: "敏感旧备注",
    });
    let foreignFetches = 0;
    const foreignOrigHref = "https://ticketbox.test/web/expenses/new#manual-" + refForeign;
    const foreignAckNode = { getAttribute: () => JSON.stringify({ scope: hConf.scope, clientRef: refForeign }) };
    const foreignCheckNode = {
      getAttribute: () => JSON.stringify({
        status: "unproven",
        verifyHref: "https://ticketbox.test/web/expenses/new/result",
        originalHref: foreignOrigHref,
        returnHref: "/web/confirmed?ledger_id=ldg",
        returnLabel: "返回流水",
        checkedValues: "",
      }),
    };
    vm.runInNewContext(ackSrc, {
      window: {
        ...hConf.window,
        fetch: async () => { foreignFetches += 1; throw new Error("must_not_fetch_foreign_draft"); },
        TicketboxManualOriginal: { handoff: async () => { handoffCalls += 1; return ""; } },
        TicketboxDraftFiles: { remove: async () => {} },
      },
      document: {
        querySelector: sel => (sel === "[data-manual-draft-ack]" ? foreignAckNode : sel === "[data-manual-receipt-check]" ? foreignCheckNode : { hidden: true }),
      },
      URL,
    });
    await flush();
    assert.equal(foreignFetches, 0);
    assert.equal(handoffCalls, 0);
    assert.equal(hConf.window.TicketboxManualDrafts.read(refForeign).values.note, "敏感旧备注");

    // R21-B2 (2a): Foreign-binding draft on unproven /result -> clicking "重试核实" keeps 0 fetches, preserves foreign draft,
    // and keeps "当前草稿尚未核实保存结果" + retry button + "返回原稿" usable!
    resMark.hidden = true;
    resHeading.textContent = "当前草稿尚未核实保存结果";
    resNotice.hidden = false;
    resNotice.textContent = "当前浏览器草稿尚未完成与首次回执的核对";
    resCaption.hidden = false;
    resRetry.hidden = false;
    resRetry.href = "https://ticketbox.test/web/expenses/new/result";
    resPrimary.href = foreignOrigHref;
    resPrimary.textContent = "返回原稿";
    resTopbar.href = foreignOrigHref;
    resTopbarLabel.textContent = "返回原稿";
    retryClickHandler = null;
    vm.runInNewContext(ackSrc, {
      window: {
        ...hConf.window,
        fetch: async () => { foreignFetches += 1; throw new Error("must_not_fetch_foreign_on_retry"); },
        TicketboxManualOriginal: { handoff: async () => { handoffCalls += 1; return ""; } },
        TicketboxDraftFiles: { remove: async () => {} },
      },
      document: {
        querySelector: sel => (
          sel === "[data-manual-draft-ack]" ? foreignAckNode : makeResultDoc(foreignCheckNode).querySelector(sel)
        ),
      },
      URL,
    });
    await flush();
    retryClickHandler({ preventDefault: () => {} });
    await flush();
    assert.equal(foreignFetches, 0);
    assert.equal(handoffCalls, 0);
    assert.equal(hConf.window.TicketboxManualDrafts.read(refForeign).values.note, "敏感旧备注");
    assert.equal(resMark.hidden, true);
    assert.equal(resHeading.textContent, "当前草稿尚未核实保存结果");
    assert.equal(resRetry.hidden, false);
    assert.equal(resPrimary.textContent, "返回原稿");
    assert.equal(resTopbarLabel.textContent, "返回原稿");
    assert.ok(resNotice.textContent.includes("其他账号、账本或数据版本"));

    // R21-B2 (2b): Initial storage read throws ("unreadable" -> "正在核实"), then recovers inside lock to reveal foreign draft:
    let throwFirstRead = true;
    const origGetItem = hConf.window.localStorage.getItem.bind(hConf.window.localStorage);
    hConf.window.localStorage.getItem = k => {
      if (throwFirstRead) {
        throwFirstRead = false;
        throw new Error("transient_storage_lock");
      }
      return origGetItem(k);
    };
    try {
      resMark.hidden = true;
      resHeading.textContent = "当前草稿尚未核实保存结果";
      resNotice.hidden = false;
      resNotice.textContent = "当前浏览器草稿尚未完成与首次回执的核对";
      resCaption.hidden = false;
      resRetry.hidden = false;
      resPrimary.href = foreignOrigHref;
      resPrimary.textContent = "返回原稿";
      resTopbar.href = foreignOrigHref;
      resTopbarLabel.textContent = "返回原稿";
      vm.runInNewContext(ackSrc, {
        window: {
          ...hConf.window,
          fetch: async () => { foreignFetches += 1; throw new Error("must_not_fetch_recovered_foreign"); },
          TicketboxManualOriginal: { handoff: async () => { handoffCalls += 1; return ""; } },
          TicketboxDraftFiles: { remove: async () => {} },
        },
        document: {
          querySelector: sel => (
            sel === "[data-manual-draft-ack]" ? foreignAckNode : makeResultDoc(foreignCheckNode).querySelector(sel)
          ),
        },
        URL,
      });
      await flush();
      assert.equal(foreignFetches, 0);
      assert.equal(resMark.hidden, true);
      assert.equal(resHeading.textContent, "当前草稿尚未核实保存结果");
      assert.equal(resRetry.hidden, false);
      assert.equal(resPrimary.textContent, "返回原稿");
      assert.equal(hConf.window.TicketboxManualDrafts.read(refForeign).values.note, "敏感旧备注");
    } finally {
      hConf.window.localStorage.getItem = origGetItem;
    }

    // R21-B1 (1a & 1b): Empty local draft MUST NOT turn SSR conflict (after contended lock release) or SSR unproven
    // (after clicking "重试核实") into "这笔记录，已保存"!
    const refEmpty = "5".repeat(32);
    const emptyOrigHref = "https://ticketbox.test/web/expenses/new#manual-" + refEmpty;
    const emptyAckNode = { getAttribute: () => JSON.stringify({ scope: hConf.scope, clientRef: refEmpty }) };
    const emptyConflictCheckNode = {
      getAttribute: () => JSON.stringify({
        status: "conflict",
        checkedValues: JSON.stringify({ amount_major: "22.00" }),
        verifyHref: "https://ticketbox.test/web/expenses/new/result",
        originalHref: emptyOrigHref,
        returnHref: "/web/confirmed?ledger_id=ldg",
        returnLabel: "返回流水",
      }),
    };
    resMark.hidden = true;
    resHeading.textContent = "这份草稿与已保存回执不一致，尚未保存";
    resNotice.hidden = false;
    resCaption.hidden = false;
    resRetry.hidden = true;
    resPrimary.href = emptyOrigHref;
    resPrimary.textContent = "返回原稿";
    resTopbar.href = emptyOrigHref;
    resTopbarLabel.textContent = "返回原稿";
    let emptyConflictFetches = 0;
    let releaseEmptyLock = null;
    vm.runInNewContext(ackSrc, {
      window: {
        ...hConf.window,
        navigator: {
          locks: {
            request: (_k, optsOrCb, maybeCb) => {
              if (typeof optsOrCb === "object" && optsOrCb && optsOrCb.ifAvailable && !releaseEmptyLock) {
                return Promise.resolve().then(() => maybeCb(null));
              }
              const cb = typeof optsOrCb === "function" ? optsOrCb : maybeCb;
              return new Promise(r => { releaseEmptyLock = () => Promise.resolve().then(() => cb({})).then(r); });
            },
          },
        },
        fetch: async () => { emptyConflictFetches += 1; throw new Error("must_not_fetch_empty_conflict"); },
        TicketboxManualOriginal: { handoff: async () => "" },
        TicketboxDraftFiles: { remove: async () => {} },
      },
      document: {
        querySelector: sel => (
          sel === "[data-manual-draft-ack]" ? emptyAckNode : makeResultDoc(emptyConflictCheckNode).querySelector(sel)
        ),
      },
      URL,
    });
    await flush();
    assert.equal(resHeading.textContent, "正在核实当前草稿保存结果");
    releaseEmptyLock();
    await flush();
    assert.equal(emptyConflictFetches, 0);
    assert.equal(resMark.hidden, true);
    assert.equal(resHeading.textContent, "这份草稿与已保存回执不一致，尚未保存");
    assert.equal(resRetry.hidden, true);
    assert.equal(resPrimary.textContent, "返回原稿");

    const emptyUnprovenCheckNode = {
      getAttribute: () => JSON.stringify({
        status: "unproven",
        checkedValues: "",
        verifyHref: "https://ticketbox.test/web/expenses/new/result",
        originalHref: emptyOrigHref,
        returnHref: "/web/confirmed?ledger_id=ldg",
        returnLabel: "返回流水",
      }),
    };
    resMark.hidden = true;
    resHeading.textContent = "当前草稿尚未核实保存结果";
    resNotice.hidden = false;
    resCaption.hidden = false;
    resRetry.hidden = false;
    resPrimary.href = emptyOrigHref;
    resPrimary.textContent = "返回原稿";
    resTopbar.href = emptyOrigHref;
    resTopbarLabel.textContent = "返回原稿";
    retryClickHandler = null;
    vm.runInNewContext(ackSrc, {
      window: {
        ...hConf.window,
        fetch: async () => { emptyConflictFetches += 1; throw new Error("must_not_fetch_empty_unproven"); },
        TicketboxManualOriginal: { handoff: async () => "" },
        TicketboxDraftFiles: { remove: async () => {} },
      },
      document: {
        querySelector: sel => (
          sel === "[data-manual-draft-ack]" ? emptyAckNode : makeResultDoc(emptyUnprovenCheckNode).querySelector(sel)
        ),
      },
      URL,
    });
    await flush();
    retryClickHandler({ preventDefault: () => {} });
    await flush();
    assert.equal(emptyConflictFetches, 0);
    assert.equal(resMark.hidden, true);
    assert.equal(resHeading.textContent, "当前草稿尚未核实保存结果");
    assert.equal(resRetry.hidden, false);
    assert.equal(resPrimary.textContent, "返回原稿");

    // R22-B1: Concurrent retirement of matching draft A during lock wait + first check hits 503 ->
    // clicking "重试核实" after service recovers MUST re-query A (1 -> 2), show "这笔记录，已保存", and keep draft null!
    {
      const refConcurRetire = "4".repeat(32);
      const acctAVals = {
        ...hConf.window.TicketboxManualDrafts.read(refDiffAcct).values,
        funding_json: JSON.stringify([{ component_id: "c1", account_public_id: "acc_a", account_row_version: 1 }]),
      };
      const staleBValsRaw = JSON.stringify(hConf.window.TicketboxManualDrafts.read(refDiffAcct).values);
      hConf.window.TicketboxManualDrafts.save(hConf.scope, refConcurRetire, "submitted", acctAVals);
      const concurAckNode = { getAttribute: () => JSON.stringify({ scope: hConf.scope, clientRef: refConcurRetire }) };
      const concurOrigHref = "https://ticketbox.test/web/expenses/new#manual-" + refConcurRetire;
      const concurStaleBCheckNode = {
        getAttribute: () => JSON.stringify({
          status: "conflict",
          checkedValues: staleBValsRaw,
          verifyHref: "https://ticketbox.test/web/expenses/new/result",
          originalHref: concurOrigHref,
          returnHref: "/web/confirmed?ledger_id=ldg",
          returnLabel: "返回流水",
        }),
      };
      resMark.hidden = true;
      resHeading.textContent = "这份草稿与已保存回执不一致，尚未保存";
      resNotice.hidden = false;
      resCaption.hidden = false;
      resRetry.hidden = true;
      resPrimary.href = concurOrigHref;
      resPrimary.textContent = "返回原稿";
      resTopbar.href = concurOrigHref;
      resTopbarLabel.textContent = "返回原稿";
      retryClickHandler = null;
      let releaseRetireLock = null;
      let aVerifyFetches = 0;
      let transient503 = true;
      vm.runInNewContext(ackSrc, {
        window: {
          ...hConf.window,
          navigator: {
            locks: {
              request: (_k, optsOrCb, maybeCb) => {
                if (typeof optsOrCb === "object" && optsOrCb && optsOrCb.ifAvailable && !releaseRetireLock) {
                  return Promise.resolve().then(() => maybeCb(null));
                }
                const cb = typeof optsOrCb === "function" ? optsOrCb : maybeCb;
                if (!releaseRetireLock) {
                  return new Promise(r => {
                    releaseRetireLock = () => {
                      hConf.window.localStorage.removeItem(hConf.window.TicketboxManualDrafts.key(refConcurRetire));
                      Promise.resolve().then(() => cb({})).then(r);
                    };
                  });
                }
                return Promise.resolve().then(() => cb({}));
              },
            },
          },
          fetch: async u => {
            aVerifyFetches += 1;
            const dv = new URL(u).searchParams.get("draft_values") || "";
            assert.equal(dv, JSON.stringify(acctAVals));
            if (transient503) return { ok: false, status: 503, text: async () => "unavailable" };
            const payload = JSON.stringify({ status: "matched", checkedValues: dv });
            return { ok: true, text: async () => `<span data-manual-receipt-check='${payload}'></span>` };
          },
          TicketboxManualOriginal: { handoff: async () => "" },
          TicketboxDraftFiles: { remove: async () => {} },
        },
        document: {
          querySelector: sel => (
            sel === "[data-manual-draft-ack]" ? concurAckNode : makeResultDoc(concurStaleBCheckNode).querySelector(sel)
          ),
        },
        URL,
      });
      await flush();
      assert.equal(resHeading.textContent, "正在核实当前草稿保存结果");
      releaseRetireLock();
      await flush();
      assert.equal(aVerifyFetches, 1);
      assert.equal(hConf.window.TicketboxManualDrafts.read(refConcurRetire), null);
      assert.equal(resHeading.textContent, "当前草稿尚未核实保存结果");
      assert.equal(resRetry.hidden, false);
      assert.ok(resNotice.textContent.includes("另一标签页已收起本地草稿"));
      assert.ok(!resNotice.textContent.includes("原输入仍保留在此浏览器"));
      assert.equal(resPrimary.textContent, "返回流水");
      assert.equal(resPrimary.href, "/web/confirmed?ledger_id=ldg");
      assert.equal(resTopbarLabel.textContent, "返回流水");
      assert.equal(resTopbar.href, "/web/confirmed?ledger_id=ldg");

      transient503 = false;
      retryClickHandler({ preventDefault: () => {} });
      await flush();
      assert.equal(aVerifyFetches, 2);
      assert.equal(hConf.window.TicketboxManualDrafts.read(refConcurRetire), null);
      assert.equal(resMark.hidden, false);
      assert.equal(resHeading.textContent, "这笔记录，已保存");
      assert.equal(resNotice.hidden, true);
      assert.equal(resCaption.hidden, true);
      assert.equal(resRetry.hidden, true);
      assert.equal(resPrimary.textContent, "完成并返回");
      assert.equal(resPrimary.href, "/web/confirmed?ledger_id=ldg");
      assert.equal(resTopbarLabel.textContent, "返回流水");
      assert.equal(resTopbar.href, "/web/confirmed?ledger_id=ldg");
    }

    // R24-A-B1: Long 8,000-Chinese-character note (> 72KB URL-encoded) keeps GET hrefs < 4096 chars
    // and verifies via POST form body (with csrf_token) in BOTH manual-draft-ack.js and manual-entry.js!
    {
      const longNote = "长备注核实".repeat(1600);
      const refLongAck = "3".repeat(32);
      const longValues = {
        amount_major: "36.80", currency_code: "CNY", home_currency_code: "CNY",
        merchant: "长备注茶社", category: "餐饮", spent_at: "2026-10-08T12:00", note: longNote,
      };
      hConf.window.TicketboxManualDrafts.save(hConf.scope, refLongAck, "submitted", longValues);
      const expectedLongSerialized = JSON.stringify(hConf.window.TicketboxManualDrafts.read(refLongAck).values);
      assert.ok(encodeURIComponent(expectedLongSerialized).length > 65536);

      const longAckNode = { getAttribute: () => JSON.stringify({ scope: hConf.scope, clientRef: refLongAck }) };
      const longUnprovenCheck = {
        getAttribute: () => JSON.stringify({
          status: "unproven", checkedValues: "",
          verifyHref: "https://ticketbox.test/web/expenses/new/result?ledger_id=ldg",
          originalHref: "https://ticketbox.test/web/expenses/new?ledger_id=ldg#manual-" + refLongAck,
          returnHref: "/web/confirmed?ledger_id=ldg",
          returnLabel: "返回流水",
        }),
      };
      const csrfMetaNode = { getAttribute: k => (k === "content" ? "v1.test-csrf-token" : "") };
      let ackPostUrl = "";
      let ackPostInit = null;
      let failFirstLongAck = true;
      resMark.hidden = true;
      resHeading.textContent = "当前草稿尚未核实保存结果";
      resNotice.hidden = false;
      resCaption.hidden = false;
      resRetry.hidden = false;
      resRetry.href = "";
      retryClickHandler = null;
      vm.runInNewContext(ackSrc, {
        window: {
          ...hConf.window,
          fetch: async (u, init) => {
            ackPostUrl = String(u);
            ackPostInit = init;
            if (failFirstLongAck) return { ok: false, status: 503, text: async () => "busy" };
            const parsed = new URL("https://x.invalid/?" + init.body).searchParams;
            assert.equal(parsed.get("client_ref"), refLongAck);
            assert.equal(parsed.get("csrf_token"), "v1.test-csrf-token");
            const dv = parsed.get("draft_values") || "";
            const payload = JSON.stringify({ status: "matched", checkedValues: dv });
            return { ok: true, text: async () => `<span data-manual-receipt-check='${payload}'></span>` };
          },
          TicketboxManualOriginal: { handoff: async () => "" },
          TicketboxDraftFiles: { remove: async () => {} },
        },
        document: {
          querySelector: sel => (
            sel === 'meta[name="csrf-token"]' ? csrfMetaNode :
            sel === "[data-manual-draft-ack]" ? longAckNode :
            makeResultDoc(longUnprovenCheck).querySelector(sel)
          ),
        },
        URL,
      });
      await flush();
      assert.ok(ackPostUrl.length < 4096 && !ackPostUrl.includes("draft_values="));
      assert.equal(ackPostInit.method, "POST");
      assert.ok(resRetry.href.length < 4096 && !resRetry.href.includes("draft_values="));
      assert.notEqual(hConf.window.TicketboxManualDrafts.read(refLongAck), null);

      failFirstLongAck = false;
      retryClickHandler({ preventDefault: () => {} });
      await flush();
      assert.equal(hConf.window.TicketboxManualDrafts.read(refLongAck), null);
      assert.equal(resHeading.textContent, "这笔记录，已保存");

      // Also verify manual-entry.js resultLookupHref (< 4096) + POST reconcileSubmittedDraft:
      const refLongEntry = "2".repeat(32);
      const hLong = makeManualHarness({ skipAutoMount: true });
      hLong.elements.csrf_token = { name: "csrf_token", value: "v1.entry-csrf", tagName: "INPUT" };
      let entryReqUrl = "";
      let entryReqInit = null;
      hLong.window.fetch = async (u, init) => {
        entryReqUrl = String(u);
        entryReqInit = init;
        const parsed = new URL("https://x.invalid/?" + init.body).searchParams;
        const dv = parsed.get("draft_values") || "";
        return {
          ok: true,
          text: async () => `<div data-manual-draft-ack='${JSON.stringify({ clientRef: refLongEntry, scope: hLong.scope })}' data-manual-receipt-check='${JSON.stringify({ status: "matched", checkedValues: dv })}'><strong class="money-value">36.80</strong></div>`,
        };
      };
      hLong.window.TicketboxManualDrafts.save(hLong.scope, refLongEntry, "submitted", longValues);
      hLong.window.location.href = "https://ticketbox.test/web/expenses/new#manual-" + refLongEntry;
      hLong.window.location.hash = "#manual-" + refLongEntry;
      const resultAnchor = hLong.form.querySelector("[data-manual-result]");
      vm.runInNewContext(manualSrc, {
        window: hLong.window,
        document: {
          querySelector: sel => (
            sel === 'meta[name="csrf-token"]' ? null :
            sel.includes("scope") ? hLong.form :
            sel.includes("actions") ? hLong.actions :
            sel.includes("saved-banner") ? hLong.savedBanner :
            sel.includes("manual-error") ? hLong.errorBox : hLong.shelf
          ),
          createElement: () => ({ textContent: "", dataset: {}, append() {}, setAttribute() {}, closest: () => null }),
        },
        URL,
        CustomEvent: class { constructor(t) { this.type = t; } },
      });
      await flush();
      assert.ok(resultAnchor.href.length < 4096 && !resultAnchor.href.includes("draft_values="));
      assert.ok(entryReqUrl.length < 4096 && !entryReqUrl.includes("draft_values="));
      assert.equal(entryReqInit.method, "POST");
      assert.ok(entryReqInit.body.includes("csrf_token=v1.entry-csrf"));
      assert.equal(hLong.window.TicketboxManualDrafts.read(refLongEntry), null);
      assert.equal(hLong.savedBanner.hidden, false);

      // R25-A2: 440 and 512 multi-byte chars in return_query (short note = "") still keep ALL GET links <= 4096
      // and reconcile via POST body with full unmodified draft_values!
      for (const qLen of [440, 512]) {
        const refLongOrigin = (qLen === 440 ? "1" : "0").repeat(32);
        const originHeavyValues = {
          amount_major: "19.80", currency_code: "CNY", home_currency_code: "CNY",
          merchant: "长上下文店", category: "餐饮", spent_at: "2026-10-08T12:00", note: "",
          return_to: "confirmed", return_query: "茶".repeat(qLen),
        };
        const hOrig = makeManualHarness({ skipAutoMount: true });
        hOrig.elements.csrf_token = { name: "csrf_token", value: "v1.orig-csrf", tagName: "INPUT" };
        let origPostUrl = "";
        let origPostInit = null;
        hOrig.window.fetch = async (u, init) => {
          origPostUrl = String(u);
          origPostInit = init;
          const parsed = new URL("https://x.invalid/?" + init.body).searchParams;
          const dv = parsed.get("draft_values") || "";
          return {
            ok: true,
            text: async () => `<div data-manual-draft-ack='${JSON.stringify({ clientRef: refLongOrigin, scope: hOrig.scope })}' data-manual-receipt-check='${JSON.stringify({ status: "matched", checkedValues: dv })}'><strong class="money-value">19.80</strong></div>`,
          };
        };
        hOrig.window.TicketboxManualDrafts.save(hOrig.scope, refLongOrigin, "submitted", originHeavyValues);
        hOrig.window.location.href = "https://ticketbox.test/web/expenses/new#manual-" + refLongOrigin;
        hOrig.window.location.hash = "#manual-" + refLongOrigin;
        const origResultAnchor = hOrig.form.querySelector("[data-manual-result]");
        vm.runInNewContext(manualSrc, {
          window: hOrig.window,
          document: {
            querySelector: sel => (
              sel === 'meta[name="csrf-token"]' ? null :
              sel.includes("scope") ? hOrig.form :
              sel.includes("actions") ? hOrig.actions :
              sel.includes("saved-banner") ? hOrig.savedBanner :
              sel.includes("manual-error") ? hOrig.errorBox : hOrig.shelf
            ),
            createElement: () => ({ textContent: "", dataset: {}, append() {}, setAttribute() {}, closest: () => null }),
          },
          URL,
          CustomEvent: class { constructor(t) { this.type = t; } },
        });
        await flush();
        assert.ok(origResultAnchor.href.length <= 4096 && !origResultAnchor.href.includes("draft_values="));
        assert.ok(origPostUrl.length <= 4096 && !origPostUrl.includes("draft_values="));
        assert.equal(origPostInit.method, "POST");
        assert.equal(hOrig.window.TicketboxManualDrafts.read(refLongOrigin), null);
      }

      // R25-EG1: Snapshot-less /result reload after original attachment handoff (manual draft retired, attachment task present):
      const refHandedOff = "f".repeat(32);
      const handedAckNode = { getAttribute: () => JSON.stringify({ scope: hConf.scope, clientRef: refHandedOff }) };
      const handedCheckNode = {
        getAttribute: () => JSON.stringify({
          status: "unproven", checkedValues: "",
          verifyHref: "https://ticketbox.test/web/expenses/new/result?ledger_id=ldg&return_query=" + encodeURIComponent("茶".repeat(512)),
          originalHref: "https://ticketbox.test/web/expenses/new?ledger_id=ldg#manual-" + refHandedOff,
          returnHref: "/web/confirmed?ledger_id=ldg",
          returnLabel: "返回流水",
        }),
      };
      const continueOriginalLink = { hidden: true, href: "" };
      let handedOffCalls = 0;
      resMark.hidden = true;
      resHeading.textContent = "当前草稿尚未核实保存结果";
      vm.runInNewContext(ackSrc, {
        window: {
          ...hConf.window,
          TicketboxAttachmentDrafts: { store: { read: r => (r === refHandedOff ? { scope: hConf.scope } : null) } },
          TicketboxManualOriginal: { handoff: async () => { handedOffCalls += 1; return "/web/expenses/42/original#attachment-" + refHandedOff; } },
          TicketboxDraftFiles: { remove: async () => {} },
        },
        document: {
          querySelector: sel => (
            sel === "[data-manual-draft-ack]" ? handedAckNode :
            sel === "[data-manual-original-continue]" ? continueOriginalLink :
            makeResultDoc(handedCheckNode).querySelector(sel)
          ),
        },
        URL,
      });
      await flush();
      assert.equal(handedOffCalls, 1);
      assert.equal(resHeading.textContent, "这笔记录，已保存");
      assert.equal(continueOriginalLink.hidden, false);

      // R26-N1: Concurrent retirement notice dynamically uses check.returnLabel (e.g., "返回待确认"):
      const refPendingRetire = "e".repeat(32);
      hConf.window.TicketboxManualDrafts.save(hConf.scope, refPendingRetire, "submitted", {
        amount_major: "15.00", currency_code: "CNY", home_currency_code: "CNY",
        merchant: "待确认返回店", category: "餐饮", spent_at: "2026-10-08T12:00", note: "",
      });
      let pendingLockCalls = 0;
      const pendingRetireWindow = {
        ...hConf.window,
        navigator: {
          locks: {
            request: (_name, optsOrCb, maybeCb) => {
              const cb = typeof optsOrCb === "function" ? optsOrCb : maybeCb;
              pendingLockCalls += 1;
              if (pendingLockCalls === 1) {
                hConf.window.TicketboxManualDrafts.acknowledge({ scope: hConf.scope, clientRef: refPendingRetire });
              }
              return Promise.resolve().then(() => cb({}));
            },
          },
        },
        fetch: async () => ({ ok: false, status: 503, text: async () => "" }),
      };
      const pendingRetireCheck = {
        getAttribute: () => JSON.stringify({
          status: "unproven", checkedValues: "",
          verifyHref: "https://ticketbox.test/web/expenses/new/result?ledger_id=ldg&return_to=pending",
          originalHref: "https://ticketbox.test/web/expenses/new?ledger_id=ldg#manual-" + refPendingRetire,
          returnHref: "/web/pending?ledger_id=ldg",
          returnLabel: "返回待确认",
        }),
      };
      vm.runInNewContext(ackSrc, {
        window: pendingRetireWindow,
        document: {
          querySelector: sel => (
            sel === "[data-manual-draft-ack]"
              ? { getAttribute: () => JSON.stringify({ scope: hConf.scope, clientRef: refPendingRetire }) }
              : makeResultDoc(pendingRetireCheck).querySelector(sel)
          ),
        },
        URL,
      });
      await flush();
      assert.ok(resNotice.textContent.includes("或返回待确认查看"));
      assert.equal(resPrimary.textContent, "返回待确认");

      // Auditor B NIT: Valid 64-char tag + 80-char query + 64-char category (~2,030 chars) keeps return_category!
      const refValidFilters = "d".repeat(32);
      const hValid = makeManualHarness({ skipAutoMount: true });
      hValid.window.fetch = async () => ({ ok: false, status: 503, text: async () => "" });
      hValid.window.TicketboxManualDrafts.save(hValid.scope, refValidFilters, "submitted", {
        amount_major: "22.00", currency_code: "CNY", home_currency_code: "CNY",
        merchant: "多筛选保留店", category: "餐饮", spent_at: "2026-10-08T12:00", note: "",
        return_to: "confirmed", return_month: "2026-10", return_page: "2",
        return_tag: "标".repeat(64), return_query: "查".repeat(80), return_category: "类".repeat(64),
      });
      hValid.window.location.href = "http://127.0.0.1:54321/web/expenses/new#manual-" + refValidFilters;
      hValid.window.location.origin = "http://127.0.0.1:54321";
      hValid.window.location.hash = "#manual-" + refValidFilters;
      const validResultAnchor = hValid.form.querySelector("[data-manual-result]");
      vm.runInNewContext(manualSrc, {
        window: hValid.window,
        document: {
          querySelector: sel => (
            sel === 'meta[name="csrf-token"]' ? null :
            sel.includes("scope") ? hValid.form :
            sel.includes("actions") ? hValid.actions :
            sel.includes("saved-banner") ? hValid.savedBanner :
            sel.includes("manual-error") ? hValid.errorBox : hValid.shelf
          ),
          createElement: () => ({ textContent: "", dataset: {}, append() {}, setAttribute() {}, closest: () => null }),
        },
        URL,
        CustomEvent: class { constructor(t) { this.type = t; } },
      });
      await flush();
      assert.ok(validResultAnchor.href.length <= 4096);
      const validParsed = new URL(validResultAnchor.href);
      assert.equal(validParsed.searchParams.get("return_tag"), "标".repeat(64));
      assert.equal(validParsed.searchParams.get("return_query"), "查".repeat(80));
      assert.equal(validParsed.searchParams.get("return_category"), "类".repeat(64));

      // R26-A2: Pre-upgrade saved draft with original_file + 447 "茶" in return_query (and pre-upgrade transferred task):
      const staticWebDir = path.dirname(manualEntryPath);
      const attachmentDraftsSrc = fs.readFileSync(path.join(staticWebDir, "attachment-drafts.js"), "utf8");
      const manualOriginalSrc = fs.readFileSync(path.join(staticWebDir, "manual-original.js"), "utf8");
      const blobMap = new Map();
      const origOrigin = "http://127.0.0.1:54321";
      const hPre = makeManualHarness({ skipAutoMount: true });
      hPre.window.location.origin = origOrigin;
      hPre.window.location.href = origOrigin + "/web/expenses/new/result?ledger_id=ldg";
      hPre.window.TicketboxDraftFiles = {
        put: async (key, scopeObj, fileObj) => {
          const meta = {
            file_sha256: fileObj.sha, file_name: fileObj.name,
            file_type: fileObj.type, file_last_modified: fileObj.lastModified,
          };
          blobMap.set(key, { scope: { ...scopeObj }, meta, file: fileObj });
          return meta;
        },
        get: async (key, scopeObj, valuesObj, matchFn) => {
          const entry = blobMap.get(key);
          if (!entry || !matchFn(entry.scope, scopeObj) || entry.meta.file_sha256 !== valuesObj.file_sha256) {
            throw Error("missing_blob");
          }
          return entry.file;
        },
        remove: async key => { blobMap.delete(key); },
      };
      vm.runInNewContext(attachmentDraftsSrc, { window: hPre.window, URL, URLSearchParams });
      vm.runInNewContext(manualOriginalSrc, { window: hPre.window, URL, URLSearchParams });

      const refPreOrig = "a".repeat(32);
      const sampleSha = "9".repeat(64);
      const sampleFile = { sha: sampleSha, name: "receipt.jpg", type: "image/jpeg", lastModified: "1700000000" };
      const fileMetaJson = await hPre.window.TicketboxManualOriginal.retain(hPre.scope, refPreOrig, sampleFile);
      hPre.window.TicketboxManualDrafts.save(hPre.scope, refPreOrig, "submitted", {
        amount_major: "66.00", currency_code: "CNY", home_currency_code: "CNY",
        merchant: "旧稿带原件茶铺", category: "餐饮", spent_at: "2026-10-08T12:00", note: "",
        original_file: fileMetaJson,
        return_to: "confirmed", return_category: "餐饮", return_query: "茶".repeat(447),
      });
      const ackOrig = {
        scope: hPre.scope,
        clientRef: refPreOrig,
        originalTarget: { expenseId: 42, rowVersion: 1 },
      };
      const continueRel1 = await hPre.window.TicketboxManualOriginal.handoff(ackOrig);
      const continueAbs1 = new URL(continueRel1, origOrigin).href;
      assert.ok(continueAbs1.length <= 4096, "continueAbs1 exceeded 4096: " + continueAbs1.length);
      assert.equal(new URL(continueAbs1).searchParams.get("return_to"), "confirmed");
      assert.equal(new URL(continueAbs1).searchParams.get("return_category"), "餐饮");
      assert.equal(new URL(continueAbs1).searchParams.get("return_query"), null);
      const transferredTask = hPre.window.TicketboxAttachmentDrafts.store.read(refPreOrig);
      assert.equal(transferredTask.values.file_sha256, sampleSha);
      assert.ok(transferredTask.values.action.length <= 4096);
      assert.equal(new URL(transferredTask.values.action).pathname, "/web/expenses/42/original/attach");
      assert.equal(new URL(transferredTask.values.action).searchParams.get("expected_row_version"), "1");

      // Retire manual draft and handoff again from attachment task:
      assert.equal(hPre.window.TicketboxManualDrafts.acknowledge(ackOrig), true);
      await hPre.window.TicketboxDraftFiles.remove(hPre.window.TicketboxManualDrafts.key(refPreOrig));
      const continueRel2 = await hPre.window.TicketboxManualOriginal.handoff(ackOrig);
      assert.equal(continueRel2, continueRel1);
      assert.ok(new URL(continueRel2, origOrigin).href.length <= 4096);

      // Also verify a pre-upgrade ALREADY-transferred attachment task whose stored action had 447 "茶":
      const legacyBloatedAction = new URL(transferredTask.values.action);
      legacyBloatedAction.searchParams.set("return_query", "茶".repeat(447));
      assert.ok(legacyBloatedAction.href.length > 4096);
      hPre.window.TicketboxAttachmentDrafts.store.save(hPre.scope, refPreOrig, "editing", {
        ...transferredTask.values,
        action: legacyBloatedAction.href,
      });
      const continueRel3 = await hPre.window.TicketboxManualOriginal.handoff(ackOrig);
      const continueAbs3 = new URL(continueRel3, origOrigin).href;
      assert.ok(continueAbs3.length <= 4096);
      assert.equal(new URL(continueAbs3).searchParams.get("return_query"), null);
      const upgradedTask = hPre.window.TicketboxAttachmentDrafts.store.read(refPreOrig);
      assert.ok(upgradedTask.values.action.length <= 4096);
      assert.equal(upgradedTask.values.file_sha256, sampleSha);
      assert.equal(new URL(upgradedTask.values.action).searchParams.get("expected_row_version"), "1");

      // R27-N1 + Batch NIT: Surrogate-pair characters ("𠮷", 1 code point / 2 UTF-16 units) up to 64 code points
      // and 86 five-digit return_batch_ids (515 chars, URL < 900 <= 4096) stay preserved!
      const astralTag = "茶".repeat(63) + "𠮷"; // 64 code points, 65 UTF-16 code units
      const batch342 = Array.from({ length: 342 }, (_, i) => String(10000 + i)).join(","); // 2,051 chars, URL ~2,879 <= 4096
      const batchTaskUrl = hPre.window.TicketboxAttachmentDrafts.taskPage(
        origOrigin + "/web/expenses/42/original/attach?ledger_id=ldg&return_to=pending&return_batch_ids=" + encodeURIComponent(batch342)
      );
      assert.equal(new URL(batchTaskUrl, origOrigin).searchParams.get("return_batch_ids"), batch342);
      assert.ok((new URL(batchTaskUrl, origOrigin).href + "#attachment-" + refPreOrig).length <= 4096);

      const astralTaskUrl = hPre.window.TicketboxAttachmentDrafts.taskPage(
        origOrigin + "/web/expenses/42/original/attach?ledger_id=ldg&return_to=confirmed&return_tag=" + encodeURIComponent(astralTag)
      );
      assert.equal(new URL(astralTaskUrl, origOrigin).searchParams.get("return_tag"), astralTag);

      const refAstral = "b".repeat(32);
      const hAstral = makeManualHarness({ skipAutoMount: true });
      hAstral.window.fetch = async () => ({ ok: false, status: 503, text: async () => "" });
      hAstral.window.TicketboxManualDrafts.save(hAstral.scope, refAstral, "submitted", {
        amount_major: "10.00", currency_code: "CNY", home_currency_code: "CNY",
        merchant: "扩展汉字店", category: "餐饮", spent_at: "2026-10-08T12:00", note: "",
        return_to: "confirmed", return_tag: astralTag,
      });
      hAstral.window.location.href = origOrigin + "/web/expenses/new#manual-" + refAstral;
      hAstral.window.location.origin = origOrigin;
      hAstral.window.location.hash = "#manual-" + refAstral;
      const astralResultAnchor = hAstral.form.querySelector("[data-manual-result]");
      vm.runInNewContext(manualSrc, {
        window: hAstral.window,
        document: {
          querySelector: sel => (
            sel === 'meta[name="csrf-token"]' ? null :
            sel.includes("scope") ? hAstral.form :
            sel.includes("actions") ? hAstral.actions :
            sel.includes("saved-banner") ? hAstral.savedBanner :
            sel.includes("manual-error") ? hAstral.errorBox : hAstral.shelf
          ),
          createElement: () => ({ textContent: "", dataset: {}, append() {}, setAttribute() {}, closest: () => null }),
        },
        URL,
        CustomEvent: class { constructor(t) { this.type = t; } },
      });
      await flush();
      assert.equal(new URL(astralResultAnchor.href).searchParams.get("return_tag"), astralTag);
    }

    // Reset refDiffAcct back to unmarked submitted so manual-entry.js auto-reconcile is also verified:
    const rawRestoredB = JSON.parse(hConf.window.localStorage.getItem(hConf.window.TicketboxManualDrafts.key(refDiffAcct)));
    delete rawRestoredB.serverResult;
    rawRestoredB.phase = "submitted";
    hConf.window.localStorage.setItem(hConf.window.TicketboxManualDrafts.key(refDiffAcct), JSON.stringify(rawRestoredB));

    // Reconcile on manual-entry.js requires exact checkedValues for conflict too (missing checkedValues -> unproven):
    hConf.window.location.hash = "#manual-" + refDiffAcct;
    hConf.window.listeners.hashchange();
    await flush();
    hConf.state.resolveBody(
      `<div data-manual-draft-ack='${JSON.stringify({ clientRef: refDiffAcct, scope: hConf.scope })}' data-manual-receipt-check='${JSON.stringify({ status: "conflict" })}'></div>`
    );
    await flush();
    assert.equal(hConf.window.TicketboxManualDrafts.read(refDiffAcct).serverResult, undefined);

    hConf.window.location.hash = "#manual-" + hConf.refA;
    hConf.window.listeners.hashchange();
    await flush();
    hConf.window.location.hash = "#manual-" + refDiffAcct;
    hConf.window.listeners.hashchange();
    await flush();
    const expectedBSerialized = JSON.stringify(hConf.window.TicketboxManualDrafts.read(refDiffAcct).values);
    hConf.state.resolveBody(
      `<div data-manual-draft-ack='${JSON.stringify({ clientRef: refDiffAcct, scope: hConf.scope })}' data-manual-receipt-check='${JSON.stringify({ status: "conflict", checkedValues: expectedBSerialized })}'></div>`
    );
    await flush();
    assert.equal(hConf.window.TicketboxManualDrafts.read(refDiffAcct).serverResult, "conflict");
    assert.equal(JSON.parse(hConf.window.TicketboxManualDrafts.read(refDiffAcct).values.funding_json)[0].account_public_id, "acc_b");

    // R17-B2 + R17-N1 + R19-B1: Non-conflict blocked draft reopens as submitted, preserves draft when checkedValues is
    // missing, empty, or mismatched, and ONLY retires + populates detail link when checkedValues === expectedSerialized!
    const refTransient = "8".repeat(32);
    hConf.window.TicketboxManualDrafts.save(hConf.scope, refTransient, "blocked", {
      amount_major: "18.50", currency_code: "CNY", home_currency_code: "CNY",
      merchant: "茶馆", category: "餐饮", spent_at: "2026-10-08T12:00", note: "",
    });
    const expectedTransientSerialized = JSON.stringify(hConf.window.TicketboxManualDrafts.read(refTransient).values);
    for (const incompleteCheck of [
      { status: "matched" },
      { status: "matched", checkedValues: "" },
      { status: "matched", checkedValues: JSON.stringify({ amount_major: "999.00" }) },
    ]) {
      hConf.window.location.hash = "#manual-" + hConf.refA;
      hConf.window.listeners.hashchange();
      await flush();
      const callsBefore = hConf.state.fetchCalls;
      hConf.window.location.hash = "#manual-" + refTransient;
      hConf.window.listeners.hashchange();
      await flush();
      assert.equal(hConf.state.fetchCalls, callsBefore + 1);
      hConf.state.resolveBody(
        `<div data-manual-draft-ack='${JSON.stringify({ clientRef: refTransient, scope: hConf.scope })}' data-manual-receipt-check='${JSON.stringify(incompleteCheck)}'><strong class="money-value">18.50</strong></div>`
      );
      await flush();
      assert.notEqual(hConf.window.TicketboxManualDrafts.read(refTransient), null);
      assert.equal(hConf.savedBanner.hidden, true);
    }

    hConf.window.location.hash = "#manual-" + hConf.refA;
    hConf.window.listeners.hashchange();
    await flush();
    const callsBeforeExact = hConf.state.fetchCalls;
    hConf.window.location.hash = "#manual-" + refTransient;
    hConf.window.listeners.hashchange();
    await flush();
    assert.equal(hConf.state.fetchCalls, callsBeforeExact + 1);
    hConf.state.resolveBody(
      `<a class="product-entry" href="/web/expenses/41/edit?ledger_id=ldg">外侧干扰链接</a><section data-manual-result-surface><div data-manual-draft-ack='${JSON.stringify({ clientRef: refTransient, scope: hConf.scope })}' data-manual-receipt-check='${JSON.stringify({ status: "matched", checkedValues: expectedTransientSerialized })}'><strong class="money-value">18.50</strong><a class="product-entry" data-manual-result-detail href="/web/expenses/77/edit?ledger_id=ldg">查看当前账单</a></div></section>`
    );
    await flush();
    assert.equal(hConf.window.TicketboxManualDrafts.read(refTransient), null);
    assert.equal(hConf.savedBanner.hidden, false);
    assert.equal(hConf.savedBanner.querySelector("[data-manual-saved-link]").hidden, false);
    assert.equal(hConf.savedBanner.querySelector("[data-manual-saved-link]").href, "/web/expenses/77/edit?ledger_id=ldg");
  }

  async function verifyRecurringLostAckReconcileParity() {
    const seriesUuid = "11111111-2222-4333-8444-555555555555";
    const refSecond = "c".repeat(32);
    const hRec = makeManualHarness({ skipAutoMount: true });
    hRec.elements.ledger_id = { name: "ledger_id", value: "ldg", tagName: "INPUT" };
    hRec.elements.return_to = { name: "return_to", value: "recurring_occurrence", tagName: "INPUT", disabled: false, readOnly: false, addEventListener() {} };
    hRec.elements.return_recurring_public_id = { name: "return_recurring_public_id", value: seriesUuid, tagName: "INPUT", disabled: false, readOnly: false, addEventListener() {} };
    hRec.elements.return_month = { name: "return_month", value: "2026-08", tagName: "INPUT", disabled: false, readOnly: false, addEventListener() {} };
    hRec.elements.return_payment_expense_id = { name: "return_payment_expense_id", value: "41", tagName: "INPUT", disabled: false, readOnly: false, addEventListener() {} };
    hRec.elements.funding_json = { name: "funding_json", value: "[]", tagName: "INPUT", disabled: false, readOnly: false, addEventListener() {} };
    const fundingEditorNode = { dataset: { accounts: JSON.stringify([{ public_id: "acc_cny", name: "招行卡", currency_code: "CNY", row_version: 7, archived: false, credit_kind: "" }]) } };
    const origQuery = hRec.form.querySelector.bind(hRec.form);
    hRec.form.querySelector = sel => (sel === "[data-funding-editor]" ? fundingEditorNode : origQuery(sel));
    hRec.elements.merchant.value = "海外订阅";
    hRec.elements.currency_code.value = "USD";
    hRec.elements.amount_major.value = "20.00";
    hRec.elements.category.value = "其他";
    const topAnchor = { href: `/web/recurring/${seriesUuid}/occurrence?ledger_id=ldg&month=2026-08&payment_id=41` };
    const topLabel = { closest: sel => (sel === "a" ? topAnchor : null) };
    let replacedUrl = "";
    hRec.window.history = { replaceState: (_s, _t, u) => { replacedUrl = String(u); } };
    const submittedFunding = JSON.stringify([{
      component_id: "11111111-1111-4111-8111-222222222222", account_public_id: "acc_cny", account_row_version: 6,
      account_currency: "CNY", account_name: "招行卡", expense_currency: "CNY", expense_amount: "12.00", account_amount: "12.00",
    }]);
    hRec.window.TicketboxManualDrafts.save(hRec.scope, refSecond, "submitted", {
      amount_major: "12.00", currency_code: "CNY", home_currency_code: "CNY",
      merchant: "实际门店", category: "通勤", spent_at: "2026-08-16T10:00", note: "",
      funding_json: submittedFunding,
      return_to: "recurring_occurrence", return_recurring_public_id: seriesUuid,
      return_month: "2026-08", return_payment_expense_id: "41",
    }, "", "continue");
    const expectedSecondSerialized = JSON.stringify(hRec.window.TicketboxManualDrafts.read(refSecond).values);
    const liveCheckAccounts = [{ public_id: "acc_cny", name: "招行卡", currency_code: "CNY", row_version: 9, archived: false, credit_kind: "" }];
    hRec.window.fetch = async () => ({
      ok: true,
      text: async () => `<div data-manual-draft-ack='${JSON.stringify({ clientRef: refSecond, scope: hRec.scope, originalTarget: { expenseId: 42, rowVersion: 1 } })}' data-manual-receipt-check='${JSON.stringify({ status: "matched", checkedValues: expectedSecondSerialized, fundingAccounts: liveCheckAccounts })}'><strong class="money-value">12.00 CNY</strong></div>`,
    });
    hRec.window.location.href = `https://ticketbox.test/web/expenses/new?ledger_id=ldg&return_to=recurring_occurrence&return_recurring_public_id=${seriesUuid}&return_month=2026-08&return_payment_expense_id=41#manual-${refSecond}`;
    hRec.window.location.hash = "#manual-" + refSecond;
    vm.runInNewContext(manualSrc, {
      window: hRec.window,
      document: {
        querySelector: sel => {
          if (sel === "[data-task-return-label]") return topLabel;
          if (sel.includes("scope")) return hRec.form;
          if (sel.includes("actions")) return hRec.actions;
          if (sel.includes("saved-banner")) return hRec.savedBanner;
          if (sel.includes("manual-error")) return hRec.errorBox;
          return hRec.shelf;
        },
        createElement: () => ({ textContent: "", dataset: {}, append() {}, setAttribute() {}, closest: () => null }),
      },
      URL,
      CustomEvent: class { constructor(t) { this.type = t; } },
    });
    await flush();
    assert.equal(hRec.window.TicketboxManualDrafts.read(refSecond), null);
    assert.equal(hRec.elements.merchant.value, "实际门店");
    assert.equal(hRec.elements.currency_code.value, "CNY");
    assert.equal(hRec.elements.category.value, "通勤");
    assert.equal(hRec.elements.amount_major.value, "");
    const carriedParts = JSON.parse(hRec.elements.funding_json.value);
    assert.equal(carriedParts.length, 1);
    assert.equal(carriedParts[0].account_public_id, "acc_cny");
    assert.equal(carriedParts[0].account_row_version, 9);
    assert.equal(carriedParts[0].expense_amount, "");
    assert.equal(carriedParts[0].account_amount, "");
    assert.equal(hRec.elements.return_payment_expense_id.value, "42");
    assert.ok(topAnchor.href.includes("payment_id=42") && !topAnchor.href.includes("payment_id=41"));
    assert.ok(replacedUrl.includes("return_payment_expense_id=42") && replacedUrl.includes("carried_currency=CNY"));
    assert.ok(replacedUrl.includes("carried_account=acc_cny"));

    // R31-B2 + R32-A2: Normal single-submit ("记下这笔支出", afterSave === "") lost reply restores nativeValues,
    // strips carried_* params, and updates recurring return_payment_expense_id in replacedUrl:
    const refSingle = "d".repeat(32);
    const hSingle = makeManualHarness({ skipAutoMount: true });
    hSingle.elements.ledger_id = { name: "ledger_id", value: "ldg", tagName: "INPUT" };
    hSingle.elements.return_to = { name: "return_to", value: "recurring_occurrence", tagName: "INPUT", disabled: false, readOnly: false, addEventListener() {} };
    hSingle.elements.return_recurring_public_id = { name: "return_recurring_public_id", value: seriesUuid, tagName: "INPUT", disabled: false, readOnly: false, addEventListener() {} };
    hSingle.elements.return_month = { name: "return_month", value: "2026-08", tagName: "INPUT", disabled: false, readOnly: false, addEventListener() {} };
    hSingle.elements.return_payment_expense_id = { name: "return_payment_expense_id", value: "41", tagName: "INPUT", disabled: false, readOnly: false, addEventListener() {} };
    hSingle.elements.funding_json = { name: "funding_json", value: "[]", tagName: "INPUT", disabled: false, readOnly: false, addEventListener() {} };
    let singleReplacedUrl = "";
    hSingle.window.history = { replaceState: (_s, _t, u) => { singleReplacedUrl = String(u); } };
    hSingle.elements.merchant.value = "";
    hSingle.elements.category.value = "其他";
    hSingle.window.TicketboxManualDrafts.save(hSingle.scope, refSingle, "submitted", {
      amount_major: "26.00", currency_code: "CNY", home_currency_code: "CNY",
      merchant: "全家便利店", category: "餐饮", spent_at: "2026-08-16T12:00", note: "",
      return_to: "recurring_occurrence", return_recurring_public_id: seriesUuid,
      return_month: "2026-08", return_payment_expense_id: "41",
    });
    const singleSerialized = JSON.stringify(hSingle.window.TicketboxManualDrafts.read(refSingle).values);
    hSingle.window.fetch = async () => ({
      ok: true,
      text: async () => `<div data-manual-draft-ack='${JSON.stringify({ clientRef: refSingle, scope: hSingle.scope, originalTarget: { expenseId: 50, rowVersion: 1 } })}' data-manual-receipt-check='${JSON.stringify({ status: "matched", checkedValues: singleSerialized })}'><strong class="money-value">26.00 CNY</strong></div>`,
    });
    hSingle.window.location.href = `https://ticketbox.test/web/expenses/new?ledger_id=ldg&return_to=recurring_occurrence&return_recurring_public_id=${seriesUuid}&return_month=2026-08&return_payment_expense_id=41&carried_merchant=%E6%97%A7%E5%BA%97&carried_account=acc_cny#manual-${refSingle}`;
    hSingle.window.location.hash = "#manual-" + refSingle;
    vm.runInNewContext(manualSrc, {
      window: hSingle.window,
      document: {
        querySelector: sel => (
          sel.includes("scope") ? hSingle.form : sel.includes("actions") ? hSingle.actions :
          sel.includes("saved-banner") ? hSingle.savedBanner : sel.includes("manual-error") ? hSingle.errorBox : hSingle.shelf
        ),
        createElement: () => ({ textContent: "", dataset: {}, append() {}, setAttribute() {}, closest: () => null }),
      },
      URL,
      CustomEvent: class { constructor(t) { this.type = t; } },
    });
    await flush();
    assert.equal(hSingle.window.TicketboxManualDrafts.read(refSingle), null);
    assert.equal(hSingle.elements.merchant.value, "");
    assert.equal(hSingle.elements.category.value, "其他");
    assert.equal(hSingle.elements.funding_json.value, "[]");
    assert.equal(hSingle.elements.return_payment_expense_id.value, "50");
    assert.ok(singleReplacedUrl.includes("return_payment_expense_id=50") && !singleReplacedUrl.includes("return_payment_expense_id=41"));
    assert.ok(!singleReplacedUrl.includes("carried_"));
    return replacedUrl;
  }

  async function verifyRound32FactSurfaceAndReopenParity(reconciledContinueUrl) {
    // R32-A3: Reopening reconciledContinueUrl BEFORE typing hydrates carried_account with live row_version & blank amounts:
    const hReopen = makeManualHarness({ skipAutoMount: true });
    hReopen.elements.currency_code.value = "CNY";
    hReopen.elements.amount_major.value = "";
    hReopen.elements.funding_json = { name: "funding_json", value: "[]", tagName: "INPUT", disabled: false, readOnly: false, addEventListener() {} };
    const reopenEditor = {
      dataset: {
        accounts: JSON.stringify([{ public_id: "acc_cny", name: "招行卡", currency_code: "CNY", row_version: 9, archived: false, credit_kind: "" }]),
      },
    };
    const origReopenQ = hReopen.form.querySelector.bind(hReopen.form);
    hReopen.form.querySelector = sel => (sel === "[data-funding-editor]" ? reopenEditor : origReopenQ(sel));
    hReopen.window.location.href = "https://ticketbox.test" + reconciledContinueUrl;
    hReopen.window.location.hash = "";
    vm.runInNewContext(manualSrc, {
      window: hReopen.window,
      document: {
        querySelector: sel => (sel.includes("scope") ? hReopen.form : hReopen.shelf),
        createElement: () => ({ textContent: "", dataset: {}, append() {}, setAttribute() {}, closest: () => null }),
      },
      URL,
      CustomEvent: class { constructor(t) { this.type = t; } },
    });
    await flush();
    const reopenedFunding = JSON.parse(hReopen.elements.funding_json.value);
    assert.equal(reopenedFunding.length, 1);
    assert.equal(reopenedFunding[0].account_public_id, "acc_cny");
    assert.equal(reopenedFunding[0].account_row_version, 9);
    assert.equal(reopenedFunding[0].expense_amount, "");
    assert.equal(reopenedFunding[0].account_amount, "");

    // R32-A1: manual-draft-ack.js running on expense_fact.html (/web/expenses/42/edit) NEVER rewrites "付款来源" link:
    const refFact = "e".repeat(32);
    const hFact = makeManualHarness({ skipAutoMount: true });
    hFact.window.TicketboxManualDrafts.save(hFact.scope, refFact, "submitted", {
      amount_major: "42.00", currency_code: "CNY", home_currency_code: "CNY",
      merchant: "详情页书店", category: "购物", spent_at: "2026-08-16T15:00", note: "",
    });
    const factSerialized = JSON.stringify(hFact.window.TicketboxManualDrafts.read(refFact).values);
    const fundingEntry = { href: "/web/expenses/42/funding?ledger_id=ldg" };
    const factAckAttr = JSON.stringify({ clientRef: refFact, scope: hFact.scope, originalTarget: { expenseId: 42, rowVersion: 1 } });
    const factCheckAttr = JSON.stringify({ status: "unproven", verifyHref: "https://ticketbox.test/web/expenses/new/result?ledger_id=ldg", checkedValues: "" });
    const factAckNode = {
      getAttribute: k => (k === "data-manual-draft-ack" ? factAckAttr : null),
      querySelector: () => null,
    };
    const factCheckNode = { getAttribute: k => (k === "data-manual-receipt-check" ? factCheckAttr : null) };
    const matchedPostHtml = `<section data-manual-result-surface><span data-manual-receipt-check='${JSON.stringify({ status: "matched", checkedValues: factSerialized, returnHref: "/web/confirmed?ledger_id=ldg" })}'></span><a class="product-entry" data-manual-result-detail href="/web/expenses/42/edit?ledger_id=ldg">查看当前账单</a></section>`;
    vm.runInNewContext(ackSrc, {
      window: {
        ...hFact.window,
        DOMParser: class {
          parseFromString() {
            return {
              querySelector: sel => {
                if (sel === "[data-manual-receipt-check]") {
                  return { getAttribute: () => JSON.stringify({ status: "matched", checkedValues: factSerialized, returnHref: "/web/confirmed?ledger_id=ldg" }) };
                }
                if (sel === "[data-manual-result-detail]") {
                  return { getAttribute: () => "/web/expenses/42/edit?ledger_id=ldg" };
                }
                return null;
              },
            };
          }
        },
        fetch: async () => ({ ok: true, status: 200, text: async () => matchedPostHtml }),
        TicketboxManualOriginal: { handoff: async () => "" },
        TicketboxDraftFiles: { remove: async () => {} },
      },
      document: {
        querySelector: sel => {
          if (sel === "[data-manual-draft-ack]") return factAckNode;
          if (sel === "[data-manual-receipt-check]") return factCheckNode;
          if (sel === "a.product-entry[href*='/web/expenses/']") return fundingEntry;
          return null;
        },
      },
      URL,
    });
    await flush();
    assert.equal(hFact.window.TicketboxManualDrafts.read(refFact), null);
    assert.equal(fundingEntry.href, "/web/expenses/42/funding?ledger_id=ldg");
  }

  async function verifyRound33ManualRetryAndScopedSurfaceParity() {
    // R33-B1 (a): Clicking primary "继续原提交" after lost-reply continue replays idempotent JSON continue
    // instead of falling back to single-save redirect:
    const hRetry = makeManualHarness({});
    await flush();
    const refRetry = hRetry.elements.client_ref.value;
    hRetry.elements.merchant.value = "连记重试茶馆";
    hRetry.elements.amount_major.value = "22.00";
    hRetry.elements.category.value = "餐饮";
    let fetchCalls = 0;
    let lastAfterSave = "";
    const nextRefFromRetry = "f".repeat(32);
    hRetry.window.FormData = class {
      constructor() { this.map = new Map([["client_ref", refRetry]]); }
      set(k, v) { this.map.set(k, String(v)); }
      get(k) { return this.map.get(k); }
    };
    hRetry.window.fetch = async (_u, init) => {
      fetchCalls += 1;
      lastAfterSave = init?.body?.get("after_save") || "";
      if (fetchCalls === 1) throw new TypeError("lost_continue_reply");
      return {
        ok: true,
        status: 200,
        json: async () => ({
          ack: { clientRef: refRetry, scope: hRetry.scope, originalTarget: { expenseId: 88, rowVersion: 1 } },
          next_client_ref: nextRefFromRetry,
          continue_href: "/web/expenses/new?ledger_id=ldg&carried_currency=CNY&carried_merchant=%E8%BF%9E%E8%AE%B0%E9%87%8D%E8%AF%95%E8%8C%B6%E9%A6%86",
          return_href: "/web/confirmed?ledger_id=ldg",
          return_payment_expense_id: "",
          spent_at: "2026-10-08T12:05",
          user_local_date: "2026-10-08",
          time_form: null,
          funding_accounts: [],
          recent_merchants: [],
          saved_summary: "22.00 CNY · 连记重试茶馆",
          detail_href: "/web/expenses/88/edit?ledger_id=ldg",
        }),
      };
    };
    hRetry.window.history = { replaceState() {} };
    hRetry.window.setTimeout = fn => fn();
    const firstEv = { submitter: hRetry.continueBtn, preventDefault() { this.prevented = true; } };
    hRetry.form.listeners.submit(firstEv);
    await flush();
    assert.equal(firstEv.prevented, true);
    assert.equal(hRetry.form.dataset.manualDraftState, "submitted");
    assert.equal(hRetry.continueBtn.hidden, true);
    assert.equal(hRetry.window.TicketboxManualDrafts.read(refRetry).afterSave, "continue");

    const retryEv = { submitter: hRetry.submit, preventDefault() { this.prevented = true; } };
    hRetry.form.listeners.submit(retryEv);
    await flush();
    assert.equal(retryEv.prevented, true);
    assert.equal(fetchCalls, 2);
    assert.equal(lastAfterSave, "continue");
    assert.equal(hRetry.window.TicketboxManualDrafts.read(refRetry), null);
    assert.equal(hRetry.elements.client_ref.value, nextRefFromRetry);
    assert.equal(hRetry.elements.merchant.value, "连记重试茶馆");
    assert.equal(hRetry.elements.amount_major.value, "");
    assert.equal(hRetry.savedBanner.hidden, false);

    // R33-B1 (b): Native fallback (when fetch is unavailable) injects hidden after_save=continue ONLY for continue drafts:
    delete hRetry.window.fetch;
    let appendedInput = null;
    hRetry.form.appendChild = node => { hRetry.elements[node.name] = node; appendedInput = node; };
    const refNativeCont = "9".repeat(32);
    hRetry.window.TicketboxManualDrafts.save(hRetry.scope, refNativeCont, "submitted", {
      amount_major: "15.00", currency_code: "CNY", home_currency_code: "CNY",
      merchant: "无Fetch连记店", category: "购物", spent_at: "2026-10-08T13:00", note: "",
    }, "", "continue");
    hRetry.window.location.href = "https://ticketbox.test/web/expenses/new#manual-" + refNativeCont;
    hRetry.window.location.hash = "#manual-" + refNativeCont;
    hRetry.window.listeners.hashchange();
    await flush();
    const nativeRetryEv = { submitter: hRetry.submit, preventDefault() { this.prevented = true; } };
    hRetry.form.listeners.submit(nativeRetryEv);
    assert.equal(Boolean(nativeRetryEv.prevented), false);
    assert.ok(appendedInput && appendedInput.name === "after_save" && appendedInput.value === "continue" && !appendedInput.disabled);

    // R33-B2: syncResultDetailHref queries strictly inside surfaceRoot, leaving outside [data-manual-result-detail] untouched:
    const refScoped = "8".repeat(32);
    const hScoped = makeManualHarness({ skipAutoMount: true });
    hScoped.window.TicketboxManualDrafts.save(hScoped.scope, refScoped, "submitted", {
      amount_major: "31.00", currency_code: "CNY", home_currency_code: "CNY",
      merchant: "容器边界店", category: "餐饮", spent_at: "2026-10-08T14:00", note: "",
    });
    const scopedSerialized = JSON.stringify(hScoped.window.TicketboxManualDrafts.read(refScoped).values);
    const outsideDetail = { href: "/outside/must-stay-untouched" };
    const insideDetail = { href: "/web/expenses/41/edit?ledger_id=ldg" };
    const surfaceNode = {
      dataset: {},
      querySelector: sel => (sel === "[data-manual-result-detail]" ? insideDetail : null),
    };
    const headingNode = { textContent: "当前草稿尚未核实保存结果" };
    const markNode = { hidden: true };
    const primaryNode = { href: "/web/confirmed", textContent: "返回原稿", classList: { toggle() {} } };
    const scopedAck = { getAttribute: () => JSON.stringify({ clientRef: refScoped, scope: hScoped.scope }), querySelector: () => null };
    const scopedCheck = { getAttribute: () => JSON.stringify({ status: "unproven", verifyHref: "https://ticketbox.test/web/expenses/new/result?ledger_id=ldg", checkedValues: "" }) };
    vm.runInNewContext(ackSrc, {
      window: {
        ...hScoped.window,
        DOMParser: class {
          parseFromString() {
            const innerCheck = { getAttribute: () => JSON.stringify({ status: "matched", checkedValues: scopedSerialized, returnHref: "/web/confirmed?ledger_id=ldg" }) };
            const innerDetail = { getAttribute: () => "/web/expenses/99/edit?ledger_id=ldg" };
            const innerSurface = { querySelector: sel => (sel === "[data-manual-result-detail]" ? innerDetail : null) };
            return {
              querySelector: sel => (
                sel === "[data-manual-receipt-check]" ? innerCheck :
                sel === "[data-manual-result-surface]" ? innerSurface :
                sel === "[data-manual-result-detail]" ? { getAttribute: () => "/wrong/outside" } : null
              ),
            };
          }
        },
        fetch: async () => ({ ok: true, status: 200, text: async () => "<section></section>" }),
        TicketboxManualOriginal: { handoff: async () => "" },
        TicketboxDraftFiles: { remove: async () => {} },
      },
      document: {
        querySelector: sel => {
          if (sel === "[data-manual-draft-ack]") return scopedAck;
          if (sel === "[data-manual-receipt-check]") return scopedCheck;
          if (sel === "[data-manual-result-surface]") return surfaceNode;
          if (sel === "[data-manual-result-heading]") return headingNode;
          if (sel === "[data-manual-result-mark]") return markNode;
          if (sel === "[data-manual-result-primary-action]") return primaryNode;
          if (sel === "[data-manual-result-detail]") return outsideDetail;
          return null;
        },
      },
      URL,
    });
    await flush();
    assert.equal(outsideDetail.href, "/outside/must-stay-untouched");
    assert.equal(insideDetail.href, "/web/expenses/99/edit?ledger_id=ldg");
  }

  async function verifyRound34StorageAndSurfaceBoundaries() {
    // R34-B1: Submitted manual retry hitting storage failure keeps financial fields readOnly=true & allows subsequent retry:
    const hLockRetry = makeManualHarness({ throwOnPersist: true });
    await flush();
    const refLock = hLockRetry.elements.client_ref.value;
    hLockRetry.elements.amount_major.value = "18.50";
    hLockRetry.window.FormData = class {
      constructor() { this.map = new Map([["client_ref", refLock]]); }
      set(k, v) { this.map.set(k, String(v)); }
      get(k) { return this.map.get(k); }
    };
    let lockFetchCount = 0;
    hLockRetry.window.fetch = async () => {
      lockFetchCount += 1;
      throw new TypeError("drop_first_reply");
    };
    hLockRetry.form.listeners.submit({ submitter: hLockRetry.continueBtn, preventDefault() {} });
    await flush();
    assert.equal(hLockRetry.form.dataset.manualDraftState, "submitted");
    assert.equal(hLockRetry.elements.amount_major.readOnly, true);
    hLockRetry.state.allowThrow = true;
    hLockRetry.form.listeners.submit({ submitter: hLockRetry.submit, preventDefault() {} });
    await flush();
    assert.equal(lockFetchCount, 1);
    assert.equal(hLockRetry.form.dataset.manualDraftState, "submitted");
    assert.equal(hLockRetry.elements.amount_major.readOnly, true);
    assert.equal(hLockRetry.submit.disabled, false);
    assert.equal(hLockRetry.continueBtn.hidden, true);

    // R34-B2: With RadioNodeList semantics (template <button name="after_save"> + appended hidden input),
    // failed/prior native continue followed by normal "记下这笔支出" leaves ZERO enabled hidden after_save inputs:
    const hRadio = makeManualHarness({ throwOnPersist: true });
    await flush();
    delete hRadio.window.fetch;
    const attachedHidden = [];
    const origNamed = hRadio.form.elements.namedItem.bind(hRadio.form.elements);
    hRadio.form.appendChild = node => {
      node.remove = () => {
        const idx = attachedHidden.indexOf(node);
        if (idx >= 0) attachedHidden.splice(idx, 1);
      };
      attachedHidden.push(node);
    };
    hRadio.form.elements.namedItem = name => {
      if (name === "after_save") {
        const all = [hRadio.continueBtn, ...attachedHidden.filter(n => n.name === "after_save")];
        return all.length > 1 ? all : all[0];
      }
      return origNamed(name);
    };
    hRadio.state.allowThrow = true;
    const failContEv = { submitter: hRadio.continueBtn, preventDefault() { this.prevented = true; } };
    hRadio.form.listeners.submit(failContEv);
    assert.equal(failContEv.prevented, true);
    assert.equal(attachedHidden.filter(n => !n.disabled).length, 0);
    hRadio.state.allowThrow = false;
    const okContEv = { submitter: hRadio.continueBtn, preventDefault() { this.prevented = true; } };
    hRadio.form.listeners.submit(okContEv);
    assert.equal(attachedHidden.filter(n => n.name === "after_save" && !n.disabled && n.value === "continue").length, 1);

    const hRadio2 = makeManualHarness({});
    await flush();
    delete hRadio2.window.fetch;
    const attached2 = [];
    const origNamed2 = hRadio2.form.elements.namedItem.bind(hRadio2.form.elements);
    hRadio2.form.appendChild = node => {
      node.remove = () => {
        const idx = attached2.indexOf(node);
        if (idx >= 0) attached2.splice(idx, 1);
      };
      attached2.push(node);
    };
    hRadio2.form.elements.namedItem = name => {
      if (name === "after_save") {
        const all = [hRadio2.continueBtn, ...attached2.filter(n => n.name === "after_save")];
        return all.length > 1 ? all : all[0];
      }
      return origNamed2(name);
    };
    const singleSaveEv = { submitter: hRadio2.submit, preventDefault() { this.prevented = true; } };
    hRadio2.form.listeners.submit(singleSaveEv);
    assert.equal(Boolean(singleSaveEv.prevented), false);
    assert.equal(attached2.filter(n => !n.disabled).length, 0);

    // R34-B3: Matched verification response WITHOUT [data-manual-result-surface] does NOT read outside [data-manual-result-detail]:
    const refNoSurf = "7".repeat(32);
    const hNoSurf = makeManualHarness({ skipAutoMount: true });
    hNoSurf.window.TicketboxManualDrafts.save(hNoSurf.scope, refNoSurf, "submitted", {
      amount_major: "42.00", currency_code: "CNY", home_currency_code: "CNY",
      merchant: "缺省容器保护店", category: "餐饮", spent_at: "2026-10-08T15:00", note: "",
    });
    const noSurfSerialized = JSON.stringify(hNoSurf.window.TicketboxManualDrafts.read(refNoSurf).values);
    const preservedInsideDetail = { href: "/web/expenses/42/edit?ledger_id=ldg" };
    const noSurfPageSurface = {
      dataset: {},
      querySelector: sel => (sel === "[data-manual-result-detail]" ? preservedInsideDetail : null),
    };
    vm.runInNewContext(ackSrc, {
      window: {
        ...hNoSurf.window,
        DOMParser: class {
          parseFromString() {
            const innerCheck = { getAttribute: () => JSON.stringify({ status: "matched", checkedValues: noSurfSerialized, returnHref: "/web/confirmed?ledger_id=ldg" }) };
            return {
              querySelector: sel => (
                sel === "[data-manual-receipt-check]" ? innerCheck :
                sel === "[data-manual-result-surface]" ? null :
                sel === "[data-manual-result-detail]" ? { getAttribute: () => "/web/expenses/41/edit?ledger_id=ldg" } : null
              ),
            };
          }
        },
        fetch: async () => ({ ok: true, status: 200, text: async () => "<div></div>" }),
        TicketboxManualOriginal: { handoff: async () => "" },
        TicketboxDraftFiles: { remove: async () => {} },
      },
      document: {
        querySelector: sel => {
          if (sel === "[data-manual-draft-ack]") return { getAttribute: () => JSON.stringify({ clientRef: refNoSurf, scope: hNoSurf.scope }), querySelector: () => null };
          if (sel === "[data-manual-receipt-check]") return { getAttribute: () => JSON.stringify({ status: "unproven", verifyHref: "https://ticketbox.test/web/expenses/new/result?ledger_id=ldg", checkedValues: "" }) };
          if (sel === "[data-manual-result-surface]") return noSurfPageSurface;
          if (sel === "[data-manual-result-heading]") return { textContent: "当前草稿尚未核实保存结果" };
          if (sel === "[data-manual-result-mark]") return { hidden: true };
          if (sel === "[data-manual-result-primary-action]") return { href: "/web/confirmed", textContent: "返回原稿", classList: { toggle() {} } };
          return null;
        },
      },
      URL,
    });
    await flush();
    assert.equal(preservedInsideDetail.href, "/web/expenses/42/edit?ledger_id=ldg");
  }

  async function verifyRound35NativeSubmittedRetryLocks() {
    // R35-A1 / R35-B1 (a): Normal single-save submitted draft hitting storage error on "继续原提交" keeps
    // currency_code + time selects disabled and manualDraftState="submitted", then submits CNY cleanly on recovery:
    const hSubSingle = makeManualHarness({ throwOnPersist: true, withTimeFields: true });
    await flush();
    const refSubSingle = "6".repeat(32);
    hSubSingle.window.TicketboxManualDrafts.save(hSubSingle.scope, refSubSingle, "submitted", {
      amount_major: "18.50", currency_code: "CNY", home_currency_code: "CNY",
      merchant: "普通已提店", category: "餐饮", spent_at: "2026-10-08T12:00", note: "",
      time_precision: "date_only", calendar_revision: "1", user_local_date: "2026-11-27",
      source_timezone: "UTC", source_utc_offset_seconds: "0", accounting_date: "2026-11-27",
    });
    hSubSingle.window.location.href = "https://ticketbox.test/web/expenses/new#manual-" + refSubSingle;
    hSubSingle.window.location.hash = "#manual-" + refSubSingle;
    hSubSingle.window.listeners.hashchange();
    await flush();
    assert.equal(hSubSingle.form.dataset.manualDraftState, "submitted");
    assert.equal(hSubSingle.elements.currency_code.disabled, true);
    assert.equal(hSubSingle.elements.time_precision.disabled, true);
    assert.equal(hSubSingle.elements.source_utc_offset_seconds.disabled, true);

    hSubSingle.state.allowThrow = true;
    const failSingleRetry = { submitter: hSubSingle.submit, preventDefault() { this.prevented = true; } };
    hSubSingle.form.listeners.submit(failSingleRetry);
    assert.equal(failSingleRetry.prevented, true);
    assert.equal(hSubSingle.form.dataset.manualDraftState, "submitted");
    assert.equal(hSubSingle.elements.amount_major.readOnly, true);
    assert.equal(hSubSingle.elements.currency_code.disabled, true);
    assert.equal(hSubSingle.elements.time_precision.disabled, true);
    assert.equal(hSubSingle.elements.source_utc_offset_seconds.disabled, true);
    assert.equal(hSubSingle.submit.disabled, false);

    hSubSingle.state.allowThrow = false;
    const okSingleRetry = { submitter: hSubSingle.submit, preventDefault() { this.prevented = true; } };
    hSubSingle.form.listeners.submit(okSingleRetry);
    assert.equal(Boolean(okSingleRetry.prevented), false);
    assert.equal(hSubSingle.elements.client_ref.value, refSubSingle);
    assert.equal(hSubSingle.elements.currency_code.disabled, false);
    assert.equal(hSubSingle.elements.currency_code.value, "CNY");

    // R35-A1 / R35-B1 (b): No-fetch continue submitted draft hitting storage error ALSO keeps selects disabled,
    // while initial editing draft hitting storage error stays editable:
    const hSubNoFetch = makeManualHarness({ throwOnPersist: true, withTimeFields: true });
    await flush();
    delete hSubNoFetch.window.fetch;
    hSubNoFetch.state.allowThrow = true;
    const failInitialEdit = { submitter: hSubNoFetch.submit, preventDefault() { this.prevented = true; } };
    hSubNoFetch.form.listeners.submit(failInitialEdit);
    assert.equal(failInitialEdit.prevented, true);
    assert.equal(hSubNoFetch.form.dataset.manualDraftState, "storage-error");
    assert.equal(hSubNoFetch.elements.currency_code.disabled, false);
    assert.equal(hSubNoFetch.elements.amount_major.readOnly, false);

    hSubNoFetch.state.allowThrow = false;
    const refNoFetchCont = "5".repeat(32);
    hSubNoFetch.window.TicketboxManualDrafts.save(hSubNoFetch.scope, refNoFetchCont, "submitted", {
      amount_major: "29.00", currency_code: "CNY", home_currency_code: "CNY",
      merchant: "无Fetch已提店", category: "办公", spent_at: "2026-10-08T16:00", note: "",
      time_precision: "date_only", calendar_revision: "1", user_local_date: "2026-11-27",
      source_timezone: "UTC", source_utc_offset_seconds: "0", accounting_date: "2026-11-27",
    }, "", "continue");
    hSubNoFetch.window.location.href = "https://ticketbox.test/web/expenses/new#manual-" + refNoFetchCont;
    hSubNoFetch.window.location.hash = "#manual-" + refNoFetchCont;
    hSubNoFetch.window.listeners.hashchange();
    await flush();
    hSubNoFetch.state.allowThrow = true;
    const failNoFetchCont = { submitter: hSubNoFetch.submit, preventDefault() { this.prevented = true; } };
    hSubNoFetch.form.listeners.submit(failNoFetchCont);
    assert.equal(failNoFetchCont.prevented, true);
    assert.equal(hSubNoFetch.form.dataset.manualDraftState, "submitted");
    assert.equal(hSubNoFetch.elements.currency_code.disabled, true);
    assert.equal(hSubNoFetch.elements.time_precision.disabled, true);
    assert.equal(hSubNoFetch.elements.source_utc_offset_seconds.disabled, true);
    assert.equal(hSubNoFetch.submit.disabled, false);
  }

  function attachHtmlSelectSemantics(selectControl, initialValues) {
    const opts = initialValues.map(v => ({ value: v, textContent: v, dataset: {}, remove() {} }));
    let selectedIndex = opts.length ? 0 : -1;
    Object.defineProperty(selectControl, "options", { get: () => opts });
    Object.defineProperty(selectControl, "value", {
      get: () => (selectedIndex >= 0 && opts[selectedIndex] ? opts[selectedIndex].value : ""),
      set: v => {
        const str = String(v);
        selectedIndex = opts.findIndex(o => o.value === str);
      },
    });
    selectControl.appendChild = opt => {
      opt.remove = () => {
        const idx = opts.indexOf(opt);
        if (idx >= 0) {
          opts.splice(idx, 1);
          if (selectedIndex >= opts.length) selectedIndex = opts.length - 1;
        }
      };
      opts.push(opt);
    };
    selectControl.querySelectorAll = sel => (
      sel === "[data-restored-option]" ? opts.filter(o => o.dataset?.restoredOption === "1") : []
    );
  }

  async function verifyRound36DstOffsetSelectAndEightFundingCap() {
    // R36-A1 / R36-B1 (a): Reopening an editing draft with DST offset -14400 on a page that only offers ["", "-18000"]
    // preserves -14400 even when the user edits only the note:
    const hDstEdit = makeManualHarness({ withTimeFields: true });
    attachHtmlSelectSemantics(hDstEdit.elements.source_utc_offset_seconds, ["", "-18000"]);
    await flush();
    const refDstEdit = "4".repeat(32);
    hDstEdit.window.TicketboxManualDrafts.save(hDstEdit.scope, refDstEdit, "editing", {
      amount_major: "18.50", currency_code: "CNY", home_currency_code: "CNY",
      merchant: "纽约夏令时店", category: "餐饮", spent_at: "2026-11-01T01:30", note: "原备注",
      time_precision: "instant", calendar_revision: "1", user_local_date: "2026-11-01",
      source_timezone: "America/New_York", source_utc_offset_seconds: "-14400", accounting_date: "2026-11-01",
    });
    hDstEdit.window.location.href = "https://ticketbox.test/web/expenses/new#manual-" + refDstEdit;
    hDstEdit.window.location.hash = "#manual-" + refDstEdit;
    hDstEdit.window.listeners.hashchange();
    await flush();
    assert.equal(hDstEdit.elements.source_utc_offset_seconds.value, "-14400");
    assert.ok(Array.from(hDstEdit.elements.source_utc_offset_seconds.options).some(o => o.value === "-14400" && o.textContent.includes("UTC −04:00（原选择）")));
    hDstEdit.elements.note.value = "次日补充备注";
    hDstEdit.form.listeners.input({ target: hDstEdit.elements.note, isTrusted: true });
    assert.equal(hDstEdit.window.TicketboxManualDrafts.read(refDstEdit).values.source_utc_offset_seconds, "-14400");
    assert.equal(hDstEdit.window.TicketboxManualDrafts.read(refDstEdit).values.note, "次日补充备注");

    // R36-A1 / R36-B1 (b): Reopening a submitted draft with DST offset -14400 on a winter-time page (["", "-18000"])
    // allows native "继续原提交" retry with exact client_ref and -14400 (no submitted_snapshot_is_immutable error):
    const refDstSub = "3".repeat(31) + "a";
    hDstEdit.window.TicketboxManualDrafts.save(hDstEdit.scope, refDstSub, "submitted", {
      amount_major: "18.50", currency_code: "CNY", home_currency_code: "CNY",
      merchant: "纽约已提店", category: "餐饮", spent_at: "2026-11-01T01:30", note: "",
      time_precision: "instant", calendar_revision: "1", user_local_date: "2026-11-01",
      source_timezone: "America/New_York", source_utc_offset_seconds: "-14400", accounting_date: "2026-11-01",
    });
    hDstEdit.window.fetch = async () => ({ ok: false, status: 503 });
    hDstEdit.window.location.href = "https://ticketbox.test/web/expenses/new#manual-" + refDstSub;
    hDstEdit.window.location.hash = "#manual-" + refDstSub;
    hDstEdit.window.listeners.hashchange();
    await flush();
    assert.equal(hDstEdit.form.dataset.manualDraftState, "submitted");
    assert.equal(hDstEdit.elements.source_utc_offset_seconds.value, "-14400");
    assert.equal(hDstEdit.elements.source_utc_offset_seconds.disabled, true);
    const dstSubRetry = { submitter: hDstEdit.submit, preventDefault() { this.prevented = true; } };
    hDstEdit.form.listeners.submit(dstSubRetry);
    assert.equal(Boolean(dstSubRetry.prevented), false);
    assert.equal(hDstEdit.elements.client_ref.value, refDstSub);
    assert.equal(hDstEdit.elements.source_utc_offset_seconds.disabled, false);
    assert.equal(hDstEdit.elements.source_utc_offset_seconds.value, "-14400");

    // R36-N1: When an editing form has 8 funding rows and initial submit hits a storage error,
    // readOnly(false) dispatches ticketbox:funding-state so [data-funding-add] stays disabled at the 8-part cap:
    const hCap8 = makeManualHarness({ throwOnPersist: true });
    await flush();
    let fundingStateDispatches = 0;
    const cap8AddBtn = { disabled: true };
    hCap8.form.addEventListener("ticketbox:funding-state", () => {
      fundingStateDispatches += 1;
      cap8AddBtn.disabled = true;
    });
    const origAll = hCap8.form.querySelectorAll.bind(hCap8.form);
    hCap8.form.querySelectorAll = sel => (sel.includes("[data-funding-editor] button") ? [cap8AddBtn] : origAll(sel));
    hCap8.state.allowThrow = true;
    hCap8.form.listeners.submit({ submitter: hCap8.submit, preventDefault() {} });
    assert.ok(fundingStateDispatches >= 1);
    assert.equal(cap8AddBtn.disabled, true);
  }

  async function verifyRound37ZoneSummaryParity() {
    const hZone = makeManualHarness({ withTimeFields: true, skipAutoMount: true });
    hZone.elements.source_timezone.value = "Asia/Shanghai";
    hZone.timeZoneSummary.textContent = "发生地区与账务归属 · Asia/Shanghai";
    const doc = {
      querySelector: sel => (
        sel.includes("scope") ? hZone.form : sel.includes("actions") ? hZone.actions :
        sel.includes("saved-banner") ? hZone.savedBanner : sel.includes("manual-error") ? hZone.errorBox : hZone.shelf
      ),
      createElement: () => ({ textContent: "", dataset: {}, append() {}, setAttribute() {} }),
    };
    vm.runInNewContext(manualSrc, { window: hZone.window, document: doc, URL, CustomEvent: class { constructor(t) { this.type = t; } } });
    await flush();
    assert.equal(hZone.timeZoneSummary.textContent, "发生地区与账务归属 · Asia/Shanghai");
    const refZone = "7".repeat(31) + "a";
    hZone.window.TicketboxManualDrafts.save(hZone.scope, refZone, "editing", {
      amount_major: "25.00", currency_code: "CNY", home_currency_code: "CNY",
      merchant: "时代广场书店", category: "办公", spent_at: "2026-11-01T01:30", note: "",
      time_precision: "instant", calendar_revision: "1", user_local_date: "2026-11-01",
      source_timezone: "America/New_York", source_utc_offset_seconds: "-14400", accounting_date: "2026-11-01",
    });
    hZone.window.location.href = "https://ticketbox.test/web/expenses/new#manual-" + refZone;
    hZone.window.location.hash = "#manual-" + refZone;
    hZone.window.listeners.hashchange();
    await flush();
    assert.equal(hZone.timeZoneSummary.textContent, "发生地区与账务归属 · America/New_York");
  }

  async function mountLegacy422Harness() {
    const h = makeManualHarness({ withTimeFields: false, skipAutoMount: true });
    h.form.dataset.manualDraftResult = "rejected";
    h.elements.amount_major.value = "abc";
    h.elements.spent_at.type = "datetime-local";
    h.elements.spent_at.required = true;
    const legacyDoc = {
      querySelector: sel => (
        sel.includes("scope") ? h.form : sel.includes("actions") ? h.actions :
        sel.includes("saved-banner") ? h.savedBanner : sel.includes("manual-error") ? h.errorBox : h.shelf
      ),
      createElement: tag => ({ tagName: String(tag || "").toUpperCase(), textContent: "", dataset: {}, append() {}, setAttribute() {} }),
    };
    vm.runInNewContext(manualSrc, { window: h.window, document: legacyDoc, URL, CustomEvent: class { constructor(t) { this.type = t; } } });
    await flush();
    assert.equal(h.elements.time_precision, undefined);
    assert.equal(h.elements.spent_at.required, true);
    assert.equal(h.window.TicketboxManualDrafts.read(h.refA).values.time_precision, undefined);
    return h;
  }

  async function verifyRound37Legacy422ShelfParity() {
    const hLegacy422 = await mountLegacy422Harness();
    const ref28Edit = "7".repeat(31) + "b";
    const expectedTime6 = {
      time_precision: "instant", calendar_revision: "2", user_local_date: "2026-11-01",
      source_timezone: "America/New_York", source_utc_offset_seconds: "-14400", accounting_date: "2026-11-01",
    };
    hLegacy422.window.TicketboxManualDrafts.save(hLegacy422.scope, ref28Edit, "editing", {
      amount_major: "42.00", currency_code: "CNY", home_currency_code: "CNY",
      merchant: "纽约编辑草稿", category: "餐饮", spent_at: "2026-11-01T01:30", note: "原备注",
      ...expectedTime6,
    });
    hLegacy422.window.location.href = "https://ticketbox.test/web/expenses/new#manual-" + ref28Edit;
    hLegacy422.window.location.hash = "#manual-" + ref28Edit;
    hLegacy422.window.listeners.hashchange();
    await flush();
    assert.equal(hLegacy422.elements.spent_at.required, false);
    assert.equal(hLegacy422.elements.spent_at.step, "any");
    hLegacy422.elements.note.value = "在旧422页改备注";
    hLegacy422.form.listeners.input({ target: hLegacy422.elements.note, isTrusted: true });
    const afterNoteEdit = hLegacy422.window.TicketboxManualDrafts.read(ref28Edit).values;
    assert.equal(afterNoteEdit.note, "在旧422页改备注");
    for (const [k, v] of Object.entries(expectedTime6)) assert.equal(afterNoteEdit[k], v);

    const ref28Sub = "7".repeat(31) + "c";
    hLegacy422.window.TicketboxManualDrafts.save(hLegacy422.scope, ref28Sub, "submitted", {
      amount_major: "68.00", currency_code: "CNY", home_currency_code: "CNY",
      merchant: "纽约已提交草稿", category: "交通", spent_at: "2026-11-01T01:30", note: "",
      ...expectedTime6,
    });
    hLegacy422.window.fetch = async () => ({ ok: false, status: 503 });
    hLegacy422.window.location.href = "https://ticketbox.test/web/expenses/new#manual-" + ref28Sub;
    hLegacy422.window.location.hash = "#manual-" + ref28Sub;
    hLegacy422.window.listeners.hashchange();
    await flush();
    const retryFromLegacy = { submitter: hLegacy422.submit, preventDefault() { this.prevented = true; } };
    hLegacy422.form.listeners.submit(retryFromLegacy);
    assert.equal(Boolean(retryFromLegacy.prevented), false);
    assert.equal(hLegacy422.elements.client_ref.value, ref28Sub);
    assert.equal(hLegacy422.elements.source_utc_offset_seconds.value, "-14400");
    assert.equal(hLegacy422.elements.source_utc_offset_seconds.disabled, false);

    hLegacy422.window.location.href = "https://ticketbox.test/web/expenses/new#manual-" + hLegacy422.refA;
    hLegacy422.window.location.hash = "#manual-" + hLegacy422.refA;
    hLegacy422.window.listeners.hashchange();
    await flush();
    assert.equal(hLegacy422.elements.spent_at.required, true);
    for (const k of Object.keys(expectedTime6)) assert.equal(hLegacy422.elements[k].disabled, true);
    hLegacy422.elements.amount_major.value = "19.90";
    hLegacy422.form.listeners.input({ target: hLegacy422.elements.amount_major, isTrusted: true });
    assert.equal(hLegacy422.window.TicketboxManualDrafts.read(hLegacy422.refA).values.time_precision, undefined);
  }

  async function verifyRound38DateEditAndContinueTimeOnLegacy422() {
    const h422 = await mountLegacy422Harness();
    h422.elements.spent_at.value = "2026-11-28T08:00";
    // R38-A2 / R38-B1: Opening a date_only editing draft on a 22-field 422 page and editing spent_at
    // updates user_local_date (and switches precision to instant when wall clock is typed):
    const refDateEdit = "6".repeat(31) + "d";
    h422.window.TicketboxManualDrafts.save(h422.scope, refDateEdit, "editing", {
      amount_major: "30.00", currency_code: "CNY", home_currency_code: "CNY",
      merchant: "日期修改店", category: "餐饮", spent_at: "", note: "",
      time_precision: "date_only", calendar_revision: "1", user_local_date: "2026-10-31",
      source_timezone: "Asia/Shanghai", source_utc_offset_seconds: "", accounting_date: "",
    });
    h422.window.location.href = "https://ticketbox.test/web/expenses/new#manual-" + refDateEdit;
    h422.window.location.hash = "#manual-" + refDateEdit;
    h422.window.listeners.hashchange();
    await flush();
    h422.elements.spent_at.value = "2026-11-02T09:00";
    h422.form.listeners.input({ target: h422.elements.spent_at, isTrusted: true });
    const afterDateEdit = h422.window.TicketboxManualDrafts.read(refDateEdit).values;
    assert.equal(afterDateEdit.time_precision, "instant");
    assert.equal(afterDateEdit.user_local_date, "2026-11-02");
    assert.equal(afterDateEdit.spent_at, "2026-11-02T09:00");

    // R38-A3 / R38-B2: Reconciling an afterSave="continue" draft from March on a 22-field 422 page
    // uses the page/server fresh clock rather than carrying March 1 into the next bill:
    const hCont = makeManualHarness({ withTimeFields: false, skipAutoMount: true });
    hCont.form.dataset.manualDraftResult = "rejected";
    hCont.elements.spent_at.value = "2026-11-28T08:00";
    const docCont = {
      querySelector: sel => (
        sel.includes("scope") ? hCont.form : sel.includes("actions") ? hCont.actions :
        sel.includes("saved-banner") ? hCont.savedBanner : sel.includes("manual-error") ? hCont.errorBox : hCont.shelf
      ),
      createElement: tag => ({ tagName: String(tag || "").toUpperCase(), textContent: "", dataset: {}, append() {}, setAttribute() {} }),
    };
    vm.runInNewContext(manualSrc, { window: hCont.window, document: docCont, URL, CustomEvent: class { constructor(t) { this.type = t; } } });
    await flush();
    const refMarch = "6".repeat(31) + "e";
    const marchVals = {
      amount_major: "15.00", currency_code: "CNY", home_currency_code: "CNY",
      merchant: "三月连记店", category: "餐饮", spent_at: "2026-03-01T09:00", note: "",
      time_precision: "instant", calendar_revision: "1", user_local_date: "2026-03-01",
      source_timezone: "Asia/Shanghai", source_utc_offset_seconds: "28800", accounting_date: "2026-03-01",
    };
    const savedMarch = hCont.window.TicketboxManualDrafts.save(hCont.scope, refMarch, "submitted", marchVals, "", "continue");
    hCont.window.location.href = "https://ticketbox.test/web/expenses/new#manual-" + refMarch;
    hCont.window.location.hash = "#manual-" + refMarch;
    hCont.window.listeners.hashchange();
    await flush();
    const ackJson = JSON.stringify({ scope: hCont.scope, clientRef: refMarch, originalTarget: { expenseId: 77, rowVersion: 1 } });
    const checkJson = JSON.stringify({
      status: "matched",
      checkedValues: JSON.stringify(savedMarch.values),
      timeForm: {
        wall_time: "2026-11-28T08:00", time_precision: "instant", calendar_revision: "1",
        user_local_date: "2026-11-28", source_timezone: "Asia/Shanghai", source_utc_offset_seconds: "28800", accounting_date: "",
      },
    });
    hCont.state.resolveBody(`<section data-manual-result-surface><div data-manual-draft-ack='${ackJson}' data-manual-receipt-check='${checkJson}'></div></section>`);
    await flush();
    assert.equal(hCont.window.TicketboxManualDrafts.read(refMarch), null);
    assert.equal(hCont.elements.spent_at.value, "2026-11-28T08:00");
    assert.equal(hCont.elements.user_local_date.value, "2026-11-28");
    assert.equal(hCont.elements.accounting_date.value, "");
  }

  async function verifyRound38PreUpgradeBlockedMultilineRecovery() {
    // R38-A1: Pre-upgrade falsely persisted blocked/conflict multiline draft re-verifies and retires when matched,
    // while mutated multiline stays blocked/conflict and bare acknowledge() stays false:
    const hPre = makeManualHarness({});
    await flush();
    const refPre = "6".repeat(31) + "f";
    const valsMatch = {
      amount_major: "26.00", currency_code: "CNY", home_currency_code: "CNY",
      merchant: "升级恢复店", category: "餐饮", spent_at: "2026-10-08T12:00", note: "meal\ntrain",
    };
    const recPre = hPre.window.TicketboxManualDrafts.save(hPre.scope, refPre, "blocked", valsMatch, "conflict");
    assert.equal(hPre.window.TicketboxManualDrafts.acknowledge({ scope: hPre.scope, clientRef: refPre }), false);
    hPre.window.location.href = "https://ticketbox.test/web/expenses/new#manual-" + refPre;
    hPre.window.location.hash = "#manual-" + refPre;
    hPre.window.listeners.hashchange();
    await flush();
    assert.equal(hPre.form.dataset.manualDraftState, "blocked");
    assert.ok(typeof hPre.state.resolveBody === "function");
    const ackPre = JSON.stringify({ scope: hPre.scope, clientRef: refPre, originalTarget: { expenseId: 88, rowVersion: 1 } });
    const chkPre = JSON.stringify({ status: "matched", checkedValues: JSON.stringify(recPre.values) });
    hPre.state.resolveBody(`<section data-manual-result-surface><div data-manual-draft-ack='${ackPre}' data-manual-receipt-check='${chkPre}'></div></section>`);
    await flush();
    assert.equal(hPre.window.TicketboxManualDrafts.read(refPre), null);
    assert.equal(hPre.form.dataset.manualDraftState, "editing");
  }

  async function verifyRound39Legacy22ContinueSingleSaveAndOriginalHandoff() {
    // R39-A1 / R39-B1 + R39-A2 / R39-B2: On a 22-field 422 page showing "四月拒绝稿商家" + "2026-04-02T09:00":
    // (1) Reconciling a 22-field afterSave="continue" draft populates ALL 6 TIME_FIELDS onto the new client_ref;
    // (2) Reconciling a normal single-save draft uses clean blank defaults + check.timeForm (never "四月拒绝稿商家" or April 2):
    const h422 = makeManualHarness({ withTimeFields: false, skipAutoMount: true });
    h422.form.dataset.manualDraftResult = "rejected";
    h422.elements.merchant.value = "四月拒绝稿商家";
    h422.elements.category.value = "办公";
    h422.elements.category_initial = { name: "category_initial", value: "办公", tagName: "INPUT" };
    h422.elements.spent_at.value = "2026-04-02T09:00";
    const doc422 = {
      querySelector: sel => (
        sel.includes("scope") ? h422.form : sel.includes("actions") ? h422.actions :
        sel.includes("saved-banner") ? h422.savedBanner : sel.includes("manual-error") ? h422.errorBox : h422.shelf
      ),
      createElement: tag => ({ tagName: String(tag || "").toUpperCase(), textContent: "", dataset: {}, append() {}, setAttribute() {} }),
    };
    vm.runInNewContext(manualSrc, { window: h422.window, document: doc422, URL, CustomEvent: class { constructor(t) { this.type = t; } } });
    await flush();

    const freshNycTf = {
      wall_time: "2026-11-01T01:30", time_precision: "instant", calendar_revision: "3",
      user_local_date: "2026-11-01", source_timezone: "America/New_York", source_utc_offset_seconds: "-18000", accounting_date: "",
    };
    const ref22Cont = "5".repeat(31) + "a";
    const rec22Cont = h422.window.TicketboxManualDrafts.save(h422.scope, ref22Cont, "submitted", {
      amount_major: "12.00", currency_code: "CNY", home_currency_code: "CNY",
      merchant: "旧22连记店", category: "餐饮", spent_at: "2026-03-01T09:00", note: "",
    }, "", "continue");
    h422.window.location.href = "https://ticketbox.test/web/expenses/new#manual-" + ref22Cont;
    h422.window.location.hash = "#manual-" + ref22Cont;
    h422.window.listeners.hashchange();
    await flush();
    const ack22 = JSON.stringify({ scope: h422.scope, clientRef: ref22Cont, originalTarget: { expenseId: 91, rowVersion: 1 } });
    const chk22 = JSON.stringify({ status: "matched", checkedValues: JSON.stringify(rec22Cont.values), timeForm: freshNycTf });
    h422.state.resolveBody(`<section data-manual-result-surface><div data-manual-draft-ack='${ack22}' data-manual-receipt-check='${chk22}'></div></section>`);
    await flush();
    assert.equal(h422.elements.merchant.value, "旧22连记店");
    assert.equal(h422.elements.source_timezone.value, "America/New_York");
    assert.equal(h422.elements.source_utc_offset_seconds.value, "-18000");
    assert.equal(h422.elements.calendar_revision.value, "3");

    const refSingle = "5".repeat(31) + "b";
    const recSingle = h422.window.TicketboxManualDrafts.save(h422.scope, refSingle, "submitted", {
      amount_major: "20.00", currency_code: "CNY", home_currency_code: "CNY",
      merchant: "三月单笔店", category: "办公", spent_at: "2026-03-01T09:00", note: "",
    });
    h422.window.location.href = "https://ticketbox.test/web/expenses/new#manual-" + refSingle;
    h422.window.location.hash = "#manual-" + refSingle;
    h422.window.listeners.hashchange();
    await flush();
    const ackSingle = JSON.stringify({ scope: h422.scope, clientRef: refSingle, originalTarget: { expenseId: 92, rowVersion: 1 } });
    const chkSingle = JSON.stringify({
      status: "matched", checkedValues: JSON.stringify(recSingle.values),
      timeForm: { ...freshNycTf, wall_time: "2026-11-30T13:00", user_local_date: "2026-11-30", source_timezone: "Asia/Shanghai", source_utc_offset_seconds: "28800" },
      initialValues: { currency_code: "CNY", home_currency_code: "CNY", merchant: "", category: "其他" },
    });
    h422.state.resolveBody(`<section data-manual-result-surface><div data-manual-draft-ack='${ackSingle}' data-manual-receipt-check='${chkSingle}'></div></section>`);
    await flush();
    assert.equal(h422.elements.merchant.value, "");
    assert.equal(h422.elements.category.value, "其他");
    assert.equal(h422.elements.category_initial.value, "其他");
    assert.equal(h422.elements.spent_at.value, "2026-11-30T13:00");
    assert.equal(h422.elements.user_local_date.value, "2026-11-30");

    // R39-A3: Pre-upgrade blocked/conflict multiline draft WITH original_file:
    // preserves source file on handoff failure, then hands off before retiring on success, and keeps genuine conflict locked:
    const hOrig = makeManualHarness({});
    await flush();
    let handoffShouldThrow = true, handoffOrder = [];
    hOrig.window.TicketboxManualOriginal = {
      handoff: async ack => {
        handoffOrder.push("handoff");
        if (handoffShouldThrow) throw new Error("original_task_busy");
        assert.notEqual(hOrig.window.TicketboxManualDrafts.read(ack.clientRef), null);
        return "/web/expenses/99/original/attach?ledger_id=ldg#attachment-" + ack.clientRef;
      },
    };
    hOrig.window.TicketboxDraftFiles = {
      remove: async () => { handoffOrder.push("remove"); },
    };
    const refOrig = "5".repeat(31) + "c";
    const fileMeta = JSON.stringify({ file_sha256: "f".repeat(64), file_name: "r.jpg", file_type: "image/jpeg", file_last_modified: "1" });
    const recOrig = hOrig.window.TicketboxManualDrafts.save(hOrig.scope, refOrig, "blocked", {
      amount_major: "38.00", currency_code: "CNY", home_currency_code: "CNY",
      merchant: "原件多行店", category: "餐饮", spent_at: "2026-10-08T12:00", note: "meal\ntrain", original_file: fileMeta,
    }, "conflict");
    hOrig.window.location.href = "https://ticketbox.test/web/expenses/new#manual-" + refOrig;
    hOrig.window.location.hash = "#manual-" + refOrig;
    hOrig.window.listeners.hashchange();
    await flush();
    assert.equal(hOrig.actions.hidden, true);
    assert.ok(!hOrig.status.textContent.includes("已被另一笔记录使用"));
    const ackOrig = JSON.stringify({ scope: hOrig.scope, clientRef: refOrig, originalTarget: { expenseId: 99, rowVersion: 1 } });
    const chkOrig = JSON.stringify({ status: "matched", checkedValues: JSON.stringify(recOrig.values) });
    hOrig.state.resolveBody(`<section data-manual-result-surface><div data-manual-draft-ack='${ackOrig}' data-manual-receipt-check='${chkOrig}'></div></section>`);
    await flush();
    assert.deepEqual(handoffOrder, ["handoff"]);
    assert.notEqual(hOrig.window.TicketboxManualDrafts.read(refOrig), null);
    assert.equal(hOrig.form.dataset.manualDraftState, "original-handoff-pending");

    handoffShouldThrow = false;
    handoffOrder = [];
    hOrig.window.location.hash = "#manual-" + hOrig.refA;
    hOrig.window.listeners.hashchange();
    await flush();
    hOrig.window.location.hash = "#manual-" + refOrig;
    hOrig.window.listeners.hashchange();
    await flush();
    hOrig.state.resolveBody(`<section data-manual-result-surface><div data-manual-draft-ack='${ackOrig}' data-manual-receipt-check='${chkOrig}'></div></section>`);
    await flush();
    assert.deepEqual(handoffOrder, ["handoff", "remove"]);
    assert.equal(hOrig.window.TicketboxManualDrafts.read(refOrig), null);
    assert.equal(hOrig.form.dataset.manualDraftState, "editing");

    // Offline/503 recheck on blocked/conflict multiline draft restores actions.hidden = false:
    const refOff = "5".repeat(31) + "d";
    hOrig.window.TicketboxManualDrafts.save(hOrig.scope, refOff, "blocked", {
      amount_major: "38.00", currency_code: "CNY", home_currency_code: "CNY",
      merchant: "离线核实店", category: "餐饮", spent_at: "2026-10-08T12:00", note: "meal\ntrain",
    }, "conflict");
    hOrig.window.fetch = async () => ({ ok: false, status: 503 });
    hOrig.window.location.hash = "#manual-" + refOff;
    hOrig.window.listeners.hashchange();
    await flush();
    assert.equal(hOrig.actions.hidden, false);
    assert.equal(hOrig.form.dataset.manualDraftState, "blocked");

    // R40-A2 / R40-B2: Without fetch, pre-upgrade blocked/conflict multiline draft WITH original_file
    // shows "待核实" + "查看保存结果" (actions.hidden === true), NEVER "提交编号已被另一笔记录使用":
    delete hOrig.window.fetch;
    const refNoFetch = "5".repeat(31) + "e";
    hOrig.window.TicketboxManualDrafts.save(hOrig.scope, refNoFetch, "blocked", {
      amount_major: "38.00", currency_code: "CNY", home_currency_code: "CNY",
      merchant: "无Fetch多行原件店", category: "餐饮", spent_at: "2026-10-08T12:00", note: "meal\ntrain", original_file: fileMeta,
    }, "conflict");
    hOrig.window.location.hash = "#manual-" + refNoFetch;
    hOrig.window.listeners.hashchange();
    await flush();
    assert.equal(hOrig.form.dataset.manualDraftState, "blocked");
    assert.equal(hOrig.actions.hidden, true);
    assert.equal(hOrig.form.querySelector("[data-manual-result]").hidden, false);
    assert.ok(hOrig.status.textContent.includes("待核实") && !hOrig.status.textContent.includes("已被另一笔记录使用"));

    // R40-A1 / R40-B1 + R40-N1/N2: Recurring single-save with unspecified currency (home CNY, first bill USD):
    // reconciling restores currency_code === "" ("原币种待核对"), hides old 422 error, blocks submit when only amount filled,
    // and submits USD after explicit USD selection:
    const seriesId = "6dce3575-fb65-4df5-bb93-7bb270e8df9b";
    const hRecUnspec = makeManualHarness({ skipAutoMount: true });
    hRecUnspec.form.dataset.manualDraftResult = "rejected";
    hRecUnspec.errorBox.hidden = false;
    hRecUnspec.errorBox.textContent = "金额格式错误";
    hRecUnspec.elements.currency_code.value = "USD";
    hRecUnspec.elements.currency_code.options = [{ value: "CNY" }, { value: "USD" }];
    hRecUnspec.elements.currency_code.appendChild = opt => { hRecUnspec.elements.currency_code.options.push(opt); };
    hRecUnspec.elements.return_to = { name: "return_to", value: "recurring_occurrence", tagName: "INPUT" };
    hRecUnspec.elements.return_recurring_public_id = { name: "return_recurring_public_id", value: seriesId, tagName: "INPUT" };
    hRecUnspec.elements.return_month = { name: "return_month", value: "2026-10", tagName: "INPUT" };
    vm.runInNewContext(manualSrc, {
      window: hRecUnspec.window,
      document: {
        querySelector: sel => (
          sel.includes("scope") ? hRecUnspec.form : sel.includes("actions") ? hRecUnspec.actions :
          sel.includes("saved-banner") ? hRecUnspec.savedBanner : sel.includes("manual-error") ? hRecUnspec.errorBox : hRecUnspec.shelf
        ),
        createElement: tag => ({ tagName: String(tag || "").toUpperCase(), textContent: "", dataset: {}, append() {}, setAttribute() {} }),
      },
      URL,
      CustomEvent: class { constructor(t) { this.type = t; } },
    });
    await flush();
    const refRecUnspec = "5".repeat(31) + "f";
    const recUnspec = hRecUnspec.window.TicketboxManualDrafts.save(hRecUnspec.scope, refRecUnspec, "submitted", {
      amount_major: "19.00", currency_code: "USD", home_currency_code: "CNY",
      merchant: "旧订阅", category: "订阅", spent_at: "2026-10-08T10:00", note: "",
      return_to: "recurring_occurrence", return_recurring_public_id: seriesId, return_month: "2026-10", return_payment_expense_id: "",
    });
    hRecUnspec.window.location.href = `https://ticketbox.test/web/expenses/new?return_to=recurring_occurrence&return_recurring_public_id=${seriesId}&return_month=2026-10#manual-${refRecUnspec}`;
    hRecUnspec.window.location.hash = "#manual-" + refRecUnspec;
    hRecUnspec.window.listeners.hashchange();
    await flush();
    const ackUnspec = JSON.stringify({ scope: hRecUnspec.scope, clientRef: refRecUnspec, originalTarget: { expenseId: 105, rowVersion: 1 } });
    const chkUnspec = JSON.stringify({
      status: "matched", checkedValues: JSON.stringify(recUnspec.values),
      initialValues: { currency_code: "", currency_unspecified: "1", home_currency_code: "CNY", merchant: "旧订阅", category: "其他" },
    });
    hRecUnspec.state.resolveBody(`<section data-manual-result-surface><div data-manual-draft-ack='${ackUnspec}' data-manual-receipt-check='${chkUnspec}'></div></section>`);
    await flush();
    assert.equal(hRecUnspec.errorBox.hidden, true);
    assert.equal(hRecUnspec.elements.currency_code.value, "");
    assert.equal(hRecUnspec.elements.currency_code.required, true);
    hRecUnspec.elements.amount_major.value = "20.00";
    const blockedSubmit = { submitter: hRecUnspec.submit, preventDefault() { this.prevented = true; } };
    hRecUnspec.form.listeners.submit(blockedSubmit);
    assert.equal(blockedSubmit.prevented, true);
    assert.equal(hRecUnspec.form.dataset.manualDraftState, "editing");
    assert.equal(hRecUnspec.window.TicketboxManualDrafts.read(hRecUnspec.elements.client_ref.value), null);
    hRecUnspec.elements.currency_code.value = "USD";
    hRecUnspec.form.listeners.input({ target: hRecUnspec.elements.currency_code, isTrusted: true });
    assert.equal(hRecUnspec.elements.currency_code.required, false);
    const allowedSubmit = { submitter: hRecUnspec.submit, preventDefault() { this.prevented = true; } };
    hRecUnspec.form.listeners.submit(allowedSubmit);
    assert.equal(Boolean(allowedSubmit.prevented), false);
    assert.equal(hRecUnspec.window.TicketboxManualDrafts.read(hRecUnspec.elements.client_ref.value).values.currency_code, "USD");
  }

  await verifyRound11CategoryInvariants();
  await verifyConflictedDraftNeverAutoDeletes();
  const reconciledContinueUrl = await verifyRecurringLostAckReconcileParity();
  await verifyRound32FactSurfaceAndReopenParity(reconciledContinueUrl);
  await verifyRound33ManualRetryAndScopedSurfaceParity();
  await verifyRound34StorageAndSurfaceBoundaries();
  await verifyRound35NativeSubmittedRetryLocks();
  await verifyRound36DstOffsetSelectAndEightFundingCap();
  await verifyRound37ZoneSummaryParity();
  await verifyRound37Legacy422ShelfParity();
  await verifyRound38DateEditAndContinueTimeOnLegacy422();
  await verifyRound38PreUpgradeBlockedMultilineRecovery();
  await verifyRound39Legacy22ContinueSingleSaveAndOriginalHandoff();
})().catch(err => {
  console.error(err);
  process.exitCode = 1;
});
