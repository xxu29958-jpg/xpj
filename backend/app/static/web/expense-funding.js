(function (window, document) {
  "use strict";
  function openingOption(part, save) {
    const included = document.createElement("input"); included.type = "checkbox"; included.checked = part.included_in_opening === true;
    included.onchange = () => { part.included_in_opening = included.checked; save(); };
    const older = document.createElement("details"); older.className = "product-disclosure";
    older.open = included.checked;
    const summary = document.createElement("summary"); summary.textContent = "这笔消费早于账户期初？";
    const check = document.createElement("label"); check.className = "product-check";
    check.append(included, document.createTextNode("已纳入该账户期初，不再扣款"));
    older.append(summary, check);
    return older;
  }

  function mount(root) {
  root.querySelectorAll("[data-funding-editor]").forEach(editor => {
    if (editor.dataset.fundingMounted) return;
    editor.dataset.fundingMounted = "true";
    const form = editor.closest("form"), raw = form.elements.namedItem("funding_json");
    let accounts = JSON.parse(editor.dataset.accounts);
    const holder = editor.querySelector("[data-funding-rows]");
    const refund = editor.dataset.refund === "true";
    const currencyControl = () => form.elements.namedItem("currency_code") || form.elements.namedItem("original_currency_code") || form.elements.namedItem("original_currency");
    const totalControl = () => refund ? form.elements.namedItem("original_amount") : form.elements.namedItem("amount_major") || form.elements.namedItem("amount_yuan");
    const currency = () => currencyControl().value;
    const total = () => totalControl()?.value.trim() || "";
    let parts = [];
    let renderedRaw = null;
    let sanitizedEditable = false;
    let lastSyncedTotal = total();
    const save = () => { raw.value = JSON.stringify(parts); renderedRaw = raw.value; raw.dispatchEvent(new Event("input", {bubbles: true})); };
    function reconcilePartAmounts(part, nextExpenseCurrency, nextAccountCurrency) {
      const accountCurrencyChanged = nextAccountCurrency !== undefined && part.account_currency !== nextAccountCurrency;
      const expenseCurrencyChanged = part.expense_currency !== nextExpenseCurrency;
      if (nextAccountCurrency !== undefined) part.account_currency = nextAccountCurrency;
      part.expense_currency = nextExpenseCurrency;
      if (part.account_currency === part.expense_currency) {
        part.account_amount = part.expense_amount;
        delete part.account_amount_explicit;
        delete part.legacy_unconfirmed_account_amount;
      } else if (accountCurrencyChanged || expenseCurrencyChanged) {
        part.account_amount = "";
        delete part.tracks_total;
        delete part.account_amount_explicit;
        delete part.legacy_unconfirmed_account_amount;
      } else if (part.account_amount_explicit !== true && part.account_amount) {
        part.legacy_unconfirmed_account_amount = part.account_amount;
        part.account_amount = "";
      }
      return expenseCurrencyChanged;
    }
    function legacyAmountPrompt(part) {
      const legacyVal = part.legacy_unconfirmed_account_amount;
      if (!legacyVal || part.account_amount || part.account_currency === part.expense_currency) return null;
      const confirmBtn = document.createElement("button");
      confirmBtn.type = "button";
      confirmBtn.className = "product-button product-button--quiet";
      confirmBtn.dataset.fundingConfirmLegacy = legacyVal;
      confirmBtn.textContent = "确认沿用原草稿扣款额 " + legacyVal + (part.account_currency ? " " + part.account_currency : "");
      confirmBtn.onclick = () => {
        part.account_amount = legacyVal;
        part.account_amount_explicit = true;
        delete part.legacy_unconfirmed_account_amount;
        save();
        render();
      };
      return confirmBtn;
    }
    function accountPicker(part) {
      const choice = document.createElement("select"); choice.add(new Option(refund ? "选择实际退入账户" : "选择实际付款账户", ""));
      accounts.filter(account => refund || account.credit_kind !== "one_off").forEach(account => choice.add(new Option(account.name + " · " + account.currency_code, account.public_id)));
      if (part.account_public_id && !accounts.some(a => a.public_id === part.account_public_id)) {
        choice.add(new Option((part.account_name || "原账户") + " · 当前不可用，原输入保留", part.account_public_id));
      }
      choice.value = part.account_public_id || "";
      choice.addEventListener("change", () => {
        const selected = accounts.find(a => a.public_id === choice.value);
        Object.assign(part, {account_public_id: choice.value, account_row_version: selected?.row_version || 0, account_name: selected?.name || ""});
        if (parts.length === 1 && part.tracks_total !== false && !part.expense_amount) {
          if (total()) part.expense_amount = total();
          if (selected && selected.currency_code === currency()) part.tracks_total = true;
          else delete part.tracks_total;
        } else if (!selected || selected.currency_code !== currency()) {
          delete part.tracks_total;
        }
        reconcilePartAmounts(part, currency(), selected?.currency_code || "");
        lastSyncedTotal = total();
        save(); render();
      });
      return choice;
    }
    function handleAmountInput(part, key, rawVal) {
      part[key] = rawVal;
      part.tracks_total = false;
      if (key === "account_amount") {
        if (rawVal.trim() !== "") {
          part.account_amount_explicit = true;
          delete part.legacy_unconfirmed_account_amount;
        } else {
          delete part.account_amount_explicit;
        }
      } else if (part.account_currency === part.expense_currency) {
        part.account_amount = rawVal;
      }
      save();
    }
    function renderAmountField(part, key, text, row, labelFn) {
      if (key === "account_amount" && part.account_currency === part.expense_currency) return;
      const input = document.createElement("input");
      input.type = "text";
      input.inputMode = "decimal";
      input.value = part[key] || "";
      input.dataset.fundingAmountKey = key;
      if (key === "account_amount" && !part.account_amount && part.legacy_unconfirmed_account_amount) {
        input.placeholder = "原草稿已填 " + part.legacy_unconfirmed_account_amount + "，请确认或重填";
      }
      const legacyBtn = key === "account_amount" ? legacyAmountPrompt(part) : null;
      input.addEventListener("input", () => {
        handleAmountInput(part, key, input.value);
        if (legacyBtn && input.value.trim() !== "") {
          legacyBtn.remove();
          input.placeholder = "";
          if (typeof input.removeAttribute === "function") input.removeAttribute("placeholder");
        }
      });
      labelFn(text, input);
      if (legacyBtn) row.append(legacyBtn);
    }
    function render() {
      holder.replaceChildren();
      const summaryEl = editor.closest?.("details")?.querySelector?.("[data-funding-summary]");
      if (summaryEl) {
        if (parts.length === 1 && parts[0].account_public_id) {
          const acct = accounts.find(a => a.public_id === parts[0].account_public_id);
          const name = acct?.name || parts[0].account_name || "已选账户";
          const code = acct?.currency_code || parts[0].account_currency || "";
          summaryEl.textContent = "已选择：" + name + (code ? " · " + code : "");
        } else if (parts.length > 1) summaryEl.textContent = `已选择 ${parts.length} 项付款`;
        else summaryEl.textContent = "可选，支持分开付款";
      }
      const expenseCaption = refund ? "原币退款组成（" : "抵付消费金额（";
      const accountCaption = refund ? "实际退入 / 抵扣（" : "实际扣款 / 信用使用（";
      parts.forEach(part => {
        const row = document.createElement("div"); row.className = "product-form-grid";
        const label = (text, input) => {
          const field = document.createElement("div"); field.className = "product-field";
          const caption = document.createElement("label"); caption.textContent = text;
          input.id = "funding-" + part.component_id + "-" + row.childElementCount;
          caption.htmlFor = input.id;
          field.append(caption, input); row.append(field); input.className = "product-input";
        };
        label(refund ? "退款去向" : "付款账户", accountPicker(part));
        renderAmountField(part, "expense_amount", expenseCaption + part.expense_currency + "）", row, label);
        renderAmountField(part, "account_amount", accountCaption + (part.account_currency || "先选账户") + "）", row, label);
        if (!refund) row.append(openingOption(part, save));
        const remove = document.createElement("button"); remove.type = "button"; remove.className = "product-button product-button--quiet";
        remove.textContent = refund ? "移除这个去向" : "移除这项付款";
        remove.onclick = () => { parts = parts.filter(p => p !== part); syncFundingTotals(true); save(); render(); };
        row.append(remove); holder.append(row);
      });
      disabled();
    }
    function syncFundingTotals(rerenderCurrency) {
      const nextTotal = total(), nextCurrency = currency();
      let changed = false, currencyChanged = false;
      parts.forEach(part => {
        const tracksTotal = parts.length === 1 && part.tracks_total !== false &&
          (part.expense_amount === "" ? part.tracks_total === true : part.expense_amount === lastSyncedTotal);
        if (tracksTotal && part.expense_amount !== nextTotal) { part.expense_amount = nextTotal; changed = true; }
        if (reconcilePartAmounts(part, nextCurrency)) { currencyChanged = true; changed = true; }
        else if (tracksTotal && part.account_currency === part.expense_currency) { part.account_amount = nextTotal; changed = true; }
      });
      if (changed) {
        const amountInput = parts.length === 1 ? holder.querySelector('[data-funding-amount-key="expense_amount"]') : null;
        if (amountInput && !rerenderCurrency && !currencyChanged) amountInput.value = parts[0].expense_amount;
        else if (currencyChanged || rerenderCurrency) render();
        save();
      }
      lastSyncedTotal = nextTotal;
    }
    function isLocked() {
      const p = form.dataset;
      return Boolean(raw.readOnly || raw.disabled || raw.closest("fieldset:disabled") ||
        [p.manualDraftPhase, p.fundingDraftPhase, p.offsetDraftPhase, p.expensereviewDraftPhase].some(v => v && v !== "editing"));
    }
    function disabled() {
      const locked = isLocked();
      editor.querySelector("[data-funding-add]").disabled = locked || parts.length >= 8;
      holder.querySelectorAll("input, select, button").forEach(control => { control.disabled = locked; });
    }
    function sanitizeEditableParts() {
      let dirty = false;
      parts.forEach(part => {
        if (part.account_currency && part.expense_currency && part.account_currency !== part.expense_currency &&
            part.account_amount && part.account_amount_explicit !== true) {
          part.legacy_unconfirmed_account_amount = part.account_amount;
          part.account_amount = "";
          dirty = true;
        }
      });
      if (dirty) { raw.value = JSON.stringify(parts); renderedRaw = raw.value; }
      sanitizedEditable = true;
    }
    function restore() {
      if (renderedRaw !== raw.value) {
        parts = JSON.parse(raw.value || "[]");
        renderedRaw = raw.value;
        sanitizedEditable = false;
        if (!isLocked()) sanitizeEditableParts();
        lastSyncedTotal = total(); render();
      } else if (!isLocked() && !sanitizedEditable) {
        sanitizeEditableParts(); render();
      } else disabled();
    }
    editor.querySelector("[data-funding-add]").onclick = () => {
      parts.push({component_id: crypto.randomUUID(), account_public_id: "", account_row_version: 0,
        expense_currency: currency(), expense_amount: "", account_currency: "", account_amount: ""}); save(); render();
    };
    totalControl()?.addEventListener("input", () => syncFundingTotals(false));
    currencyControl()?.addEventListener("change", () => syncFundingTotals(true));
    form.addEventListener("ticketbox:funding-accounts-updated", () => {
      accounts = JSON.parse(editor.dataset.accounts || "[]");
      renderedRaw = null;
      restore();
    });
    form.addEventListener("ticketbox:manual-restored", restore);
    form.addEventListener("ticketbox:funding-state", restore);
    restore();
  });
  }
  window.TicketboxExpenseFunding = {mount};
  mount(document);
})(window, document);
