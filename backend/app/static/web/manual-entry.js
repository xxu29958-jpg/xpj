/* Progressive native-form consumer. The server remains the sole command owner. */
(function (window, document) {
  "use strict";
  const form = document.querySelector("[data-manual-draft-scope]");
  if (!form) return;
  const drafts = window.TicketboxManualDrafts;
  const fields = form.querySelector("[data-manual-edit-fields]");
  const submit = form.querySelector("[data-manual-submit]");
  const rawNext = form.querySelector("[data-manual-next-entry]");
  const nextBtn = rawNext?.tagName === "BUTTON" ? rawNext : null;
  const status = form.querySelector("[data-manual-draft-status]");
  const result = form.querySelector("[data-manual-result]");
  const options = form.querySelector("[data-manual-options]");
  const recentBox = form.querySelector("[data-recent-merchants]");
  const actions = document.querySelector("[data-manual-draft-actions]");
  const shelf = document.querySelector("[data-manual-draft-shelf]");
  const rawError = document.querySelector("[data-manual-error]");
  const errorBox = rawError?.hasAttribute?.("data-manual-error") ? rawError : null;
  const rawSaved = document.querySelector("[data-manual-saved-banner]");
  const savedBanner = rawSaved?.hasAttribute?.("data-manual-saved-banner") ? rawSaved : null;
  const controls = drafts.fields.map(name => form.elements.namedItem(name)).filter(Boolean);
  const omitted = new Set();
  const categoryIntent = form.elements.namedItem("category_choice");
  const categoryOneOff = form.querySelector("[data-category-one-off]");
  const refInput = form.elements.namedItem("client_ref");
  const nativeRef = refInput.value;
  let nativeResult = form.dataset.manualDraftResult;
  let scope;
  let currentRef = nativeRef;
  let phase = "editing";
  let held = false;
  let release = null;
  let epoch = 0;
  let retained = false;
  let posting = false;
  const preview = window.TicketboxAttachmentEntry?.originalSelection(form);
  const original = preview && window.TicketboxManualOriginal ? form.querySelector("[data-manual-original]") : null;
  const file = form.querySelector("[data-manual-original-file]");
  const removeFile = form.querySelector("[data-manual-original-remove]");
  let selecting = false;
  let selectionFailed = false;

  const returnNames = [
    "return_to", "return_recurring_public_id", "return_month", "return_payment_expense_id",
    "return_filter", "return_page", "return_tag", "return_query", "return_category",
    "return_home_currency_code", "return_payment_month",
  ];

  function notice(message, state) {
    status.textContent = message;
    status.hidden = false;
    form.dataset.manualDraftState = state;
    form.dataset.manualDraftPhase = phase;
  }

  function showError(message) {
    if (!errorBox) return;
    errorBox.textContent = message || "";
    errorBox.hidden = !message;
  }

  function hideSaved() {
    if (savedBanner) savedBanner.hidden = true;
  }

  function showSaved(summary, detailHref, prefix) {
    if (!savedBanner || !summary) return;
    const textNode = savedBanner.querySelector("[data-manual-saved-text]");
    const linkNode = savedBanner.querySelector("[data-manual-saved-link]");
    if (textNode) textNode.textContent = prefix + summary;
    if (linkNode) {
      linkNode.href = detailHref || "#";
      linkNode.hidden = !detailHref;
    }
    savedBanner.hidden = false;
  }

  function renderRecentMerchants(items) {
    if (!recentBox?.hasAttribute?.("data-recent-merchants")) return;
    if (Array.isArray(items)) {
      recentBox.replaceChildren();
      items.forEach(item => {
        const btn = document.createElement("button");
        btn.type = "button";
        btn.className = "category-choice";
        btn.dataset.recentMerchant = item.merchant;
        btn.dataset.recentCategory = item.category || "";
        btn.textContent = item.merchant;
        recentBox.appendChild(btn);
      });
    }
    recentBox.hidden = recentBox.childElementCount === 0;
  }

  function values() {
    return Object.fromEntries(controls.filter(control => !omitted.has(control.name) &&
      (control.name !== "category_choice" || control.value))
      .map(control => [control.name, control.value]));
  }

  const nativeValues = values();

  function showSummaries() {
    form.querySelectorAll("[data-manual-value]").forEach(output => {
      output.textContent = form.elements.namedItem(output.dataset.manualValue).value || "可选";
    });
    const time = form.querySelector("[data-manual-date-value]");
    const name = form.elements.namedItem("time_precision")?.value === "date_only" ? "user_local_date" : "spent_at";
    if (time) time.textContent = form.elements.namedItem(name).value.replace("T", " ") || "待填写";
  }

  function showValues(saved) {
    controls.forEach(control => {
      const value = saved[control.name] ?? "";
      control.value = value;
      if (control.type === "datetime-local" && control.value !== value) {
        control.type = "text";
        control.value = value;
      }
      const absent = drafts.optionalFields.includes(control.name) && saved[control.name] === undefined;
      if (absent) omitted.add(control.name); else omitted.delete(control.name);
      control.disabled = absent;
    });
    if (saved.note) options.open = true;
    if (categoryOneOff) categoryOneOff.checked = saved.category_choice === "one_off";
    showSummaries();
    form.dispatchEvent(new CustomEvent("ticketbox:manual-restored"));
  }

  function nextEntryValues(data) {
    const home = form.elements.namedItem("home_currency_code")?.value || "CNY";
    const next = {
      amount_major: "",
      currency_code: data.currency_code || home,
      home_currency_code: home,
      merchant: data.merchant || "",
      category: data.category || "其他",
      spent_at: data.spent_at || "",
      note: "",
      original_file: "",
      funding_json: data.carried_funding_json || "[]",
    };
    returnNames.forEach(name => {
      const el = form.elements.namedItem(name);
      if (el) next[name] = el.value || "";
    });
    if (data.time_form) {
      ["time_precision", "calendar_revision", "user_local_date", "source_timezone", "source_utc_offset_seconds"]
        .forEach(key => { if (data.time_form[key] !== undefined) next[key] = String(data.time_form[key] ?? ""); });
      next.accounting_date = "";
    }
    return next;
  }

  function readOnly(value) {
    if (categoryOneOff) categoryOneOff.disabled = value;
    if (recentBox?.querySelectorAll) {
      recentBox.querySelectorAll("button").forEach(btn => { btn.disabled = value; });
    }
    form.querySelectorAll("[data-funding-editor] button, [data-funding-editor] select, [data-funding-editor] input:not([name])")
      .forEach(input => { input.disabled = value; });
    controls.forEach(control => {
      if (control.tagName === "SELECT") control.disabled = value || omitted.has(control.name);
      else control.readOnly = value;
    });
    if (file) {
      file.disabled = removeFile.disabled = value || selecting;
      removeFile.hidden = !form.elements.namedItem("original_file").value;
    }
  }

  function blocked(message) {
    phase = "blocked";
    hideSaved();
    fields.disabled = false;
    readOnly(true);
    submit.disabled = true;
    if (nextBtn) nextBtn.disabled = true;
    actions.hidden = false;
    notice(message, "blocked");
    form.dispatchEvent(new CustomEvent("ticketbox:funding-state"));
  }

  function showPhase(record) {
    const restored = !!record;
    if (phase !== "editing") hideSaved();
    form.dataset.manualDraftRestored = String(restored);
    result.hidden = !restored;
    if (record) {
      const href = new URL(draftHref(record), window.location.href);
      window.history.replaceState(null, "", href);
      href.pathname += "/result";
      href.hash = "";
      href.searchParams.set("client_ref", record.clientRef);
      href.searchParams.set("draft_scope", JSON.stringify(record.scope));
      href.searchParams.set(record.serverResult === "conflict" ? "conflict" : "verify", "1");
      result.href = href.href;
    }
    const heading = document.querySelector("[data-manual-heading]");
    if (heading) heading.textContent = restored ? "上次的记录还在" : "记一笔";
    fields.disabled = false;
    readOnly(phase !== "editing");
    submit.disabled = phase === "blocked" || selecting || selectionFailed;
    submit.textContent = phase === "submitted" ? "继续原提交" : "记下这笔支出";
    if (nextBtn) {
      nextBtn.disabled = submit.disabled;
      nextBtn.hidden = phase === "submitted";
    }
    actions.hidden = phase === "editing";
    if (phase === "submitted") {
      notice("还未确认保存结果。可以先查看结果；继续提交仍是原来这一笔。", "submitted");
    } else if (phase === "blocked") {
      notice(
        record?.serverResult === "conflict"
          ? "这份草稿与该提交编号首次保存的回执不一致，尚未保存。原输入已保留，请先查看保存结果或另记一笔。"
          : "这份草稿暂不能提交，输入仍在。请先核对流水与当前账号、账本。",
        "blocked",
      );
    } else {
      notice(restored ? "草稿已恢复，继续这一笔。" : "填写后自动保留在此浏览器。", "editing");
    }
    form.dispatchEvent(new CustomEvent("ticketbox:funding-state"));
  }

  function draftHref(record) {
    const saved = record.values;
    const parts = [];
    function add(name, value) {
      parts.push(encodeURIComponent(name) + "=" + encodeURIComponent(value));
    }
    const ledger = form.elements.namedItem("ledger_id");
    if (ledger && ledger.value) add("ledger_id", ledger.value);
    const series = saved.return_recurring_public_id || "";
    const month = saved.return_month || "";
    const recurring = saved.return_to === "recurring_occurrence" &&
      /^[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12}$/i.test(series) &&
      /^\d{4}-(0[1-9]|1[0-2])$/.test(month);
    const originFields = [];
    if (recurring) {
      add("return_to", "recurring_occurrence");
      add("return_recurring_public_id", series);
      add("return_month", month);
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
    for (const name of originFields) {
      if (saved[name]) add(name, saved[name]);
    }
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

  function showOriginal() {
    const metadata = form.elements.namedItem("original_file")?.value;
    if (!original) {
      if (metadata) blocked("原件工具暂未加载，原稿与图片仍保留。请重新打开此页再继续。");
      return;
    }
    const ref = currentRef, turn = epoch;
    original.querySelector("[data-manual-original-label]").textContent = metadata ? "已保留所选图片" : "没有小票也可以记账";
    original.open = !!metadata;
    void preview.show(async () => {
      try { return await window.TicketboxManualOriginal.read(scope, ref, metadata); }
      catch (error) {
        if (turn === epoch) {
          selectionFailed = true;
          submit.disabled = true;
          if (nextBtn) nextBtn.disabled = true;
          notice("所选原文件暂时无法读取。原稿仍保留，请恢复浏览器存储，或重新选择图片。", "storage-error");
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
    if (nextBtn) nextBtn.disabled = true;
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
        if (nextBtn) nextBtn.disabled = submit.disabled;
      }
    }
  }

  function transitionToNextEntry(data, bannerPrefix, focusAmount) {
    if (data.ack) drafts.acknowledge(data.ack);
    showValues(nextEntryValues(data));
    showError("");
    showSaved(data.saved_summary, data.detail_href, bannerPrefix);
    window.history.replaceState(null, "", window.location.pathname + window.location.search);
    renderShelf();
    activate(data.next_client_ref, false, focusAmount);
  }

  function reconcileSubmitted(turn, ref, record) {
    if (!record || record.values.original_file || typeof window.fetch !== "function" ||
        form.getAttribute?.("action") !== "/web/expenses/new") return;
    form.dataset.manualReconciling = "1";
    const fd = new FormData();
    fd.set("client_ref", ref);
    fd.set("draft_scope", JSON.stringify(record.scope));
    fd.set("draft_values", JSON.stringify(record.values));
    if (record.afterSave === "continue") fd.set("after_save", "continue");
    fd.set("csrf_token", form.elements.namedItem("csrf_token")?.value || "");
    const ledger = form.elements.namedItem("ledger_id")?.value || "";
    if (ledger) fd.set("ledger_id", ledger);
    returnNames.forEach(name => { if (record.values[name]) fd.set(name, record.values[name]); });
    window.fetch("/web/expenses/new/result", {method: "POST", body: fd, headers: {"Accept": "application/json"}})
      .then(resp => resp.ok ? resp.json() : null)
      .then(data => {
        if (turn !== epoch || !held || !data) return;
        if (data.status === "matched" && data.ack) {
          transitionToNextEntry(data, "上次提交已确认保存：", false);
        } else if (data.status === "conflict") {
          const blk = drafts.save(scope, ref, "blocked", record.values, "conflict");
          phase = "blocked";
          showPhase(blk);
          renderShelf();
        }
      })
      .catch(() => {})
      .finally(() => {
        if (turn === epoch) delete form.dataset.manualReconciling;
      });
  }

  function applyNativeResult(ref, record) {
    if (ref !== nativeRef) return record;
    if (nativeResult === "rejected") {
      const rejectedValues = {...nativeValues, original_file: record?.values.original_file};
      showValues(rejectedValues);
      retained = true;
      phase = "editing";
      return drafts.save(scope, ref, "editing", rejectedValues, "rejected");
    }
    if (nativeResult === "blocked" || nativeResult === "conflict") {
      phase = "blocked";
      if (record) return drafts.save(scope, ref, "blocked", record.values, nativeResult === "conflict" ? "conflict" : "");
    }
    return record;
  }

  function openLockedDraft(turn, ref, mustExist) {
    let record = drafts.read(ref);
    retained = !!record;
    if (!record && mustExist) {
      blocked("这份草稿已收起或已被移除。请先核对流水；需要时另记一笔。");
      return;
    }
    if (record && !drafts.matches(record.scope, scope)) {
      if (drafts.matches(record.scope, scope, false)) {
        showValues(record.values);
        blocked("浏览器身份已更新。这是旧身份的草稿，仅供核对，不会换成新身份重提。");
      } else {
        blocked("这份草稿属于其他账号、账本或数据版本，不能在这里继续。");
      }
      return;
    }
    phase = record ? record.phase : "editing";
    if (phase === "blocked" && !nativeResult && record?.serverResult !== "conflict") phase = "submitted";
    if (record && !(ref === nativeRef && nativeResult === "rejected")) showValues(record.values);
    record = applyNativeResult(ref, record);
    showPhase(record);
    showOriginal();
    if (phase === "submitted" && record) reconcileSubmitted(turn, ref, record);
  }

  function activate(ref, mustExist, focusAmount = false) {
    const turn = ++epoch;
    if (release) release();
    held = false;
    release = null;
    posting = false;
    selecting = selectionFailed = false;
    delete form.dataset.manualReconciling;
    preview?.show(async () => null, false);
    result.hidden = true;
    fields.disabled = true;
    submit.disabled = true;
    if (nextBtn) nextBtn.disabled = true;
    notice("正在打开草稿…", "opening");
    window.navigator.locks.request(drafts.key(ref), {ifAvailable: true}, function (lock) {
      if (turn !== epoch) return;
      if (!lock) {
        fields.disabled = true;
        actions.hidden = false;
        notice("这一笔正在另一个标签页编辑。请回到那个页面，或另记一笔。", "locked");
        return;
      }
      held = true;
      currentRef = ref;
      refInput.value = ref;
      openLockedDraft(turn, ref, mustExist);
      nativeResult = "";
      if (focusAmount && phase === "editing") form.elements.namedItem("amount_major")?.focus?.();
      return new Promise(resolve => { release = resolve; });
    }).catch(function () {
      if (turn !== epoch) return;
      held = false;
      blocked("浏览器草稿暂时无法读取，原有内容未被覆盖。请保留此页，检查浏览器存储后再试。");
    });
  }

  function applyContinueSuccess(data) {
    const fundingEditor = form.querySelector("[data-funding-editor]");
    if (fundingEditor && Array.isArray(data.funding_accounts)) {
      fundingEditor.dataset.accounts = JSON.stringify(data.funding_accounts);
      form.dispatchEvent(new CustomEvent("ticketbox:funding-accounts-updated"));
    }
    renderRecentMerchants(data.recent_merchants);
    transitionToNextEntry(data, "已保存：", true);
  }

  function applyContinueFailure(submitRef, data) {
    const saved = drafts.read(submitRef)?.values || values();
    const kind = data?.draft_result;
    if (kind === "rejected") {
      phase = "editing";
      showPhase(drafts.save(scope, submitRef, "editing", saved, "rejected"));
      showError(data.error);
    } else if (kind === "conflict" || kind === "blocked") {
      phase = "blocked";
      showPhase(drafts.save(scope, submitRef, "blocked", saved, kind === "conflict" ? "conflict" : ""));
      showError(data.error);
    } else {
      showPhase(drafts.read(submitRef));
    }
    renderShelf();
  }

  async function submitInlineContinue(submitTurn, submitRef) {
    const body = new FormData(form);
    body.set("after_save", "continue");
    try {
      const resp = await window.fetch(form.action, {
        method: "POST",
        body,
        headers: {"X-Ticketbox-Manual-Continue": "1", "Accept": "application/json"},
      });
      const data = await resp.json().catch(() => null);
      if (submitTurn !== epoch || !held) return;
      posting = false;
      if (resp.ok && data) applyContinueSuccess(data);
      else applyContinueFailure(submitRef, data);
    } catch (_) {
      if (submitTurn !== epoch || !held) return;
      posting = false;
      showPhase(drafts.read(submitRef));
      renderShelf();
    }
  }

  form.addEventListener("invalid", function (event) {
    if (options.contains(event.target)) options.open = true;
  }, true);
  form.querySelectorAll(".manual-expense-options").forEach(disclosure => {
    disclosure.open = disclosure.dataset.startExpanded !== "false";
  });
  renderRecentMerchants();
  showSummaries();

  try {
    scope = JSON.parse(form.dataset.manualDraftScope);
    renderShelf();
    if (!window.navigator.locks) throw Error("locking_unavailable");
  } catch (_) {
    if (fragmentRef() || nativeResult === "blocked" || nativeResult === "conflict") {
      blocked("此浏览器暂不能安全打开保留的草稿。请先核对流水，或另开表单记账。");
    } else {
      notice("此浏览器不能保留草稿，离开前请完成记账或复制输入。", "unavailable");
    }
    return;
  }

  form.addEventListener("click", function (event) {
    const chip = event.target?.closest?.("[data-recent-merchant]");
    if (!chip || !held || phase !== "editing") return;
    const mEl = form.elements.namedItem("merchant");
    const cEl = form.elements.namedItem("category");
    if (mEl) mEl.value = chip.dataset.recentMerchant || "";
    if (cEl && chip.dataset.recentCategory) cEl.value = chip.dataset.recentCategory;
    if (cEl) {
      const ev = new Event("input", {bubbles: true});
      ev.ticketboxUserPick = true;
      cEl.dispatchEvent(ev);
    }
  });

  form.addEventListener("input", function (event) {
    if ((event.isTrusted || event.ticketboxUserPick) && phase === "editing" && categoryIntent &&
        (event.target.name === "category" || event.target === categoryOneOff)) {
      categoryIntent.value = categoryOneOff?.checked ? "one_off" : "manual";
      categoryIntent.disabled = false;
      omitted.delete("category_choice");
    }
    showSummaries();
    if (!held || phase !== "editing" || selecting || selectionFailed) return;
    try {
      persist("editing");
      notice("草稿已保留在此浏览器，尚未提交。", "editing");
    } catch (_) {
      notice("最新输入未能保留。请勿关闭此页；浏览器存储恢复后可继续提交。", "storage-error");
    }
  });

  function submittedRetryRecord() {
    if (phase !== "submitted") return null;
    const record = drafts.read(currentRef);
    if (!record || !drafts.matches(record.scope, scope)) throw Error("draft_missing");
    showValues(record.values);
    return record;
  }

  function wantsContinue(event, record) {
    return record ? record.afterSave === "continue" : Boolean(nextBtn && event.submitter === nextBtn);
  }

  function isInlineContinueSubmit(continueIntent) {
    return Boolean(continueIntent && !form.elements.namedItem("original_file")?.value &&
      typeof window.fetch === "function");
  }

  function canSubmitForm() {
    return held && phase !== "blocked" && !posting && !selecting && !selectionFailed;
  }

  form.addEventListener("submit", function (event) {
    if (!canSubmitForm()) {
      event.preventDefault();
      return;
    }
    try {
      const record = submittedRetryRecord();
      const continueIntent = wantsContinue(event, record);
      const inlineContinue = isInlineContinueSubmit(continueIntent);
      persist("submitted", continueIntent ? "continue" : "");
      phase = "submitted";
      posting = true;
      readOnly(true);
      controls.forEach(control => {
        if (control.tagName === "SELECT") control.disabled = omitted.has(control.name);
      });
      submit.disabled = true;
      if (nextBtn) nextBtn.disabled = true;
      notice("正在保存这笔支出…", "submitting");
      if (inlineContinue) {
        event.preventDefault();
        void submitInlineContinue(epoch, currentRef);
      } else if (continueIntent) {
        // The submit buttons are locked before the browser constructs the native request.
        form.addEventListener("formdata", nativeEvent => {
          nativeEvent.formData.set("after_save", "continue");
        }, {once: true});
      }
    } catch (_) {
      event.preventDefault();
      notice("提交内容未能保留，这次没有发送。请勿关闭此页，检查浏览器存储后再试。", "storage-error");
    }
  });

  window.addEventListener("pagehide", function () {
    ++epoch;
    held = false;
    fields.disabled = true;
    submit.disabled = true;
    if (nextBtn) nextBtn.disabled = true;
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
