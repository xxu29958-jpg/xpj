/* Native landing emits this only after reading the original creation receipt. */
(function (window, document) {
  "use strict";
  const marker = document.querySelector("[data-manual-draft-ack]");
  if (!marker || !window.navigator.locks) return;
  const drafts = window.TicketboxManualDrafts;
  const status = document.querySelector("[data-manual-draft-ack-status]");
  const surfaceRoot = document.querySelector("[data-manual-result-surface]");
  const PENDING_NOTICE = "正在核对当前浏览器草稿与首次保存回执，核实完成前原输入仍保留在此浏览器。";
  const CONFLICT_NOTICE = "当前浏览器草稿与该提交编号首次保存的命令不一致，原输入仍保留在此浏览器。请返回原稿核对，或另记一笔。";
  const UNPROVEN_NOTICE = "当前浏览器草稿尚未完成与首次回执的核对，原输入仍保留在此浏览器。请重试核实，或返回原稿继续处理。";
  const FOREIGN_NOTICE = "浏览器中同编号草稿属于其他账号、账本或数据版本，未发送本地内容；首次回执仍可对照，请返回核对。";
  const MAX_VERIFY_GET_URL_LENGTH = 4096;

  function buildRetiredUnprovenNotice(returnLabel) {
    return "另一标签页已收起本地草稿，当前页面尚未完成与首次回执的核对。请直接重试核实，或" + (returnLabel || "返回流水") + "查看。";
  }

  function setAckLifecycleState(value) {
    if (surfaceRoot && surfaceRoot.dataset) surfaceRoot.dataset.manualAckState = value;
  }

  function parseJsonAttr(node, attrName) {
    if (!node) return null;
    try {
      return JSON.parse(node.getAttribute(attrName) || "null");
    } catch (_) {
      return null;
    }
  }

  function readCheckPayload(root) {
    return parseJsonAttr(root.querySelector("[data-manual-receipt-check]"), "data-manual-receipt-check");
  }

  function applyElementAttr(selector, fn) {
    const el = document.querySelector(selector);
    if (el) fn(el);
  }

  function ledgerQuerySuffix(ack) {
    const ledgerId = ack && ack.scope ? ack.scope.ledgerId : "";
    return ledgerId ? "?ledger_id=" + encodeURIComponent(ledgerId) : "";
  }

  function resolveOriginalHref(ack, check) {
    if (check && check.originalHref) return check.originalHref;
    if (!ack || !ack.clientRef) return "";
    return "/web/expenses/new" + ledgerQuerySuffix(ack) + "#manual-" + ack.clientRef;
  }

  function resolveMatchedReturnHref(ack, check) {
    if (check && check.returnHref) return check.returnHref;
    return "/web/confirmed" + ledgerQuerySuffix(ack);
  }

  function readNodeText(el) {
    return el ? (el.textContent || "") : "";
  }

  function captureTopbarLabel() {
    const topbar = document.querySelector(".product-topbar a.product-button");
    if (!topbar) return "";
    const span = topbar.querySelector ? topbar.querySelector("[data-task-return-label]") : null;
    return readNodeText(span || topbar);
  }

  function captureInitialResultSurface() {
    const heading = document.querySelector("[data-manual-result-heading]");
    if (!heading) return null;
    const mark = document.querySelector("[data-manual-result-mark]");
    const notice = document.querySelector("[data-manual-result-conflict-notice]");
    const retry = document.querySelector("[data-manual-result-retry]");
    const primary = document.querySelector("[data-manual-result-primary-action]");
    return {
      matched: Boolean(mark && !mark.hidden),
      heading: readNodeText(heading),
      notice: readNodeText(notice),
      showRetry: Boolean(retry && !retry.hidden),
      retryHref: retry ? (retry.href || "") : "",
      returnHref: primary ? (primary.href || "") : "",
      primaryLabel: readNodeText(primary),
      topbarLabel: captureTopbarLabel(),
    };
  }

  function syncReturnActions(href, primaryText, topbarText) {
    if (!href) return;
    applyElementAttr("[data-manual-result-primary-action]", el => {
      el.href = href;
      el.textContent = primaryText;
    });
    applyElementAttr(".product-topbar a.product-button", el => {
      el.href = href;
      const labelNode = el.querySelector ? el.querySelector("[data-task-return-label]") : null;
      if (labelNode) labelNode.textContent = topbarText;
      else el.textContent = topbarText;
    });
  }

  function toggleButtonEmphasis(el, isPrimary) {
    if (!el || !el.classList || typeof el.classList.toggle !== "function") return;
    el.classList.toggle("product-button--primary", isPrimary);
    el.classList.toggle("product-button--quiet", !isPrimary);
  }

  function syncResultDetailHref(detailHref) {
    if (!detailHref || !surfaceRoot || typeof surfaceRoot.querySelector !== "function") return;
    const detailEl = surfaceRoot.querySelector("[data-manual-result-detail]");
    if (detailEl) detailEl.href = detailHref;
  }

  function applyResultSurface(cfg) {
    const heading = document.querySelector("[data-manual-result-heading]");
    if (!heading) return false;
    syncResultDetailHref(cfg.detailHref);
    const promoteRetry = Boolean(cfg.promoteRetry && cfg.showRetry);
    heading.textContent = cfg.heading;
    applyElementAttr("[data-manual-result-mark]", el => { el.hidden = !cfg.matched; });
    applyElementAttr("[data-manual-result-conflict-notice]", el => {
      if (cfg.notice) el.textContent = cfg.notice;
      el.hidden = cfg.matched;
    });
    applyElementAttr("[data-manual-result-receipt-caption]", el => { el.hidden = cfg.matched; });
    applyElementAttr("[data-manual-result-retry]", el => {
      if (cfg.retryHref) el.href = cfg.retryHref;
      el.hidden = !cfg.showRetry;
      toggleButtonEmphasis(el, promoteRetry);
    });
    applyElementAttr("[data-manual-result-primary-action]", el => toggleButtonEmphasis(el, !promoteRetry));
    syncReturnActions(cfg.returnHref, cfg.primaryLabel, cfg.topbarLabel);
    return true;
  }

  function presentPendingVerification(originalHref) {
    return applyResultSurface({
      matched: false,
      heading: "正在核实当前草稿保存结果",
      notice: PENDING_NOTICE,
      retryHref: "",
      showRetry: false,
      returnHref: originalHref,
      primaryLabel: "返回原稿",
      topbarLabel: "返回原稿",
    });
  }

  function presentMatchedFeedback(ack, check, detailHref) {
    if (status) status.hidden = true;
    applyResultSurface({
      matched: true,
      heading: "这笔记录，已保存",
      notice: "",
      retryHref: "",
      showRetry: false,
      detailHref: detailHref || "",
      returnHref: resolveMatchedReturnHref(ack, check),
      primaryLabel: "完成并返回",
      topbarLabel: (check && check.returnLabel) ? check.returnLabel : "返回流水",
    });
  }

  function presentConflictFeedback(originalHref) {
    const rendered = applyResultSurface({
      matched: false,
      heading: "这份草稿与已保存回执不一致，尚未保存",
      notice: CONFLICT_NOTICE,
      retryHref: "",
      showRetry: false,
      returnHref: originalHref,
      primaryLabel: "返回原稿",
      topbarLabel: "返回原稿",
    });
    if (rendered || !status) return;
    status.textContent = "浏览器中有一份同编号但内容不同的未保存草稿，原输入仍保留，未自动收起。";
    status.hidden = false;
  }

  function presentUnprovenFeedback(originalHref, retryHref, retiredReturn) {
    const fallbackHref = window.location ? window.location.href : "";
    const retired = Boolean(retiredReturn);
    const rendered = applyResultSurface({
      matched: false,
      heading: "当前草稿尚未核实保存结果",
      notice: retired ? buildRetiredUnprovenNotice(retiredReturn.label) : UNPROVEN_NOTICE,
      retryHref: retryHref || fallbackHref,
      showRetry: true,
      promoteRetry: retired,
      returnHref: retired ? retiredReturn.href : originalHref,
      primaryLabel: retired ? retiredReturn.label : "返回原稿",
      topbarLabel: retired ? retiredReturn.label : "返回原稿",
    });
    if (rendered || !status) return;
    status.textContent = "浏览器中有一份同编号草稿尚未核实保存结果，原输入仍保留，未自动收起。";
    status.hidden = false;
  }

  function restoreForeignSurface(initialSurface, originalHref, forceNetwork) {
    if (!initialSurface) return false;
    if (initialSurface.matched) return applyResultSurface(initialSurface);
    const showForeignNotice = forceNetwork || initialSurface.showRetry;
    return applyResultSurface({
      ...initialSurface,
      notice: showForeignNotice ? FOREIGN_NOTICE : initialSurface.notice,
      returnHref: initialSurface.returnHref || originalHref,
    });
  }

  function stripOptionalReturnParams(urlObj) {
    for (const key of [...urlObj.searchParams.keys()]) {
      if (key.startsWith("return_")) urlObj.searchParams.delete(key);
    }
  }

  function buildVerifyUrl(verifyHref, ack, serializedValues) {
    if (!verifyHref) return window.location ? window.location.href : "";
    const base = new URL(verifyHref, window.location.href);
    base.searchParams.set("client_ref", ack.clientRef);
    base.searchParams.set("draft_scope", JSON.stringify(ack.scope));
    if (base.href.length > MAX_VERIFY_GET_URL_LENGTH) stripOptionalReturnParams(base);
    if (!serializedValues) return base.href;
    const withValues = new URL(base.href);
    withValues.searchParams.set("draft_values", serializedValues);
    return withValues.href.length <= MAX_VERIFY_GET_URL_LENGTH ? withValues.href : base.href;
  }

  function readCsrfToken() {
    const meta = document.querySelector ? document.querySelector('meta[name="csrf-token"]') : null;
    return meta && typeof meta.getAttribute === "function" ? (meta.getAttribute("content") || "") : "";
  }

  function encodeVerifyBody(ack, serializedValues) {
    const pairs = [
      ["client_ref", ack.clientRef],
      ["draft_scope", JSON.stringify(ack.scope)],
      ["draft_values", serializedValues],
    ];
    const csrf = readCsrfToken();
    if (csrf) pairs.push(["csrf_token", csrf]);
    return pairs.map(([k, v]) => encodeURIComponent(k) + "=" + encodeURIComponent(v)).join("&");
  }

  function requestVerificationHtml(verifyHref, ack, serializedValues) {
    const targetUrl = buildVerifyUrl(verifyHref, ack, serializedValues);
    if (!serializedValues || targetUrl.includes("draft_values=")) {
      return window.fetch(targetUrl, {credentials: "same-origin", headers: {Accept: "text/html"}});
    }
    const postUrl = new URL(verifyHref, window.location.href);
    postUrl.searchParams.delete("client_ref");
    postUrl.searchParams.delete("draft_scope");
    postUrl.searchParams.delete("draft_values");
    if (postUrl.href.length > MAX_VERIFY_GET_URL_LENGTH) stripOptionalReturnParams(postUrl);
    return window.fetch(postUrl.href, {
      method: "POST",
      credentials: "same-origin",
      headers: {Accept: "text/html", "Content-Type": "application/x-www-form-urlencoded;charset=UTF-8"},
      body: encodeVerifyBody(ack, serializedValues),
    });
  }

  function readVerifiedDetailHref(doc) {
    if (!doc || typeof doc.querySelector !== "function") return "";
    const root = doc.querySelector("[data-manual-result-surface]");
    if (!root || typeof root.querySelector !== "function") return "";
    const node = root.querySelector("[data-manual-result-detail]");
    return node && typeof node.getAttribute === "function" ? (node.getAttribute("href") || "") : "";
  }

  function extractVerifiedOutcome(doc, serializedValues) {
    const verified = readCheckPayload(doc);
    if (!verified || verified.checkedValues !== serializedValues) {
      return {status: "unproven", check: null, detailHref: ""};
    }
    const status = verified.status === "matched" || verified.status === "conflict" ? verified.status : "unproven";
    const detailHref = status === "matched" ? readVerifiedDetailHref(doc) : "";
    return {status, check: status === "matched" ? verified : null, detailHref};
  }

  async function fetchVerifiedOutcome(verifyHref, ack, serializedValues) {
    if (!verifyHref || typeof window.fetch !== "function" || typeof window.DOMParser !== "function") {
      return {status: "unproven", check: null, detailHref: ""};
    }
    try {
      const response = await requestVerificationHtml(verifyHref, ack, serializedValues);
      if (!response.ok) return {status: "unproven", check: null, detailHref: ""};
      const doc = new window.DOMParser().parseFromString(await response.text(), "text/html");
      return extractVerifiedOutcome(doc, serializedValues);
    } catch (_) {
      return {status: "unproven", check: null, detailHref: ""};
    }
  }

  async function resolveRecordOutcome(check, ack, serializedValues, forceNetwork) {
    const canReuseInline = !forceNetwork && check.checkedValues === serializedValues;
    if (canReuseInline && (check.status === "matched" || check.status === "conflict")) {
      return {status: check.status, check, detailHref: ""};
    }
    return fetchVerifiedOutcome(check.verifyHref, ack, serializedValues);
  }

  function buildRetiredReturnTarget(ack, check) {
    return {
      href: resolveMatchedReturnHref(ack, check),
      label: (check && check.returnLabel) ? check.returnLabel : "返回流水",
    };
  }

  function presentResolvedSnapshotState(outcome, ack, check, serializedValues, recordToSave, retiredElsewhere) {
    const activeCheck = outcome.check || check;
    if (outcome.status === "matched") {
      retainedTargetSerialized = "";
      sawLocalDraft = false;
      presentMatchedFeedback(ack, activeCheck, outcome.detailHref);
      return true;
    }
    const originalHref = resolveOriginalHref(ack, activeCheck);
    if (outcome.status === "conflict") {
      retainedTargetSerialized = "";
      sawLocalDraft = false;
      if (recordToSave) drafts.save(recordToSave.scope, ack.clientRef, "blocked", recordToSave.values, "conflict");
      presentConflictFeedback(originalHref);
      return false;
    }
    retainedTargetSerialized = serializedValues;
    const retryHref = buildVerifyUrl(activeCheck ? activeCheck.verifyHref : "", ack, serializedValues);
    presentUnprovenFeedback(originalHref, retryHref, retiredElsewhere ? buildRetiredReturnTarget(ack, activeCheck) : null);
    return false;
  }

  function hasTransferredOriginalTask(ack) {
    const store = window.TicketboxAttachmentDrafts && window.TicketboxAttachmentDrafts.store;
    if (!store || typeof store.read !== "function") return false;
    const task = store.read(ack.clientRef);
    return Boolean(task && drafts.matches(task.scope, ack.scope));
  }

  function restoreInitialOrCheckState(ack, check, initialSurface) {
    if (initialSurface) {
      applyResultSurface(initialSurface);
      return initialSurface.matched;
    }
    if (!check) {
      presentUnprovenFeedback(resolveOriginalHref(ack, null), "", null);
      return false;
    }
    if (check.status === "conflict") {
      presentConflictFeedback(resolveOriginalHref(ack, check));
      return false;
    }
    return check.status === "matched";
  }

  async function handleEmptyLockedRecord(ack, check, initialSurface, opts) {
    const pendingTarget = opts.preLockSerialized || retainedTargetSerialized;
    if (pendingTarget) {
      if (!check) {
        presentUnprovenFeedback(resolveOriginalHref(ack, null), "", buildRetiredReturnTarget(ack, null));
        return false;
      }
      const outcome = await resolveRecordOutcome(check, ack, pendingTarget, opts.forceNetwork);
      return presentResolvedSnapshotState(outcome, ack, check, pendingTarget, null, sawLocalDraft);
    }
    const canRetryUrlSnapshot = Boolean(
      opts.forceNetwork && check && check.checkedValues && check.status !== "conflict"
    );
    if (canRetryUrlSnapshot) {
      const outcome = await fetchVerifiedOutcome(check.verifyHref, ack, check.checkedValues);
      return presentResolvedSnapshotState(outcome, ack, check, check.checkedValues, null, false);
    }
    if (hasTransferredOriginalTask(ack) && (!check || check.status !== "conflict")) {
      presentMatchedFeedback(ack, check, "");
      return true;
    }
    return restoreInitialOrCheckState(ack, check, initialSurface);
  }

  function hasMultilineNote(record) {
    return Boolean(record && typeof record.values?.note === "string" && record.values.note.includes("\n"));
  }

  async function verifyRecordInsideLock(ack, record, check, initialSurface, opts) {
    if (!record) return handleEmptyLockedRecord(ack, check, initialSurface, opts);
    const originalHref = resolveOriginalHref(ack, check);
    if (!drafts.matches(record.scope, ack.scope)) {
      retainedTargetSerialized = "";
      sawLocalDraft = false;
      restoreForeignSurface(initialSurface, originalHref, opts.forceNetwork);
      return false;
    }
    if (record.serverResult === "conflict" && !hasMultilineNote(record)) {
      retainedTargetSerialized = "";
      sawLocalDraft = false;
      presentConflictFeedback(originalHref);
      return false;
    }
    const serializedValues = JSON.stringify(record.values);
    retainedTargetSerialized = serializedValues;
    sawLocalDraft = true;
    if (!check) {
      presentUnprovenFeedback(originalHref, "", null);
      return false;
    }
    presentPendingVerification(originalHref);
    const outcome = await resolveRecordOutcome(check, ack, serializedValues, opts.forceNetwork);
    return presentResolvedSnapshotState(outcome, ack, check, serializedValues, record, false);
  }

  function inspectInitialDraft(ack) {
    try {
      const record = drafts.read(ack.clientRef);
      if (!record) return {kind: "empty", serialized: ""};
      if (!drafts.matches(record.scope, ack.scope)) return {kind: "foreign", serialized: ""};
      if (record.serverResult === "conflict" && !hasMultilineNote(record)) return {kind: "conflict", serialized: ""};
      return {kind: "active", serialized: JSON.stringify(record.values)};
    } catch (_) {
      return {kind: "unreadable", serialized: ""};
    }
  }

  function applyInitialPreLockSurface(ack, check, inspected) {
    const originalHref = resolveOriginalHref(ack, check);
    if (inspected.kind === "conflict") {
      presentConflictFeedback(originalHref);
      return false;
    }
    if (inspected.kind === "active" || inspected.kind === "unreadable") {
      return presentPendingVerification(originalHref);
    }
    return false;
  }

  function presentPostMatchHandoffFailure() {
    const link = document.querySelector("[data-manual-original-continue]");
    if (link && link.hidden) {
      link.href = window.location.href;
      link.textContent = "重试接续原稿";
      link.hidden = false;
      status.textContent = "账单已保存，原稿暂未接续完成。请保留浏览器数据，恢复存储后重试；不会重复创建账单。";
    } else if (status) {
      status.textContent = "账单与所选图片已保留，旧草稿文件暂未收起。可以继续添加原件。";
    }
    if (status) status.hidden = false;
  }

  const ack = parseJsonAttr(marker, "data-manual-draft-ack");
  if (!ack || !ack.clientRef) return;
  const initialCheck = readCheckPayload(document);
  const initialSurface = captureInitialResultSurface();
  let retainedTargetSerialized = "";
  let sawLocalDraft = false;
  let receiptMatched = false;
  let verifying = false;

  async function runInHeldLock(opts) {
    const existing = drafts.read(ack.clientRef);
    const verifiedSerialized = existing ? JSON.stringify(existing.values) : "";
    const check = readCheckPayload(document);
    if (!(await verifyRecordInsideLock(ack, existing, check, initialSurface, opts))) return;
    receiptMatched = true;
    const href = await window.TicketboxManualOriginal.handoff(ack);
    if (href) {
      const link = document.querySelector("[data-manual-original-continue]");
      link.href = href;
      link.hidden = false;
      status.textContent = "账单已保存。所选图片已保留，继续核对后即可添加。";
      status.hidden = false;
    }
    if (drafts.acknowledge(ack, undefined, verifiedSerialized)) {
      await window.TicketboxDraftFiles.remove(drafts.key(ack.clientRef));
    }
  }

  function acquireAndVerify(opts) {
    const lockKey = drafts.key(ack.clientRef);
    return window.navigator.locks.request(lockKey, {ifAvailable: true}, function (immediateLock) {
      if (immediateLock) return runInHeldLock(opts);
      const contendedPending = inspectInitialDraft(ack).kind !== "foreign"
        ? (presentPendingVerification(resolveOriginalHref(ack, initialCheck)) || opts.showedPending)
        : opts.showedPending;
      return window.navigator.locks.request(lockKey, function () {
        return runInHeldLock({...opts, showedPending: contendedPending});
      });
    });
  }

  function startVerification(forceNetwork) {
    if (verifying) return;
    verifying = true;
    receiptMatched = false;
    setAckLifecycleState("pending");
    const inspected = inspectInitialDraft(ack);
    if (inspected.serialized) {
      retainedTargetSerialized = inspected.serialized;
      sawLocalDraft = true;
    }
    const showedPending = forceNetwork
      ? (inspected.kind !== "foreign" && presentPendingVerification(resolveOriginalHref(ack, initialCheck)))
      : applyInitialPreLockSurface(ack, initialCheck, inspected);
    Promise.resolve()
      .then(() => acquireAndVerify({showedPending, forceNetwork, preLockSerialized: inspected.serialized}))
      .catch(function () {
        if (receiptMatched) {
          presentPostMatchHandoffFailure();
          return;
        }
        presentUnprovenFeedback(resolveOriginalHref(ack, initialCheck), "", null);
      })
      .finally(function () {
        verifying = false;
        setAckLifecycleState("settled");
      });
  }

  applyElementAttr("[data-manual-result-retry]", retryEl => {
    if (typeof retryEl.addEventListener !== "function") return;
    retryEl.addEventListener("click", function (event) {
      event.preventDefault();
      startVerification(true);
    });
  });

  startVerification(false);
})(window, document);
