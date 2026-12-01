/* Native landing emits this only after reading the original creation receipt. */
(function (window, document) {
  "use strict";
  const marker = document.querySelector("[data-manual-draft-ack], [data-manual-draft-verify]");
  if (!marker || !window.navigator.locks) return;
  const drafts = window.TicketboxManualDrafts;
  const status = document.querySelector("[data-manual-draft-ack-status]");
  const resultSurface = document.querySelector("[data-manual-result-surface]");

  function resultHeadingText(conflict, settled) {
    if (conflict) return "这份草稿与已保存回执不一致，尚未保存";
    return settled ? "这笔记录，已保存" : "还未核实保存结果";
  }

  function updateResultNavigation(settled) {
    const href = settled ? resultSurface.dataset.settledHref : resultSurface.dataset.originalHref;
    if (!href) return;
    const primary = resultSurface.querySelector("[data-manual-result-primary-action]");
    if (primary) {
      primary.href = href;
      primary.textContent = settled ? "完成并返回" : "返回原稿";
    }
    const topLabel = document.querySelector("[data-task-return-label]");
    if (topLabel) {
      topLabel.textContent = settled ? (resultSurface.dataset.settledLabel || "返回流水") : "返回原稿";
      const topLink = topLabel.closest("a");
      if (topLink) topLink.href = href;
    }
  }

  function updateContinueNavigation(href) {
    const action = resultSurface?.querySelector("[data-manual-result-continue]");
    if (!action) return;
    if (!href) {
      action.remove();
      return;
    }
    action.href = href;
    action.hidden = false;
  }

  function renderResultState(conflict, settled) {
    if (!resultSurface) return;
    const mark = resultSurface.querySelector(".expense-confirmation-mark");
    const warning = resultSurface.querySelector("[data-manual-result-warning]");
    const heading = resultSurface.querySelector("[data-manual-result-heading]");
    if (mark) mark.hidden = !settled;
    if (warning) warning.hidden = !conflict;
    if (heading) heading.textContent = resultHeadingText(conflict, settled);
    updateResultNavigation(settled);
    if (!settled) updateContinueNavigation("");
  }

  function buildVerifyBody(clientRef, record) {
    const fd = new FormData();
    fd.set("client_ref", clientRef);
    fd.set("draft_scope", JSON.stringify(record.scope));
    fd.set("draft_values", JSON.stringify(record.values));
    if (record.afterSave === "continue") fd.set("after_save", "continue");
    fd.set("csrf_token", document.querySelector('meta[name="csrf-token"]')?.content || "");
    const ledgerId = new URLSearchParams(window.location.search).get("ledger_id");
    if (ledgerId) fd.set("ledger_id", ledgerId);
    drafts.fields.filter(name => name.startsWith("return_") && record.values[name])
      .forEach(name => fd.set(name, record.values[name]));
    return fd;
  }

  async function verifyResultDraft(candidate, record) {
    if (!drafts.matches(record.scope, candidate.scope) || typeof window.fetch !== "function") {
      renderResultState(false, false);
      return null;
    }
    if (record.serverResult === "conflict") {
      renderResultState(true, false);
      return null;
    }
    const resp = await window.fetch("/web/expenses/new/result", {
      method: "POST",
      body: buildVerifyBody(candidate.clientRef, record),
      headers: {"Accept": "application/json"},
    }).catch(() => null);
    const data = resp && resp.ok ? await resp.json().catch(() => null) : null;
    if (data?.status === "matched" && data.ack) return data;
    const isConflict = data?.status === "conflict";
    if (isConflict) drafts.save(record.scope, candidate.clientRef, "blocked", record.values, "conflict");
    renderResultState(isConflict, false);
    return null;
  }

  async function settleReceipt(candidate, mustVerify) {
    const record = drafts.read(candidate.clientRef);
    let ack = candidate;
    let verified = null;
    if (resultSurface && (mustVerify || record)) {
      marker.removeAttribute("data-manual-draft-ack");
      if (record) {
        verified = await verifyResultDraft(candidate, record);
        if (!verified) return;
        ack = verified.ack;
      }
      marker.setAttribute("data-manual-draft-ack", JSON.stringify(ack));
      renderResultState(false, true);
    }
    const href = await window.TicketboxManualOriginal.handoff(ack);
    if (href) {
      const link = document.querySelector("[data-manual-original-continue]");
      link.href = href;
      link.hidden = false;
      status.textContent = "账单已保存。所选图片已保留，继续核对后即可添加。";
      status.hidden = false;
    }
    if (drafts.acknowledge(ack)) {
      await window.TicketboxDraftFiles.remove(drafts.key(ack.clientRef));
    }
    // A next-entry action must not let navigation outrun an optional original's durable handoff.
    updateContinueNavigation(verified?.continue_href || "");
  }

  Promise.resolve().then(function () {
    const rawAck = marker.getAttribute("data-manual-draft-ack");
    const candidate = JSON.parse(rawAck || marker.getAttribute("data-manual-draft-verify"));
    return window.navigator.locks.request(drafts.key(candidate.clientRef), function () {
      return settleReceipt(candidate, !rawAck);
    });
  }).catch(function () {
    const link = document.querySelector("[data-manual-original-continue]");
    if (link.hidden) {
      link.href = window.location.href;
      link.textContent = "重试接续原稿";
      link.hidden = false;
      status.textContent = "账单已保存，原稿暂未接续完成。请保留浏览器数据，恢复存储后重试；不会重复创建账单。";
    } else {
      status.textContent = "账单与所选图片已保留，旧草稿文件暂未收起。可以继续添加原件。";
    }
    status.hidden = false;
  });
})(window, document);
