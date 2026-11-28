/* Attachment intent adapter of the existing draft state machine. Callers hold
 * the same per-intent Web Lock across selection, sending and acknowledgement. */
(function (window) {
  "use strict";
  const store = window.TicketboxDraftStore.createStore({
    prefix: "ticketbox:attachment-draft:v1:", validRef: /^[a-f0-9]{32}$/,
    fields: ["action", "reviewed_sha256", "request_id", "file_sha256", "file_name", "file_type", "file_last_modified"],
  });
  function validateAction(scope, ref, values) {
    const url = new URL(values.action, window.location.href);
    const allowed = /^\/web\/(pending\/upload|expenses\/[1-9]\d*\/original\/(attach|verify|replenish|cleanup\/(retry|cancel)))$/;
    if (url.origin !== window.location.origin || !allowed.test(url.pathname) ||
        url.searchParams.get("idempotency_key") !== ref || url.searchParams.get("ledger_id") !== scope.ledgerId ||
        !store.matches(JSON.parse(url.searchParams.get("draft_scope")), scope)) throw Error("invalid_attachment_target");
  }
  const MAX_GET_URL_LENGTH = 4096;
  const ATTACHMENT_HASH_ALLOWANCE = 45;
  const RETURN_FIELD_LIMITS = {
    return_to: 32, return_after: 10, return_month: 10, return_filter: 32, return_page: 10,
    return_tag: 64, return_category: 64, return_home_currency_code: 8, return_granularity: 16,
    return_ranking_metric: 16, return_merchant_category: 64, return_recurring_public_id: 36,
    return_payment_expense_id: 10, return_payment_month: 10, return_import_public_id: 36,
    return_import_line_number: 10, return_import_expense_id: 10, return_receipt_key: 64,
    return_receipt_expense_id: 10, return_review_ref: 36, return_review_expense_id: 10,
    return_review_family: 32, return_duplicate_expense_id: 10, return_category_draft_ref: 36,
    return_category_receipt_key: 36, return_batch_ids: 3800,
  };
  function returnFieldMaxLength(name, returnTo) {
    if (name === "return_query") return returnTo === "recurring_occurrence" ? 150 : 80;
    return RETURN_FIELD_LIMITS[name] || 0;
  }
  function isAllowedReturnEntry(name, value, returnTo) {
    const trimmed = String(value || "").trim();
    const maxLen = returnFieldMaxLength(name, returnTo);
    return Boolean(trimmed && maxLen && Array.from(trimmed).length <= maxLen);
  }
  function copyBoundedReturnParams(entries, targetParams, baseUrl, extraAllowance) {
    const returnTo = String(Object.fromEntries(entries).return_to || "").trim();
    for (const [name, value] of entries) {
      if (!isAllowedReturnEntry(name, value, returnTo)) continue;
      targetParams.set(name, value);
      if (baseUrl.href.length + extraAllowance > MAX_GET_URL_LENGTH) targetParams.delete(name);
    }
  }
  function taskPage(action) {
    const url = new URL(action, window.location.href);
    const path = url.pathname === "/web/pending/upload" ? "/web/pending" :
      url.pathname.replace(/\/original\/(attach|verify|replenish|cleanup\/(retry|cancel))$/, "/original");
    const candidate = new URL(path, url.origin);
    candidate.searchParams.set("ledger_id", url.searchParams.get("ledger_id"));
    copyBoundedReturnParams([...url.searchParams.entries()], candidate.searchParams, candidate, ATTACHMENT_HASH_ALLOWANCE);
    return candidate.pathname + candidate.search;
  }
  async function retain(scope, ref, values, file) {
    validateAction(scope, ref, values);
    const previous = store.read(ref);
    if (previous && (!store.matches(previous.scope, scope) || previous.phase !== "editing")) {
      throw Error("submitted_snapshot_is_immutable");
    }
    const meta = file ? await window.TicketboxDraftFiles.put(store.key(ref), scope, file) : {};
    try {
      return store.save(scope, ref, "editing", {...values, ...meta});
    } catch (error) {
      if (file && meta.file_sha256 !== previous?.values.file_sha256) {
        await window.TicketboxDraftFiles.remove(store.key(ref), meta.file_sha256);
      }
      throw error;
    }
  }
  async function readSource(scope, ref) {
    const record = store.read(ref);
    if (!record || !store.matches(record.scope, scope)) throw Error("draft_binding_changed");
    validateAction(scope, ref, record.values);
    const file = record.values.file_sha256 ? await window.TicketboxDraftFiles.get(
      store.key(ref), scope, record.values, store.matches) : null;
    return {record, file};
  }
  async function submitted(scope, ref) {
    const {record, file} = await readSource(scope, ref);
    return {record: store.save(scope, ref, "submitted", record.values), file};
  }
  async function acknowledge(ack) {
    // Remove the accepted intent first. A Blob cleanup failure cannot reopen it.
    if (!store.acknowledge(ack)) return false;
    await window.TicketboxDraftFiles.remove(store.key(ack.clientRef));
    return true;
  }
  async function discardRejected(proof) {
    if (!store.canDiscardRejected(proof)) return false;
    // Keep the rejected intent discoverable if Blob cleanup fails; callers hold its lock.
    await window.TicketboxDraftFiles.remove(store.key(proof.clientRef));
    return store.discardRejected(proof);
  }
  async function discardEditing(scope, clientRef) {
    const record = store.read(clientRef);
    if (!record) return true;
    if (record.phase !== "editing" || !store.matches(record.scope, scope)) return false;
    await window.TicketboxDraftFiles.remove(store.key(clientRef));
    return store.discardLocal({scope, clientRef, values: record.values, decision: "discard-local"});
  }
  window.TicketboxAttachmentDrafts = {
    store, taskPage, copyBoundedReturnParams, retain, readSource, submitted, acknowledge, discardRejected, discardEditing,
  };
})(window);
