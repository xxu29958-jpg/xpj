/* Browser-local unsubmitted intent storage. No money rules, credentials or IO to
 * the server. Callers hold the exclusive per-intent Web Lock while mutating. */
(function (window) {
  "use strict";
  const axes = ["datasetId", "clientGeneration", "accountId", "ledgerId", "deviceId"];

  function createStore({prefix, fields, validRef, legacyMissing = [], optionalFields = []}) {
    fields = [...fields, ...optionalFields];

    function key(ref) {
      if (typeof ref !== "string" || !validRef.test(ref)) throw Error("invalid_draft_ref");
      return prefix + ref;
    }

    function matches(left, right, includeDevice = true) {
      return axes.every(axis => (!includeDevice && axis === "deviceId") || left[axis] === right[axis]);
    }

    function scopeValue(scope) {
      const result = {};
      axes.forEach(axis => {
        if (typeof scope[axis] !== "string" || !scope[axis] || scope[axis].length > 256) {
          throw Error("invalid_draft_scope");
        }
        result[axis] = scope[axis];
      });
      return result;
    }

    function fieldValues(values) {
      const result = {};
      fields.forEach(name => {
        // Missing accounting evidence stays absent on v1 retry; never acquire
        // the new page's calendar revision or zone during recovery.
        if (optionalFields.includes(name) && values[name] === undefined) return;
        // Older drafts did not capture the home basis. Keep them discoverable;
        // an empty basis cannot become today's default during restore or retry.
        if (legacyMissing.includes(name) && values[name] === undefined) {
          result[name] = "";
          return;
        }
        if (typeof values[name] !== "string") throw Error("invalid_draft_fields");
        result[name] = values[name];
      });
      return result;
    }

    function read(ref) {
      const raw = window.localStorage.getItem(key(ref));
      if (raw === null) return null;
      if (raw.length > 131072) throw Error("draft_too_large");
      const record = JSON.parse(raw);
      if (record.version !== 1 || record.clientRef !== ref ||
          !["editing", "submitted", "blocked"].includes(record.phase) ||
          !Number.isFinite(record.updatedAt)) throw Error("unsupported_draft");
      scopeValue(record.scope);
      fieldValues(record.values);
      return record;
    }

    function resolveBlockedServerResult(previous, phase, serverResult) {
      const candidate = serverResult || (previous ? previous.serverResult : "") || "";
      return phase === "blocked" && ["rejected", "conflict"].includes(candidate) ? candidate : "";
    }

    function assertValidTransition(previous, next, serverResult) {
      if (!previous) return;
      if (!matches(previous.scope, next.scope)) throw Error("draft_binding_changed");
      if (previous.serverResult === "conflict" && next.phase !== "blocked") throw Error("conflicted_draft_is_blocked");
      if (previous.phase === "editing" || serverResult === "rejected") return;
      if (next.phase === "editing" || JSON.stringify(fieldValues(previous.values)) !== JSON.stringify(next.values)) {
        throw Error("submitted_snapshot_is_immutable");
      }
    }

    function resolveSavedAfterSave(previous, phase, afterSave) {
      if (phase === "editing") return "";
      const candidate = afterSave || (previous ? previous.afterSave : "") || "";
      return candidate === "continue" ? "continue" : "";
    }

    function save(scope, ref, phase, values, serverResult = "", afterSave = "") {
      const next = {version: 1, scope: scopeValue(scope), clientRef: ref, phase,
        values: fieldValues(values), updatedAt: Date.now()};
      if (!["editing", "submitted", "blocked"].includes(phase)) throw Error("invalid_draft_phase");
      const previous = read(ref);
      const sticky = resolveBlockedServerResult(previous, phase, serverResult);
      if (sticky) next.serverResult = sticky;
      const cont = resolveSavedAfterSave(previous, phase, afterSave);
      if (cont) next.afterSave = cont;
      assertValidTransition(previous, next, serverResult);
      return write(next);
    }

    function write(record) {
      const raw = JSON.stringify(record);
      if (raw.length > 131072) throw Error("draft_too_large");
      window.localStorage.setItem(key(record.clientRef), raw);
      return record;
    }

    function classifyUnreadableScope(storageKey, scope) {
      let raw;
      try {
        raw = window.localStorage.getItem(storageKey);
      } catch (_error) {
        return "unattributable";
      }
      if (!raw) return "unattributable";
      let parsed;
      try {
        parsed = JSON.parse(raw);
      } catch (_error) {
        return "unattributable";
      }
      if (!parsed || typeof parsed !== "object" || !parsed.scope || typeof parsed.scope !== "object") {
        return "unattributable";
      }
      const identityAxes = ["datasetId", "clientGeneration", "accountId", "ledgerId"];
      let seen = 0;
      for (const axis of identityAxes) {
        const value = parsed.scope[axis];
        if (typeof value === "string" && value && value.length <= 256) {
          seen += 1;
          if (value !== scope[axis]) return "other";
        }
      }
      return seen === identityAxes.length ? "current" : "unattributable";
    }

    function inspect(scope) {
      const records = [];
      let unreadableCount = 0;
      let unattributableErrorCount = 0;
      const storage = window.localStorage;
      for (let index = 0; index < storage.length; index += 1) {
        const name = storage.key(index);
        if (!name || !name.startsWith(prefix)) continue;
        let record;
        try {
          record = read(name.slice(prefix.length));
        } catch (_error) {
          const kind = classifyUnreadableScope(name, scope);
          if (kind === "current") unreadableCount += 1;
          else if (kind === "unattributable") unattributableErrorCount += 1;
          continue;
        }
        if (record && matches(record.scope, scope, false)) records.push(record);
      }
      records.sort((left, right) => right.updatedAt - left.updatedAt);
      return {records, unreadableCount, unattributableErrorCount};
    }

    function list(scope) {
      const records = [];
      const storage = window.localStorage;
      for (let index = 0; index < storage.length; index += 1) {
        const name = storage.key(index);
        if (!name || !name.startsWith(prefix)) continue;
        const record = read(name.slice(prefix.length));
        if (record && matches(record.scope, scope, false)) records.push(record);
      }
      return records.sort((left, right) => right.updatedAt - left.updatedAt);
    }

    function isVerifiedMultilineConflictMatch(record, verifiedSerializedValues) {
      return typeof verifiedSerializedValues === "string" &&
        verifiedSerializedValues.length > 0 &&
        typeof record.values.note === "string" &&
        /[\r\n]/.test(record.values.note) &&
        JSON.stringify(fieldValues(record.values)) === verifiedSerializedValues;
    }

    function acknowledge(ack, continuedValues, verifiedSerializedValues) {
      const record = read(ack.clientRef);
      if (!record || !matches(record.scope, scopeValue(ack.scope))) return false;
      if (record.serverResult === "conflict" && !isVerifiedMultilineConflictMatch(record, verifiedSerializedValues)) {
        return false;
      }
      if (continuedValues === undefined) window.localStorage.removeItem(key(ack.clientRef));
      else {
        const next = {...record, phase: "editing", values: fieldValues(continuedValues), updatedAt: Date.now()};
        delete next.serverResult;
        write(next);
      }
      return true;
    }

    function canDiscardRejected(proof) {
      const record = read(proof.clientRef);
      if (!record || record.phase !== "blocked" || proof.serverResult !== "rejected" ||
          !matches(record.scope, scopeValue(proof.scope)) ||
          JSON.stringify(fieldValues(record.values)) !== JSON.stringify(fieldValues(proof.values))) return false;
      return true;
    }

    function discardRejected(proof) {
      if (!canDiscardRejected(proof)) return false;
      window.localStorage.removeItem(key(proof.clientRef));
      return true;
    }

    function discardReviewed(proof) {
      const record = read(proof.clientRef);
      if (!record || record.phase !== "blocked" || proof.serverResult !== "accepted-review" ||
          !matches(record.scope, scopeValue(proof.scope)) ||
          JSON.stringify(fieldValues(record.values)) !== JSON.stringify(fieldValues(proof.values))) return false;
      window.localStorage.removeItem(key(proof.clientRef));
      return true;
    }

    function discardLocal(proof) {
      const record = read(proof.clientRef);
      if (!record || proof.decision !== "discard-local" ||
          !matches(record.scope, scopeValue(proof.scope)) ||
          JSON.stringify(fieldValues(record.values)) !== JSON.stringify(fieldValues(proof.values))) return false;
      window.localStorage.removeItem(key(proof.clientRef));
      return true;
    }

    return {fields, optionalFields, key, matches, read, save, list, inspect, acknowledge, canDiscardRejected, discardRejected, discardReviewed, discardLocal};
  }

  window.TicketboxDraftStore = {createStore};
  window.TicketboxManualDrafts = createStore({
    prefix: "ticketbox:manual-draft:v1:", validRef: /^[a-f0-9]{32}$/,
    fields: ["amount_major", "currency_code", "merchant", "category", "spent_at", "note", "home_currency_code",
      "return_to", "return_recurring_public_id", "return_month", "return_payment_expense_id"],
    legacyMissing: ["home_currency_code", "return_to", "return_recurring_public_id", "return_month", "return_payment_expense_id"],
    optionalFields: ["time_precision", "calendar_revision", "user_local_date", "source_timezone",
      "source_utc_offset_seconds", "accounting_date", "original_file", "funding_json", "category_choice",
      "category_manual",
      "return_filter", "return_page", "return_tag", "return_query", "return_category", "return_home_currency_code", "return_payment_month"],
  });
})(window);
