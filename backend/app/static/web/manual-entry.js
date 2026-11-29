/* Progressive native-form consumer. The server remains the sole command owner. */
(function (window, document) {
  "use strict";
  const form = document.querySelector("[data-manual-draft-scope]");
  if (!form) return;
  const drafts = window.TicketboxManualDrafts;
  const fields = form.querySelector("[data-manual-edit-fields]");
  const submit = form.querySelector("[data-manual-submit]");
  const rawContinue = form.querySelector("[data-manual-next-entry]");
  const continueSubmit = rawContinue?.tagName === "BUTTON" ? rawContinue : null;
  const status = form.querySelector("[data-manual-draft-status]");
  const result = form.querySelector("[data-manual-result]");
  const options = form.querySelector("[data-manual-options]");
  const actions = document.querySelector("[data-manual-draft-actions]");
  const shelf = document.querySelector("[data-manual-draft-shelf]");
  const errorBox = document.querySelector("[data-manual-error]");
  const savedBanner = document.querySelector("[data-manual-saved-banner]");
  const controls = drafts.fields.map(name => form.elements.namedItem(name)).filter(Boolean);
  const omitted = new Set();
  const categoryIntent = form.elements.namedItem("category_choice");
  const categoryManual = form.elements.namedItem("category_manual");
  const categoryOneOff = form.elements.namedItem("category_one_off");
  function initialManualCategory() {
    return categoryManual?.value === "1" || categoryIntent?.value === "manual";
  }
  let manualCategorySelected = initialManualCategory();
  const refInput = form.elements.namedItem("client_ref");
  const nativeRef = refInput.value;
  let nativeResult = form.dataset.manualDraftResult;
  const hadInitialDraftResult = Boolean(nativeResult);
  let nativeErrorCode = form.dataset.manualDraftErrorCode || "";
  let scope;
  let currentRef = nativeRef;
  let phase = "editing";
  let held = false;
  let release = null;
  let lockWaiter = null;
  let epoch = 0;
  let retained = false;
  let posting = false;
  let nativeAfterSaveInput = null;
  const preview = window.TicketboxAttachmentEntry?.originalSelection(form);
  const original = preview && window.TicketboxManualOriginal ? form.querySelector("[data-manual-original]") : null;
  const file = form.querySelector("[data-manual-original-file]");
  const removeFile = form.querySelector("[data-manual-original-remove]");
  let selecting = false;
  let selectionFailed = false;
  const MAX_VERIFY_GET_URL_LENGTH = 4096;

  function notice(message, state) {
    status.textContent = message;
    status.hidden = false;
    form.dataset.manualDraftState = state;
  }

  function showInlineError(message) {
    if (!errorBox) return;
    errorBox.textContent = message || "";
    errorBox.hidden = !message;
  }

  function hideSavedBanner() {
    if (savedBanner) savedBanner.hidden = true;
  }

  function showSavedBanner(summaryText, detailHref, linkLabel) {
    if (!savedBanner) return;
    const textNode = savedBanner.querySelector("[data-manual-saved-text]");
    const linkNode = savedBanner.querySelector("[data-manual-saved-link]");
    if (textNode) textNode.textContent = summaryText;
    if (linkNode) {
      linkNode.hidden = !detailHref;
      if (detailHref) linkNode.href = detailHref;
      linkNode.textContent = linkLabel || "查看上一笔";
    }
    savedBanner.hidden = false;
  }

  function isEphemeralCategoryField(name) {
    return name === "category_choice" || name === "category_manual";
  }

  function values() {
    return Object.fromEntries(controls.filter(control => !omitted.has(control.name) &&
      (!isEphemeralCategoryField(control.name) || control.value))
      .map(control => [control.name, control.value]));
  }

  function readCarriedAccountParam(fundingEditor) {
    const attrVal = fundingEditor.dataset ? fundingEditor.dataset.carriedAccount : "";
    if (attrVal) return attrVal;
    return new URL(window.location.href).searchParams.get("carried_account") || "";
  }

  function hydrateInitialCarriedFunding() {
    if (nativeResult || fragmentRef()) return;
    const fundingInput = form.elements.namedItem("funding_json");
    const fundingEditor = form.querySelector("[data-funding-editor]");
    const currencyEl = form.elements.namedItem("currency_code");
    if (!fundingInput || !fundingEditor || !currencyEl) return;
    if (fundingInput.value && fundingInput.value !== "[]") return;
    try {
      const carriedId = readCarriedAccountParam(fundingEditor);
      const nextCurrency = currencyEl.value;
      if (!carriedId || !nextCurrency) return;
      const rawAccounts = fundingEditor.dataset ? fundingEditor.dataset.accounts : "";
      const accounts = JSON.parse(rawAccounts || "[]");
      fundingInput.value = carriedFundingJson(JSON.stringify([{account_public_id: carriedId}]), accounts, nextCurrency);
    } catch (_) { /* Keep native empty funding_json if attributes or URL are malformed. */ }
  }

  hydrateInitialCarriedFunding();
  const nativeValues = values();

  function syncCategoryButtons(categoryValue) {
    form.querySelectorAll?.("[data-category-pick]")?.forEach(btn => {
      btn.setAttribute("aria-pressed", String(btn.dataset.categoryPick === categoryValue));
    });
  }

  const TIME_FIELD_NAMES = [
    "time_precision", "calendar_revision", "user_local_date",
    "source_timezone", "source_utc_offset_seconds", "accounting_date",
  ];
  const legacyTimeNode = form.querySelector ? form.querySelector("[data-manual-legacy-time]") : null;
  let modernTimeNode = null;

  function findControl(name) {
    return form.elements.namedItem(name) || controls.find(c => c.name === name) || null;
  }

  function rebindTimeControls() {
    const names = new Set(["spent_at", ...TIME_FIELD_NAMES]);
    for (let i = controls.length - 1; i >= 0; i -= 1) {
      if (names.has(controls[i].name)) controls.splice(i, 1);
    }
    names.forEach(name => {
      const el = form.elements.namedItem(name);
      if (el) controls.push(el);
    });
  }

  function ensureModernTimeNode() {
    if (modernTimeNode) return modernTimeNode;
    const tpl = form.querySelector ? form.querySelector("[data-manual-modern-time-template]") : null;
    modernTimeNode = tpl?.content?.firstElementChild?.cloneNode?.(true) || null;
    return modernTimeNode;
  }

  function syncLegacyOrModernTimeDom(saved) {
    if (!legacyTimeNode) return;
    const wantsModern = TIME_FIELD_NAMES.some(name => saved[name] !== undefined);
    if (wantsModern && legacyTimeNode.parentNode) {
      const modern = ensureModernTimeNode();
      if (modern && typeof legacyTimeNode.replaceWith === "function") {
        legacyTimeNode.replaceWith(modern);
        rebindTimeControls();
      }
      return;
    }
    if (!wantsModern && modernTimeNode?.parentNode && typeof modernTimeNode.replaceWith === "function") {
      modernTimeNode.replaceWith(legacyTimeNode);
      TIME_FIELD_NAMES.forEach(name => omitted.delete(name));
      rebindTimeControls();
    }
  }

  function ensureMissingOptionalControls(saved) {
    drafts.optionalFields.forEach(name => {
      if (saved[name] === undefined || findControl(name)) return;
      const input = document.createElement("input");
      input.type = "hidden";
      input.name = name;
      input.value = "";
      if (!input.tagName) input.tagName = "INPUT";
      if (typeof form.appendChild === "function") form.appendChild(input);
      controls.push(input);
    });
  }

  function syncCurrencyConstraints() {
    const currencyEl = findControl("currency_code");
    if (currencyEl) currencyEl.required = currencyEl.value === "";
  }

  function syncSpentAtConstraints() {
    const spentInput = findControl("spent_at");
    if (!spentInput) return;
    const legacyTimeOnly = !findControl("time_precision") || omitted.has("time_precision");
    spentInput.required = legacyTimeOnly;
    if (!legacyTimeOnly && spentInput.type === "datetime-local") spentInput.step = "any";
  }

  function syncTimeDisclosureSummary() {
    const zoneSummary = form.querySelector("[data-manual-time] .product-disclosure > summary");
    if (!zoneSummary) return;
    const zone = omitted.has("source_timezone") ? "" : (findControl("source_timezone")?.value || "").trim();
    zoneSummary.textContent = "发生地区与账务归属" + (zone ? " · " + zone : "");
  }

  function showSummaries() {
    form.querySelectorAll("[data-manual-value]").forEach(output => {
      output.textContent = findControl(output.dataset.manualValue)?.value || "可选";
    });
    const time = form.querySelector("[data-manual-date-value]");
    const name = findControl("time_precision")?.value === "date_only" ? "user_local_date" : "spent_at";
    if (time) time.textContent = (findControl(name)?.value || "").replace("T", " ") || "待填写";
    syncTimeDisclosureSummary();
  }

  function restoredSelectOptionLabel(control, value) {
    if (control.name === "source_utc_offset_seconds" && value !== "" && Number.isFinite(Number(value))) {
      return formatUtcOffsetLabel(Number(value), true);
    }
    if (control.name === "currency_code" && value === "") return "原币种待核对";
    return value ? value + "（原选择）" : "";
  }

  function pruneStaleRestoredOptions(control, keepValue) {
    if (typeof control.querySelectorAll !== "function") return;
    control.querySelectorAll("[data-restored-option]").forEach(opt => {
      if (opt.value !== keepValue && typeof opt.remove === "function") opt.remove();
    });
  }

  function ensureSelectOption(control, value) {
    if (control.tagName !== "SELECT" || typeof control.appendChild !== "function") return;
    pruneStaleRestoredOptions(control, value);
    const hasMatch = control.options
      ? Array.from(control.options).some(opt => opt.value === value)
      : control.value === value;
    if (hasMatch) return;
    const opt = document.createElement("option");
    opt.value = value;
    opt.textContent = restoredSelectOptionLabel(control, value);
    if (opt.dataset) opt.dataset.restoredOption = "1";
    control.appendChild(opt);
    control.value = value;
  }

  function showValues(saved) {
    syncLegacyOrModernTimeDom(saved);
    ensureMissingOptionalControls(saved);
    controls.forEach(control => {
      const value = saved[control.name] ?? "";
      control.value = value;
      if ((control.type === "datetime-local" || control.type === "date") && control.value !== value) {
        control.type = "text";
        control.value = value;
      }
      ensureSelectOption(control, value);
      const absent = drafts.optionalFields.includes(control.name) && saved[control.name] === undefined;
      if (absent) omitted.add(control.name); else omitted.delete(control.name);
      control.disabled = absent;
    });
    syncCurrencyConstraints();
    syncSpentAtConstraints();
    if (saved.note) options.open = true;
    const timeDisclosure = form.querySelector("[data-manual-time] .product-disclosure");
    if (timeDisclosure && (saved.source_utc_offset_seconds || saved.accounting_date)) timeDisclosure.open = true;
    manualCategorySelected = saved.category_manual === "1" || saved.category_choice === "manual";
    if (categoryOneOff) categoryOneOff.checked = saved.category_choice === "one_off";
    syncCategoryButtons(saved.category || "");
    showSummaries();
    form.dispatchEvent(new CustomEvent("ticketbox:manual-restored"));
  }

  function syncContinueAvailability() {
    if (!continueSubmit) return;
    const hasOriginalFile = Boolean(form.elements.namedItem("original_file")?.value);
    continueSubmit.hidden = phase !== "editing";
    continueSubmit.disabled = phase !== "editing" || posting || selecting || selectionFailed || hasOriginalFile;
  }

  function readOnly(value) {
    if (categoryOneOff) categoryOneOff.disabled = value;
    form.querySelectorAll("[data-funding-editor] button, [data-funding-editor] select, [data-funding-editor] input:not([name]), [data-recent-merchant]")
      .forEach(input => { input.disabled = value; });
    controls.forEach(control => {
      if (control.tagName === "SELECT") control.disabled = value || omitted.has(control.name);
      else control.readOnly = value;
    });
    if (file) {
      file.disabled = removeFile.disabled = value || selecting;
      removeFile.hidden = !form.elements.namedItem("original_file").value;
    }
    syncContinueAvailability();
    form.dispatchEvent(new CustomEvent("ticketbox:funding-state"));
  }

  function blocked(message) {
    hideSavedBanner();
    phase = "blocked";
    form.dataset.manualDraftPhase = phase;
    fields.disabled = false;
    readOnly(true);
    submit.disabled = true;
    syncContinueAvailability();
    actions.hidden = false;
    notice(message, "blocked");
  }

  function stripOptionalReturnParams(urlObj) {
    for (const key of [...urlObj.searchParams.keys()]) {
      if (key.startsWith("return_")) urlObj.searchParams.delete(key);
    }
  }

  function resultLookupHref(record, includeValues = false) {
    const href = new URL(draftHref(record), window.location.href);
    window.history.replaceState(null, "", href);
    href.pathname += "/result";
    href.hash = "";
    href.searchParams.set("client_ref", record.clientRef);
    href.searchParams.set("draft_scope", JSON.stringify(record.scope));
    if (href.href.length > MAX_VERIFY_GET_URL_LENGTH) stripOptionalReturnParams(href);
    if (!includeValues) return href.href;
    const withValues = new URL(href.href);
    withValues.searchParams.set("draft_values", JSON.stringify(record.values));
    return withValues.href.length <= MAX_VERIFY_GET_URL_LENGTH ? withValues.href : href.href;
  }

  function blockedNoticeMessage(record) {
    if (isRecheckableMultilineConflict(record)) {
      return typeof window.fetch === "function"
        ? "正在核实这笔草稿的保存结果，原输入与所选原件均保留…"
        : "这笔草稿的保存结果待核实，原输入与所选原件均保留。请先点击“查看保存结果”核实；不会重复创建账单。";
    }
    return record?.serverResult === "conflict"
      ? "这份草稿的提交编号已被另一笔记录使用，原输入仍在。请先核对流水，或另记一笔。"
      : "这份草稿暂不能提交，输入仍在。请先核对流水与当前账号、账本。";
  }

  function showPhase(record) {
    const restored = !!record;
    form.dataset.manualDraftPhase = phase;
    form.dataset.manualDraftRestored = String(restored);
    result.hidden = !restored;
    if (record) result.href = resultLookupHref(record, true);
    const heading = document.querySelector("[data-manual-heading]");
    if (heading) heading.textContent = restored ? "上次的记录还在" : "记一笔";
    fields.disabled = false;
    readOnly(phase !== "editing");
    form.dispatchEvent(new CustomEvent("ticketbox:funding-state"));
    submit.disabled = phase === "blocked" || selecting || selectionFailed;
    submit.textContent = phase === "submitted" ? "继续原提交" : "记下这笔支出";
    syncContinueAvailability();
    const deferConflictActions = phase === "blocked" && isRecheckableMultilineConflict(record);
    actions.hidden = phase === "editing" || deferConflictActions;
    if (phase === "submitted") {
      notice("还未确认保存结果。可以先查看结果；继续提交仍是原来这一笔。", "submitted");
    } else if (phase === "blocked") {
      notice(blockedNoticeMessage(record), "blocked");
    } else {
      notice(restored ? "草稿已恢复，继续这一笔。" : "填写后自动保留在此浏览器。", "editing");
    }
  }

  function isValidRecurringOrigin(saved) {
    const series = saved.return_recurring_public_id || "";
    const month = saved.return_month || "";
    return saved.return_to === "recurring_occurrence" &&
      /^[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12}$/i.test(series) &&
      /^\d{4}-(0[1-9]|1[0-2])$/.test(month);
  }

  const ORIGIN_FIELD_LIMITS = {
    return_month: 10,
    return_payment_month: 10,
    return_filter: 32,
    return_page: 10,
    return_tag: 64,
    return_category: 64,
    return_home_currency_code: 8,
  };

  function originFieldMaxLength(name, returnTo) {
    if (name === "return_query") return returnTo === "recurring_occurrence" ? 150 : 80;
    return ORIGIN_FIELD_LIMITS[name] || 0;
  }

  function appendBoundedOriginFields(saved, originFields, parts) {
    for (const name of originFields) {
      const value = String(saved[name] || "").trim();
      const maxLen = originFieldMaxLength(name, saved.return_to);
      if (!value || !maxLen || Array.from(value).length > maxLen) continue;
      const encoded = encodeURIComponent(name) + "=" + encodeURIComponent(saved[name]);
      if (parts.join("&").length + encoded.length <= 3200) parts.push(encoded);
    }
  }

  function draftHref(record) {
    const saved = record.values;
    const parts = [];
    function add(name, value) {
      parts.push(encodeURIComponent(name) + "=" + encodeURIComponent(value));
    }
    const ledger = form.elements.namedItem("ledger_id");
    if (ledger && ledger.value) add("ledger_id", ledger.value);
    const originFields = [];
    if (isValidRecurringOrigin(saved)) {
      add("return_to", "recurring_occurrence");
      add("return_recurring_public_id", saved.return_recurring_public_id);
      add("return_month", saved.return_month);
      originFields.push("return_payment_month", "return_query");
      const payment = saved.return_payment_expense_id || "";
      if (/^[1-9]\d{0,9}$/.test(payment) && Number(payment) <= 2147483647) {
        add("return_payment_expense_id", payment);
      }
    }
    if (["confirmed", "pending"].includes(saved.return_to)) {
      add("return_to", saved.return_to);
      originFields.push("return_month", "return_filter", "return_page", "return_tag", "return_query", "return_category", "return_home_currency_code");
    }
    appendBoundedOriginFields(saved, originFields, parts);
    return "/web/expenses/new" + (parts.length ? "?" + parts.join("&") : "") + "#manual-" + record.clientRef;
  }

  function renderShelf() {
    const inspected = drafts.inspect
      ? drafts.inspect(scope)
      : {records: drafts.list(scope), unreadableCount: 0, unattributableErrorCount: 0};
    const {records, unreadableCount, unattributableErrorCount = 0} = inspected;
    const list = shelf.querySelector("[data-manual-draft-list]");
    list.replaceChildren();
    records.forEach(record => {
      const item = document.createElement("li");
      const link = document.createElement("a");
      link.href = draftHref(record);
      link.textContent = [record.values.currency_code, record.values.amount_major || "未填金额",
        record.values.merchant].filter(Boolean).join(" · ");
      const detail = document.createElement("span");
      detail.textContent = !drafts.matches(record.scope, scope) ? "旧浏览器身份，待核对" :
        record.phase === "submitted" ? "保存结果待确认" : record.phase === "blocked" ? "待核对" : "未提交";
      item.append(link, detail);
      list.appendChild(item);
    });
    if (unreadableCount > 0) {
      const warning = document.createElement("li");
      warning.setAttribute("data-manual-draft-unreadable", String(unreadableCount));
      warning.textContent = `有 ${unreadableCount} 条本地草稿读取失败，原记录已保留，请刷新或检查浏览器存储。`;
      list.appendChild(warning);
    }
    if (unattributableErrorCount > 0) {
      const warning = document.createElement("li");
      warning.setAttribute("data-manual-draft-storage-warning", "1");
      warning.textContent = "浏览器本地草稿存储存在无法解析的异常记录，原记录已保留，请检查浏览器存储。";
      list.appendChild(warning);
    }
    shelf.querySelector("[data-manual-draft-count]").textContent = String(records.length);
    shelf.hidden = records.length === 0 && unreadableCount === 0 && unattributableErrorCount === 0;
  }

  function persist(nextPhase, afterSave = "") {
    if (retained && !drafts.read(currentRef)) throw Error("draft_removed");
    const record = drafts.save(scope, currentRef, nextPhase, values(), "", afterSave);
    retained = true;
    window.history.replaceState(null, "", draftHref(record));
    return record;
  }

  function fragmentRef() {
    const match = /^#manual-([a-f0-9]{32})$/.exec(window.location.hash);
    return match ? match[1] : null;
  }

  function freshClientRef() {
    if (window.crypto?.randomUUID) return window.crypto.randomUUID().replaceAll("-", "");
    return nativeRef;
  }

  function extractMatchingAck(doc, expectedRef) {
    const ackNode = doc.querySelector("[data-manual-draft-ack]");
    if (!ackNode) return null;
    const ack = JSON.parse(ackNode.getAttribute("data-manual-draft-ack") || "null");
    if (!ack || ack.clientRef !== expectedRef || !drafts.matches(ack.scope, scope)) return null;
    return ack;
  }

  function readReceiptCheck(doc, expectedSerialized) {
    const checkNode = doc.querySelector("[data-manual-receipt-check]");
    if (!checkNode) return null;
    const check = JSON.parse(checkNode.getAttribute("data-manual-receipt-check") || "null");
    if (!check || typeof check.status !== "string" || check.checkedValues !== expectedSerialized) return null;
    return check.status === "matched" || check.status === "conflict" ? check : null;
  }

  function isLiveSnapshotUnchanged(ref, expectedSerialized) {
    const live = drafts.read(ref);
    if (!live || !drafts.matches(live.scope, scope)) return false;
    return JSON.stringify(live.values) === expectedSerialized;
  }

  function extractReconciledDetailHref(doc) {
    const surface = doc.querySelector ? doc.querySelector("[data-manual-result-surface]") : null;
    if (!surface || typeof surface.querySelector !== "function") return "";
    const node = surface.querySelector("[data-manual-result-detail]");
    return node && typeof node.getAttribute === "function" ? (node.getAttribute("href") || "") : "";
  }

  function extractReconciledBannerMeta(doc, fallbackAmount) {
    const detailHref = extractReconciledDetailHref(doc);
    const amountLabel = doc.querySelector(".money-value")?.textContent.trim() || fallbackAmount;
    return {detailHref, amountLabel};
  }

  function hasMultilineNote(record) {
    return Boolean(record && typeof record.values?.note === "string" && /[\r\n]/.test(record.values.note));
  }

  function isRecheckableMultilineConflict(record) {
    return Boolean(!nativeResult && isConflictRecord(record) && hasMultilineNote(record));
  }

  function canReconcileDraftRecord(record) {
    if (typeof window.fetch !== "function" || !record) return false;
    if (isRecheckableMultilineConflict(record)) return true;
    if (isConflictRecord(record) || record.values.original_file) return false;
    return record.phase === "submitted" || record.phase === "blocked";
  }

  function ensureNativeAfterSaveInput(afterSave) {
    if (!afterSave) {
      if (nativeAfterSaveInput) {
        nativeAfterSaveInput.disabled = true;
        nativeAfterSaveInput.value = "";
        if (typeof nativeAfterSaveInput.remove === "function") nativeAfterSaveInput.remove();
        nativeAfterSaveInput = null;
      }
      return;
    }
    if (!nativeAfterSaveInput) {
      if (typeof form.appendChild !== "function") return;
      nativeAfterSaveInput = document.createElement("input");
      nativeAfterSaveInput.type = "hidden";
      nativeAfterSaveInput.name = "after_save";
      form.appendChild(nativeAfterSaveInput);
    }
    nativeAfterSaveInput.disabled = false;
    nativeAfterSaveInput.value = "continue";
  }

  function resetToNextDraft(nextValues, nextRef, nextUrl) {
    ensureNativeAfterSaveInput("");
    showInlineError("");
    const categoryInit = form.elements.namedItem("category_initial");
    if (categoryInit) categoryInit.value = nextValues.category || "其他";
    showValues(nextValues);
    retained = false;
    if (nextUrl) {
      window.history.replaceState(null, "", nextUrl);
    } else {
      const baseUrl = new URL(window.location.href);
      baseUrl.hash = "";
      window.history.replaceState(null, "", baseUrl);
    }
    activate(nextRef || freshClientRef(), false);
  }

  function resolveReconciledFundingAccounts(check) {
    const fundingEditor = form.querySelector("[data-funding-editor]");
    if (Array.isArray(check?.fundingAccounts)) {
      if (fundingEditor) {
        fundingEditor.dataset.accounts = JSON.stringify(check.fundingAccounts);
        form.dispatchEvent(new CustomEvent("ticketbox:funding-accounts-updated"));
      }
      return check.fundingAccounts;
    }
    try {
      return JSON.parse(fundingEditor?.dataset.accounts || "[]");
    } catch (_) {
      return [];
    }
  }

  function readEmbeddedFreshTimeForm() {
    const raw = form.dataset ? form.dataset.manualFreshTime : "";
    if (!raw) return null;
    try { return JSON.parse(raw); } catch (_) { return null; }
  }

  function readEmbeddedInitialDefaults() {
    const raw = form.dataset ? form.dataset.manualInitialValues : "";
    if (!raw) return null;
    try { return JSON.parse(raw); } catch (_) { return null; }
  }

  function formatCurrentLocalMinutes() {
    const now = new Date();
    const pad = n => String(n).padStart(2, "0");
    return `${now.getFullYear()}-${pad(now.getMonth() + 1)}-${pad(now.getDate())}T${pad(now.getHours())}:${pad(now.getMinutes())}`;
  }

  function resolveReconciledTimeForm(check) {
    if (check && check.timeForm && typeof check.timeForm === "object") {
      syncTimeFormControls(check.timeForm);
      return check.timeForm;
    }
    const embedded = readEmbeddedFreshTimeForm();
    if (embedded) {
      syncTimeFormControls(embedded);
      return embedded;
    }
    if (hadInitialDraftResult) return null;
    const tf = {};
    TIME_FIELD_NAMES.forEach(k => { if (nativeValues[k] !== undefined) tf[k] = nativeValues[k]; });
    return Object.keys(tf).length > 0 ? {...tf, wall_time: nativeValues.spent_at || ""} : null;
  }

  function reconciledContinuePayload(check) {
    const tf = resolveReconciledTimeForm(check);
    const fallbackWall = tf
      ? (tf.wall_time || "")
      : (hadInitialDraftResult ? formatCurrentLocalMinutes() : (nativeValues.spent_at || ""));
    const fallbackDate = tf ? (tf.user_local_date || "") : (/^\d{4}-\d{2}-\d{2}/.exec(fallbackWall)?.[0] || "");
    return {
      funding_accounts: resolveReconciledFundingAccounts(check),
      spent_at: fallbackWall,
      user_local_date: fallbackDate,
      time_form: tf,
    };
  }

  function appendRecurringReturnExtras(out, saved) {
    const pm = String(saved.return_payment_month || "").trim();
    if (pm === "all" || /^\d{4}-(0[1-9]|1[0-2])$/.test(pm)) out.searchParams.set("payment_month", pm);
    const q = String(saved.return_query || "").trim();
    if (q && Array.from(q).length <= 150) out.searchParams.set("q", q);
  }

  function buildReconciledRecurringReturnHref(saved, paymentId) {
    if (!isValidRecurringOrigin(saved)) return "";
    const out = new URL(`/web/recurring/${saved.return_recurring_public_id}/occurrence`, window.location.href);
    const ledger = form.elements.namedItem("ledger_id")?.value;
    if (ledger) out.searchParams.set("ledger_id", ledger);
    out.searchParams.set("month", saved.return_month);
    if (paymentId) out.searchParams.set("payment_id", paymentId);
    appendRecurringReturnExtras(out, saved);
    return out.href.length <= MAX_VERIFY_GET_URL_LENGTH ? (out.pathname + out.search) : "";
  }

  function extractSingleCarriedAccountId(fundingRaw) {
    try {
      const parsed = JSON.parse(fundingRaw || "[]");
      return Array.isArray(parsed) && parsed.length === 1 ? String(parsed[0]?.account_public_id || "") : "";
    } catch (_) {
      return "";
    }
  }

  function buildReconciledContinueHref(record, nextValues) {
    const base = new URL(draftHref({clientRef: record.clientRef, values: nextValues}).split("#")[0], window.location.href);
    const code = String(nextValues.currency_code || "").trim();
    if (code) base.searchParams.set("carried_currency", code);
    const cat = String(nextValues.category || "").trim();
    if (cat && cat !== "其他") base.searchParams.set("carried_category", cat);
    const acct = extractSingleCarriedAccountId(nextValues.funding_json);
    if (acct) base.searchParams.set("carried_account", acct);
    const merch = String(nextValues.merchant || "").trim();
    if (merch) {
      const withMerch = new URL(base.href);
      withMerch.searchParams.set("carried_merchant", merch);
      if (withMerch.href.length <= MAX_VERIFY_GET_URL_LENGTH) return withMerch.pathname + withMerch.search;
      base.searchParams.set("carried_from_ref", record.clientRef);
    }
    return base.href.length <= MAX_VERIFY_GET_URL_LENGTH ? (base.pathname + base.search) : "/web/expenses/new";
  }

  function buildReconciledSingleSaveHref(nextValues) {
    const baseUrl = new URL(window.location.href);
    baseUrl.hash = "";
    ["carried_currency", "carried_merchant", "carried_category", "carried_from_ref", "carried_account"]
      .forEach(k => baseUrl.searchParams.delete(k));
    if (isValidRecurringOrigin(nextValues)) {
      baseUrl.searchParams.set("return_to", "recurring_occurrence");
      baseUrl.searchParams.set("return_recurring_public_id", nextValues.return_recurring_public_id);
      baseUrl.searchParams.set("return_month", nextValues.return_month);
      if (nextValues.return_payment_expense_id) {
        baseUrl.searchParams.set("return_payment_expense_id", nextValues.return_payment_expense_id);
      }
    }
    return baseUrl.href.length <= MAX_VERIFY_GET_URL_LENGTH ? (baseUrl.pathname + baseUrl.search) : "/web/expenses/new";
  }

  function resolveSingleSaveScalarDefaults(record, check) {
    if (check && check.initialValues && typeof check.initialValues === "object") return check.initialValues;
    const embedded = readEmbeddedInitialDefaults();
    const home = embedded?.home_currency_code || nativeValues.home_currency_code || "CNY";
    if (isValidRecurringOrigin(record.values)) {
      const sameSeries = nativeValues.return_recurring_public_id === record.values.return_recurring_public_id;
      if (embedded && sameSeries) return embedded;
      if (sameSeries && (!hadInitialDraftResult || nativeValues.currency_code === "")) return nativeValues;
    }
    return {currency_code: home, home_currency_code: home, merchant: "", category: "其他"};
  }

  function isUnspecifiedCurrencyDefault(defaults) {
    return defaults.currency_unspecified === "1" || defaults.currency_code === "";
  }

  function buildCleanSingleSaveDraftValues(record, check, freshPayload) {
    const defaults = resolveSingleSaveScalarDefaults(record, check);
    const home = defaults.home_currency_code || defaults.currency_code || "CNY";
    const nextCurrency = isUnspecifiedCurrencyDefault(defaults) ? "" : (defaults.currency_code || home);
    const next = {
      ...defaults,
      amount_major: "",
      merchant: defaults.merchant || "",
      category: defaults.category || "其他",
      currency_code: nextCurrency,
      home_currency_code: home,
      note: "",
      original_file: "",
      category_choice: "",
      category_manual: "",
      funding_json: "[]",
    };
    delete next.currency_unspecified;
    drafts.fields.forEach(name => {
      if (name.startsWith("return_") && record.values[name] !== undefined) next[name] = record.values[name];
    });
    applyFreshTimeFields(next, freshPayload);
    return next;
  }

  function buildReconciledNextDraft(record, check, expenseId) {
    const wantsContinue = record.afterSave === "continue";
    const freshPayload = reconciledContinuePayload(check);
    const nextValues = wantsContinue
      ? buildContinuedDraftValues(record.values, freshPayload)
      : buildCleanSingleSaveDraftValues(record, check, freshPayload);
    const returnHref = check.returnHref || buildReconciledRecurringReturnHref(record.values, expenseId);
    syncContinueOrigin(
      {return_href: returnHref, return_payment_expense_id: isValidRecurringOrigin(record.values) ? expenseId : ""},
      nextValues,
    );
    const nextUrl = wantsContinue
      ? buildReconciledContinueHref(record, nextValues)
      : buildReconciledSingleSaveHref(nextValues);
    return {nextValues, nextUrl};
  }

  function presentOriginalHandoffPending(record, message) {
    actions.hidden = true;
    result.hidden = false;
    result.href = resultLookupHref(record, true);
    notice(message, "original-handoff-pending");
  }

  async function finalizeReconciledOriginalHandoff(doc, record, ack, check, attachHref, removeFn, turn) {
    const {amountLabel} = extractReconciledBannerMeta(doc, record.values.amount_major);
    const expenseId = ack?.originalTarget?.expenseId ? String(ack.originalTarget.expenseId) : "";
    const {nextValues, nextUrl} = buildReconciledNextDraft(record, check, expenseId);
    renderShelf();
    let cleanupNote = "";
    try { await removeFn(drafts.key(ack.clientRef)); } catch (_) { cleanupNote = "（浏览器旧缓存暂未清理）"; }
    showSavedBanner(
      "账单已保存，所选图片已保留" + cleanupNote + " · " + [amountLabel, record.values.merchant].filter(Boolean).join(" · "),
      attachHref,
      "继续添加原件",
    );
    if (turn === epoch) resetToNextDraft(nextValues, null, nextUrl);
  }

  async function completeReconciledOriginalHandoff(doc, record, ack, check, serializedValues, turn) {
    const handoffFn = window.TicketboxManualOriginal?.handoff;
    const removeFn = window.TicketboxDraftFiles?.remove;
    if (typeof handoffFn !== "function" || typeof removeFn !== "function") {
      presentOriginalHandoffPending(record, "账单已保存，所选图片仍保留在此浏览器。请点击“查看保存结果”继续添加原件；不会重复创建账单。");
      return;
    }
    try {
      const attachHref = await handoffFn(ack);
      if (turn !== epoch || !isLiveSnapshotUnchanged(record.clientRef, serializedValues)) return;
      if (!attachHref) {
        presentOriginalHandoffPending(record, "账单已保存，原件暂未接续完成。原稿与图片仍保留，请点击“查看保存结果”重试接续；不会重复创建账单。");
        return;
      }
      if (!drafts.acknowledge(ack, undefined, serializedValues)) return;
      await finalizeReconciledOriginalHandoff(doc, record, ack, check, attachHref, removeFn, turn);
    } catch (_) {
      if (turn === epoch) {
        presentOriginalHandoffPending(record, "账单已保存，原件暂未接续完成。原稿与图片仍保留，请点击“查看保存结果”重试接续；不会重复创建账单。");
      }
    }
  }

  async function applyReconciledReceipt(doc, record, ack, serializedValues, turn) {
    if (!isLiveSnapshotUnchanged(record.clientRef, serializedValues)) return;
    const check = readReceiptCheck(doc, serializedValues);
    const checkStatus = check ? check.status : "unproven";
    if (checkStatus === "conflict") {
      drafts.save(scope, record.clientRef, "blocked", record.values, "conflict");
      renderShelf();
      blocked("这份草稿的提交编号已被另一笔记录使用，原输入仍保留。请先核对流水，或另记一笔。");
      return;
    }
    if (checkStatus !== "matched") return;
    if (record.values.original_file) {
      await completeReconciledOriginalHandoff(doc, record, ack, check, serializedValues, turn);
      return;
    }
    if (!drafts.acknowledge(ack, undefined, serializedValues)) return;
    const {detailHref, amountLabel} = extractReconciledBannerMeta(doc, record.values.amount_major);
    const expenseId = ack?.originalTarget?.expenseId ? String(ack.originalTarget.expenseId) : "";
    const {nextValues, nextUrl} = buildReconciledNextDraft(record, check, expenseId);
    renderShelf();
    showSavedBanner("已自动找回上一笔保存结果 · " + [amountLabel, record.values.merchant].filter(Boolean).join(" · "), detailHref);
    resetToNextDraft(nextValues, null, nextUrl);
  }

  function readVerifyCsrfToken() {
    const meta = document.querySelector ? document.querySelector('meta[name="csrf-token"]') : null;
    const fromMeta = meta && typeof meta.getAttribute === "function" ? meta.getAttribute("content") : "";
    if (fromMeta) return fromMeta;
    return form.elements.namedItem("csrf_token")?.value || "";
  }

  function encodeVerifyFormBody(record, serializedValues) {
    const pairs = [
      ["client_ref", record.clientRef],
      ["draft_scope", JSON.stringify(record.scope)],
      ["draft_values", serializedValues],
    ];
    const csrf = readVerifyCsrfToken();
    if (csrf) pairs.push(["csrf_token", csrf]);
    return pairs.map(([k, v]) => encodeURIComponent(k) + "=" + encodeURIComponent(v)).join("&");
  }

  function requestReconcileHtml(record, serializedValues) {
    const inlineHref = resultLookupHref(record, true);
    if (inlineHref.includes("draft_values=")) {
      return window.fetch(inlineHref, {credentials: "same-origin", headers: {Accept: "text/html"}});
    }
    const postUrl = new URL(inlineHref);
    postUrl.searchParams.delete("client_ref");
    postUrl.searchParams.delete("draft_scope");
    return window.fetch(postUrl.href, {
      method: "POST",
      credentials: "same-origin",
      headers: {Accept: "text/html", "Content-Type": "application/x-www-form-urlencoded;charset=UTF-8"},
      body: encodeVerifyFormBody(record, serializedValues),
    });
  }

  function settleUnresolvedConflictRecheck(record, turn) {
    if (turn !== epoch || currentRef !== record.clientRef || phase !== "blocked") return;
    if (form.dataset.manualDraftState === "original-handoff-pending" || !actions.hidden) return;
    blocked("暂时未能核实这笔草稿的保存结果，原输入仍在。请点击“查看保存结果”核对流水，或另记一笔。");
  }

  async function reconcileSubmittedDraft(record, turn) {
    if (!canReconcileDraftRecord(record)) return;
    form.dataset.manualReconciling = "1";
    try {
      const serializedValues = JSON.stringify(record.values);
      const response = await requestReconcileHtml(record, serializedValues);
      if (!response.ok || turn !== epoch) return;
      const htmlText = await response.text();
      const canApplyPhase = phase === "submitted" || (phase === "blocked" && hasMultilineNote(record));
      if (turn !== epoch || currentRef !== record.clientRef || !canApplyPhase) return;
      const doc = new window.DOMParser().parseFromString(htmlText, "text/html");
      const ack = extractMatchingAck(doc, record.clientRef);
      if (ack) await applyReconciledReceipt(doc, record, ack, serializedValues, turn);
    } catch (_) { /* Read-only reconciliation is opportunistic; keep immutable submitted state on failure. */ }
    finally {
      delete form.dataset.manualReconciling;
      settleUnresolvedConflictRecheck(record, turn);
    }
  }

  function waitForLockRelease(ref, mustExist, turn) {
    if (typeof window.AbortController !== "function") return;
    lockWaiter = new window.AbortController();
    window.navigator.locks.request(drafts.key(ref), {signal: lockWaiter.signal}, function () {
      if (turn === epoch) window.setTimeout(() => { if (turn === epoch) activate(ref, mustExist); }, 0);
    }).catch(function () {});
  }

  function showOriginal() {
    const metadata = findControl("original_file")?.value;
    if (!original) {
      const deferringRecheck = isRecheckableMultilineConflict(drafts.read(currentRef));
      if (metadata && !deferringRecheck) blocked("原件工具暂未加载，原稿与图片仍保留。请重新打开此页再继续。");
      return;
    }
    const ref = currentRef, turn = epoch;
    original.querySelector("[data-manual-original-label]").textContent = metadata ? "已保留所选图片" : "没有小票也可以记账";
    original.open = !!metadata;
    syncContinueAvailability();
    void preview.show(async () => {
      try { return await window.TicketboxManualOriginal.read(scope, ref, metadata); }
      catch (error) {
        if (turn === epoch) {
          selectionFailed = true;
          submit.disabled = true;
          syncContinueAvailability();
          const msg = phase === "editing"
            ? "所选原文件暂时无法读取。原稿仍保留，请恢复浏览器存储，或重新选择图片。"
            : "所选原文件暂时无法读取。原稿仍保留，请恢复浏览器存储后再核对。";
          notice(msg, "storage-error");
        }
        throw error;
      }
    }, phase !== "editing");
  }

  async function selectOriginal(source) {
    if (!held || phase !== "editing" || selecting) return;
    const turn = epoch, ref = currentRef;
    selecting = true;
    readOnly(true);
    submit.disabled = true;
    notice("正在保留所选图片，请暂时留在此页…", "selecting");
    try {
      persist("editing");
      const metadata = source ? await window.TicketboxManualOriginal.retain(scope, ref, source) : "";
      if (turn !== epoch) return;
      form.elements.namedItem("original_file").value = metadata;
      omitted.delete("original_file");
      persist("editing");
      selectionFailed = false;
      file.value = "";
      showOriginal();
      notice("原稿与所选图片已保留，尚未提交。", "editing");
    } catch (_) {
      if (turn !== epoch) return;
      selectionFailed = true;
      notice("图片尚未保留，这次没有发送。请保留此页，检查浏览器存储或重新选择图片。", "storage-error");
    } finally {
      if (turn === epoch) {
        selecting = false;
        readOnly(phase !== "editing");
        submit.disabled = selectionFailed || phase === "blocked";
        syncContinueAvailability();
      }
    }
  }

  function restoreNativeRejectedDraft(ref, record) {
    phase = "editing";
    form.dataset.manualDraftPhase = phase;
    const rejectedValues = {...nativeValues, original_file: record ? record.values.original_file : ""};
    showValues(rejectedValues);
    drafts.save(scope, ref, "editing", rejectedValues, "rejected");
    retained = true;
  }

  function syncNativeBlockedDraft(ref, record) {
    if (ref !== nativeRef || nativeResult !== "blocked") return;
    phase = "blocked";
    if (!record) return;
    drafts.save(scope, ref, phase, record.values, nativeErrorCode === "idempotency_key_reused" ? "conflict" : "");
  }

  function isConflictRecord(record) {
    if (!record) return false;
    return record.serverResult === "conflict";
  }

  function initialRestoredPhase(record, isStoredConflict) {
    const base = record ? record.phase : "editing";
    if (base !== "blocked") return base;
    return nativeResult || isStoredConflict ? "blocked" : "submitted";
  }

  function restoreStoredDraftValues(ref, record, isStoredConflict) {
    if (ref === nativeRef && nativeResult === "rejected") {
      restoreNativeRejectedDraft(ref, record);
      return;
    }
    if (!record) return;
    const isNativeBlocked = ref === nativeRef && nativeResult === "blocked";
    form.dataset.manualDraftPhase = isStoredConflict || isNativeBlocked ? "blocked" : phase;
    showValues(record.values);
  }

  function restoreCompatibleDraft(ref, record, turn) {
    const isStoredConflict = isConflictRecord(record);
    phase = initialRestoredPhase(record, isStoredConflict);
    restoreStoredDraftValues(ref, record, isStoredConflict);
    syncNativeBlockedDraft(ref, record);
    showPhase(drafts.read(ref) || record);
    showOriginal();
    const shouldReconcile = (phase === "submitted" && record && !isStoredConflict) ||
      isRecheckableMultilineConflict(record);
    if (shouldReconcile) void reconcileSubmittedDraft(record, turn);
  }

  function applyAcquiredDraft(ref, mustExist, turn) {
    held = true;
    currentRef = ref;
    refInput.value = ref;
    const record = drafts.read(ref);
    retained = !!record;
    if (!record && mustExist) {
      blocked("这份草稿已收起或已被移除。请先核对流水；需要时另记一笔。");
    } else if (record && !drafts.matches(record.scope, scope)) {
      if (drafts.matches(record.scope, scope, false)) {
        form.dataset.manualDraftPhase = "blocked";
        showValues(record.values);
        blocked("浏览器身份已更新。这是旧身份的草稿，仅供核对，不会换成新身份重提。");
      } else {
        blocked("这份草稿属于其他账号、账本或数据版本，不能在这里继续。");
      }
    } else {
      restoreCompatibleDraft(ref, record, turn);
    }
    nativeResult = "";
    nativeErrorCode = "";
    return new Promise(resolve => { release = resolve; });
  }

  function activate(ref, mustExist) {
    const turn = ++epoch;
    if (mustExist) hideSavedBanner();
    if (lockWaiter) { lockWaiter.abort(); lockWaiter = null; }
    if (release) release();
    held = false;
    release = null;
    posting = false;
    selecting = selectionFailed = false;
    preview?.show(async () => null, false);
    result.hidden = true;
    fields.disabled = true;
    submit.disabled = true;
    syncContinueAvailability();
    notice("正在打开草稿…", "opening");
    window.navigator.locks.request(drafts.key(ref), {ifAvailable: true}, function (lock) {
      if (turn !== epoch) return;
      if (!lock) {
        fields.disabled = true;
        actions.hidden = false;
        notice("这一笔正在另一个标签页编辑。请回到那个页面，或另记一笔。", "locked");
        waitForLockRelease(ref, mustExist, turn);
        return;
      }
      return applyAcquiredDraft(ref, mustExist, turn);
    }).catch(function () {
      if (turn !== epoch) return;
      held = false;
      blocked("浏览器草稿暂时无法读取，原有内容未被覆盖。请保留此页，检查浏览器存储后再试。");
    });
  }

  function carriedFundingJson(previousFundingRaw, updatedAccounts, nextCurrency) {
    try {
      const parsed = JSON.parse(previousFundingRaw || "[]");
      if (!Array.isArray(parsed) || parsed.length !== 1) return "[]";
      const prev = parsed[0];
      const live = (updatedAccounts || []).find(a => a.public_id === prev.account_public_id && !a.archived && a.credit_kind !== "one_off");
      if (!live) return "[]";
      const componentId = window.crypto?.randomUUID ? window.crypto.randomUUID() : prev.component_id;
      return JSON.stringify([{
        component_id: componentId,
        account_public_id: live.public_id,
        account_row_version: live.row_version,
        account_currency: live.currency_code,
        account_name: live.name,
        expense_currency: nextCurrency,
        expense_amount: "",
        account_amount: "",
      }]);
    } catch (_) {
      return "[]";
    }
  }

  function updateRecentMerchantChips(recentItems) {
    const container = form.querySelector("[data-recent-merchants]");
    if (!container || !Array.isArray(recentItems)) return;
    container.replaceChildren();
    recentItems.forEach(item => {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "category-choice";
      btn.dataset.recentMerchant = item.merchant;
      btn.dataset.recentCategory = item.category;
      btn.textContent = item.merchant;
      container.appendChild(btn);
    });
    container.hidden = recentItems.length === 0;
  }

  function isIdempotencyConflictPayload(payload) {
    const code = String(payload.error_code || "");
    const msg = String(payload.error || "");
    return code === "idempotency_key_reused" || msg === "idempotency_key_reused" || msg.includes("幂等键已被另一请求使用");
  }

  function handleContinueErrorResponse(payload, submittedSnapshot) {
    hideSavedBanner();
    posting = false;
    if (payload.draft_result === "rejected") {
      drafts.save(scope, currentRef, "editing", submittedSnapshot, "rejected");
      phase = "editing";
      showValues(submittedSnapshot);
      showPhase(drafts.read(currentRef));
      showInlineError(payload.error || "请检查输入后重试。");
      return;
    }
    if (drafts.read(currentRef)) {
      drafts.save(scope, currentRef, "blocked", submittedSnapshot, isIdempotencyConflictPayload(payload) ? "conflict" : "");
      renderShelf();
    }
    const errMsg = payload.message || payload.error || "";
    showInlineError(errMsg);
    blocked(errMsg || "这份草稿暂不能提交，输入仍在。");
  }

  function formatUtcOffsetLabel(seconds, isOriginal) {
    const sign = seconds >= 0 ? "+" : "−";
    const abs = Math.abs(seconds);
    const hh = String(Math.floor(abs / 3600)).padStart(2, "0");
    const mm = String(Math.floor((abs % 3600) / 60)).padStart(2, "0");
    return "UTC " + sign + hh + ":" + mm + (isOriginal ? "（原选择）" : "");
  }

  function rebuildOffsetSelect(offsetSelect, tf) {
    const opts = Array.isArray(tf.offset_options) ? tf.offset_options : [];
    const cur = String(tf.source_utc_offset_seconds || "");
    offsetSelect.replaceChildren();
    const emptyOpt = document.createElement("option");
    emptyOpt.value = "";
    emptyOpt.textContent = "按时区确定；重复时刻先提示";
    offsetSelect.appendChild(emptyOpt);
    if (cur && !opts.map(String).includes(cur)) {
      const origOpt = document.createElement("option");
      origOpt.value = cur;
      origOpt.textContent = formatUtcOffsetLabel(Number(cur), true);
      offsetSelect.appendChild(origOpt);
    }
    opts.forEach(sec => {
      const opt = document.createElement("option");
      opt.value = String(sec);
      opt.textContent = formatUtcOffsetLabel(Number(sec), false);
      offsetSelect.appendChild(opt);
    });
  }

  function syncTimeFormControls(tf) {
    if (!tf) return;
    const wallInput = form.elements.namedItem("spent_at");
    if (wallInput && tf.wall_input_type) wallInput.type = tf.wall_input_type;
    const offsetSelect = form.elements.namedItem("source_utc_offset_seconds");
    if (offsetSelect && offsetSelect.tagName === "SELECT") rebuildOffsetSelect(offsetSelect, tf);
    const zoneSummary = form.querySelector("[data-manual-time] .product-disclosure > summary");
    if (zoneSummary) zoneSummary.textContent = "发生地区与账务归属" + (tf.source_timezone ? " · " + tf.source_timezone : "");
  }

  function applyFreshTimeFields(nextValues, payload) {
    const tf = payload.time_form;
    if (tf) {
      nextValues.spent_at = tf.wall_time ?? (nextValues.spent_at || "");
      TIME_FIELD_NAMES.forEach(key => {
        if (tf[key] !== undefined) nextValues[key] = String(tf[key]);
      });
      return;
    }
    if (payload.spent_at) {
      nextValues.spent_at = payload.spent_at;
      if (nextValues.time_precision !== undefined) nextValues.time_precision = "instant";
      if (nextValues.source_utc_offset_seconds !== undefined) nextValues.source_utc_offset_seconds = "";
    }
    if (nextValues.user_local_date !== undefined && payload.user_local_date) nextValues.user_local_date = payload.user_local_date;
    if (nextValues.accounting_date !== undefined) nextValues.accounting_date = "";
  }

  function buildContinuedDraftValues(submittedSnapshot, payload) {
    const oneOff = submittedSnapshot.category_choice === "one_off";
    const nextValues = {
      ...submittedSnapshot,
      amount_major: "",
      note: "",
      original_file: "",
      category: oneOff ? "其他" : (submittedSnapshot.category || "其他"),
      category_choice: "",
      category_manual: "",
      funding_json: carriedFundingJson(submittedSnapshot.funding_json, payload.funding_accounts, submittedSnapshot.currency_code),
    };
    applyFreshTimeFields(nextValues, payload);
    return nextValues;
  }

  function syncContinueOrigin(payload, nextValues) {
    const topReturn = document.querySelector("[data-task-return-label]")?.closest?.("a");
    if (topReturn && payload.return_href) topReturn.href = payload.return_href;
    if (!payload.return_payment_expense_id) return;
    let paymentInput = findControl("return_payment_expense_id");
    if (!paymentInput && typeof form.appendChild === "function") {
      paymentInput = document.createElement("input");
      paymentInput.type = "hidden";
      paymentInput.name = "return_payment_expense_id";
      form.appendChild(paymentInput);
      controls.push(paymentInput);
    }
    if (paymentInput) nextValues.return_payment_expense_id = String(payload.return_payment_expense_id);
  }

  function applyContinueSuccess(payload, submittedSnapshot) {
    if (!drafts.acknowledge(payload.ack)) {
      posting = false;
      showPhase(drafts.read(currentRef));
      return;
    }
    const fundingEditor = form.querySelector("[data-funding-editor]");
    if (fundingEditor && Array.isArray(payload.funding_accounts)) {
      fundingEditor.dataset.accounts = JSON.stringify(payload.funding_accounts);
      form.dispatchEvent(new CustomEvent("ticketbox:funding-accounts-updated"));
    }
    syncTimeFormControls(payload.time_form);
    updateRecentMerchantChips(payload.recent_merchants);
    renderShelf();
    showSavedBanner("已记下 " + payload.saved_summary + "，继续记下一笔", payload.detail_href);
    const nextValues = buildContinuedDraftValues(submittedSnapshot, payload);
    syncContinueOrigin(payload, nextValues);
    resetToNextDraft(nextValues, payload.next_client_ref, payload.continue_href);
    window.setTimeout(() => {
      const amountField = form.elements.namedItem("amount_major");
      if (amountField) amountField.focus();
    }, 0);
  }

  function restoreAfterPersistFailure(message) {
    const lockedSubmitted = phase === "submitted";
    posting = false;
    ensureNativeAfterSaveInput("");
    readOnly(lockedSubmitted);
    submit.disabled = selectionFailed;
    syncContinueAvailability();
    notice(message, lockedSubmitted ? "submitted" : "storage-error");
  }

  function persistSubmittedBeforePost() {
    try {
      persist("submitted", "continue");
      return true;
    } catch (_) {
      restoreAfterPersistFailure("草稿尚未保留，这次没有发送。请保留此页，检查浏览器存储后再试。");
      return false;
    }
  }

  async function submitAndContinue() {
    const turn = epoch;
    const submittedSnapshot = values();
    if (!persistSubmittedBeforePost()) return;
    phase = "submitted";
    posting = true;
    showInlineError("");
    readOnly(true);
    controls.forEach(control => { if (control.tagName === "SELECT") control.disabled = omitted.has(control.name); });
    const body = new window.FormData(form);
    readOnly(true);
    body.set("after_save", "continue");
    submit.disabled = true;
    notice("正在保存这笔支出…", "submitting");
    try {
      const response = await window.fetch(form.action, {
        method: "POST",
        body,
        credentials: "same-origin",
        headers: {"X-Ticketbox-Manual-Continue": "1", Accept: "application/json"},
      });
      const payload = await response.json();
      if (turn !== epoch) return;
      if (!response.ok) { handleContinueErrorResponse(payload, submittedSnapshot); return; }
      if (!payload.ack || payload.ack.clientRef !== currentRef || !drafts.matches(payload.ack.scope, scope)) {
        posting = false;
        showPhase(drafts.read(currentRef));
        return;
      }
      applyContinueSuccess(payload, submittedSnapshot);
    } catch (_) {
      if (turn === epoch) { posting = false; showPhase(drafts.read(currentRef)); }
    }
  }

  form.addEventListener("invalid", function (event) {
    if (options.contains(event.target)) options.open = true;
  }, true);
  form.querySelectorAll(".manual-expense-options").forEach(disclosure => {
    disclosure.open = disclosure.dataset.startExpanded !== "false";
  });
  showSummaries();

  function syncManualCategoryFlag() {
    if (!categoryManual) return;
    categoryManual.value = manualCategorySelected ? "1" : "";
    categoryManual.disabled = false;
    omitted.delete("category_manual");
  }

  function updateCategoryChoice(manualPicked) {
    if (manualPicked !== null) manualCategorySelected = manualPicked;
    syncManualCategoryFlag();
    if (!categoryIntent) return;
    categoryIntent.value = categoryOneOff?.checked ? "one_off" : (manualCategorySelected ? "manual" : "");
    categoryIntent.disabled = false;
    omitted.delete("category_choice");
  }

  function handleCategoryInput(event) {
    if ((!event.isTrusted && !event.ticketboxUserPick) || phase !== "editing") return;
    if (event.target.name === "category") updateCategoryChoice(true);
    else if (event.target === categoryOneOff) updateCategoryChoice(null);
  }

  function applySpentAtInputToPrecision(raw, prec, ld, off) {
    if (/^\d{4}-\d{2}-\d{2}$/.test(raw)) {
      if (ld) ld.value = raw;
      if (prec.type === "hidden") prec.value = "date_only";
      return;
    }
    if (!/^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}/.test(raw)) return;
    if (ld) ld.value = raw.slice(0, 10);
    if (prec.value === "date_only") prec.value = "instant";
    if (off && off.type === "hidden") off.value = "";
  }

  function handleTimeControlInput(event) {
    if (phase !== "editing" || !event.target || omitted.has("time_precision")) return;
    const prec = findControl("time_precision");
    if (!prec) return;
    if (event.target.name === "spent_at") {
      applySpentAtInputToPrecision((event.target.value || "").trim(), prec, findControl("user_local_date"), findControl("source_utc_offset_seconds"));
    } else if (event.target.name === "user_local_date" && event.target.value && !(findControl("spent_at")?.value || "").trim()) {
      prec.value = "date_only";
    }
  }

  function handleCurrencyInput(event) {
    if (event.target?.name !== "currency_code") return;
    syncCurrencyConstraints();
    if (event.target.value) showInlineError("");
  }

  form.addEventListener("input", function (event) {
    handleCategoryInput(event);
    handleTimeControlInput(event);
    handleCurrencyInput(event);
    showSummaries();
    if (!held || phase !== "editing" || selecting || selectionFailed) return;
    try {
      persist("editing");
      notice("草稿已保留在此浏览器，尚未提交。", "editing");
    } catch (_) {
      notice("最新输入未能保留。请勿关闭此页；浏览器存储恢复后可继续提交。", "storage-error");
    }
  });

  form.addEventListener("change", function (event) {
    if (event.target?.name !== "currency_code") return;
    handleCurrencyInput(event);
    if (!held || phase !== "editing" || selecting || selectionFailed) return;
    try { persist("editing"); } catch (_) {}
  });

  try {
    scope = JSON.parse(form.dataset.manualDraftScope);
    renderShelf();
    if (!window.navigator.locks) throw Error("locking_unavailable");
  } catch (_) {
    if (fragmentRef() || nativeResult === "blocked") {
      blocked("此浏览器暂不能安全打开保留的草稿。请先核对流水，或另开表单记账。");
    } else {
      notice("此浏览器不能保留草稿，离开前请完成记账或复制输入。", "unavailable");
    }
    return;
  }

  function activateInteractiveEnhancements() {
    for (const name of ["category_one_off_present", "category_initial"]) {
      const marker = form.elements.namedItem(name);
      if (marker) marker.disabled = true;
    }
    const recentContainer = form.querySelector("[data-recent-merchants]");
    if (recentContainer && recentContainer.childElementCount > 0) recentContainer.hidden = false;
  }

  function applyRecentMerchantChip(chip) {
    const merchantInput = form.elements.namedItem("merchant");
    const categoryInput = form.elements.namedItem("category");
    if (!merchantInput || merchantInput.readOnly) return false;
    merchantInput.value = chip.dataset.recentMerchant || "";
    if (categoryInput && !categoryInput.readOnly) {
      const pairedCategory = chip.dataset.recentCategory || "";
      if (pairedCategory) {
        categoryInput.value = pairedCategory;
        syncCategoryButtons(pairedCategory);
        updateCategoryChoice(false);
      } else if (!manualCategorySelected) {
        categoryInput.value = "其他";
        syncCategoryButtons("其他");
        updateCategoryChoice(false);
      }
    }
    return true;
  }

  activateInteractiveEnhancements();

  form.addEventListener("click", function (event) {
    const chip = event.target.closest?.("[data-recent-merchant]");
    if (!chip || !held || phase !== "editing" || selecting || selectionFailed) return;
    if (!applyRecentMerchantChip(chip)) return;
    showSummaries();
    try {
      persist("editing");
      notice("已填入常用商家与分类，尚未提交。", "editing");
    } catch (_) {
      notice("最新输入未能保留。请勿关闭此页；浏览器存储恢复后可继续提交。", "storage-error");
    }
  });

  function resolveSubmittedRetryRecord() {
    if (phase !== "submitted") return null;
    const record = drafts.read(currentRef);
    if (!record || !drafts.matches(record.scope, scope)) throw Error("draft_missing");
    showValues(record.values);
    return record;
  }

  function resolveSubmitContinueIntent(event, existingRecord) {
    if (existingRecord) return existingRecord.afterSave === "continue";
    return Boolean(continueSubmit && event.submitter === continueSubmit);
  }

  function hasMissingEditingCurrency() {
    if (phase !== "editing") return false;
    const currencyEl = findControl("currency_code");
    if (!currencyEl || (currencyEl.value || "").trim()) return false;
    showInlineError("请先核对并选择这笔支出的原币种。");
    currencyEl.focus?.();
    return true;
  }

  function canBeginManualSubmit() {
    if (!held || phase === "blocked" || posting || selecting || selectionFailed) return false;
    return !hasMissingEditingCurrency();
  }

  form.addEventListener("submit", function (event) {
    if (!canBeginManualSubmit()) {
      event.preventDefault();
      return;
    }
    try {
      const existingRecord = resolveSubmittedRetryRecord();
      const continueIntent = resolveSubmitContinueIntent(event, existingRecord);
      if (continueIntent && typeof window.fetch === "function" && typeof window.FormData === "function") {
        event.preventDefault();
        void submitAndContinue();
        return;
      }
      const nativeAfterSave = continueIntent ? "continue" : "";
      persist("submitted", nativeAfterSave);
      ensureNativeAfterSaveInput(nativeAfterSave);
      phase = "submitted";
      posting = true;
      readOnly(true);
      controls.forEach(control => {
        if (control.tagName === "SELECT") control.disabled = omitted.has(control.name);
      });
      submit.disabled = true;
      notice("正在保存这笔支出…", "submitting");
    } catch (_) {
      event.preventDefault();
      restoreAfterPersistFailure("提交内容未能保留，这次没有发送。请勿关闭此页，检查浏览器存储后再试。");
    }
  });

  window.addEventListener("pagehide", function () {
    ++epoch;
    if (lockWaiter) { lockWaiter.abort(); lockWaiter = null; }
    held = false;
    fields.disabled = true;
    submit.disabled = true;
    if (release) release();
    release = null;
  });
  if (original) {
    original.hidden = false;
    file.addEventListener("change", () => { if (file.files[0]) void selectOriginal(file.files[0]); });
    removeFile.addEventListener("click", () => { void selectOriginal(null); });
    window.addEventListener("beforeunload", event => {
      if (selecting || selectionFailed) { event.preventDefault(); event.returnValue = ""; }
    });
  }
  window.addEventListener("pageshow", function (event) {
    if (event.persisted) {
      const requested = fragmentRef();
      activate(requested || currentRef, !!requested || retained);
    }
  });
  window.addEventListener("hashchange", function () {
    const ref = fragmentRef();
    if (ref && ref !== currentRef) activate(ref, true);
  });
  window.addEventListener("storage", function () {
    try { renderShelf(); } catch (_) { shelf.hidden = true; }
  });
  const requested = nativeResult ? null : fragmentRef();
  activate(requested || nativeRef, !!requested);
})(window, document);
