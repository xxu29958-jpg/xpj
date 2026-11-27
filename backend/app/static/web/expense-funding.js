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
    let lastSyncedTotal = total();
    const save = () => { raw.value = JSON.stringify(parts); renderedRaw = raw.value; raw.dispatchEvent(new Event("input", {bubbles: true})); };
    function accountPicker(part) {
      const choice = document.createElement("select"); choice.add(new Option(refund ? "选择实际退入账户" : "选择实际付款账户", ""));
      accounts.filter(account => refund || account.credit_kind !== "one_off").forEach(account => choice.add(new Option(account.name + " · " + account.currency_code, account.public_id)));
      if (part.account_public_id && !accounts.some(a => a.public_id === part.account_public_id)) {
        choice.add(new Option((part.account_name || "原账户") + " · 当前不可用，原输入保留", part.account_public_id));
      }
      choice.value = part.account_public_id || "";
      choice.addEventListener("change", () => {
        const selected = accounts.find(a => a.public_id === choice.value);
        Object.assign(part, {account_public_id: choice.value, account_row_version: selected?.row_version || 0,
          account_currency: selected?.currency_code || "", account_name: selected?.name || "", expense_currency: currency()});
        if (parts.length === 1 && !part.expense_amount && total()) part.expense_amount = total();
        if (part.account_currency === part.expense_currency) part.account_amount = part.expense_amount;
        lastSyncedTotal = total();
        save(); render();
      });
      return choice;
    }
    function render() {
      holder.replaceChildren();
      parts.forEach(part => {
        const row = document.createElement("div"); row.className = "product-form-grid";
        const label = (text, input) => {
          const field = document.createElement("div"); field.className = "product-field";
          const caption = document.createElement("label"); caption.textContent = text;
          input.id = "funding-" + part.component_id + "-" + row.childElementCount;
          caption.htmlFor = input.id;
          field.append(caption, input); row.append(field); input.className = "product-input";
        };
        const choice = accountPicker(part);
        label(refund ? "退款去向" : "付款账户", choice);
        for (const [key, text] of [["expense_amount", (refund ? "原币退款组成（" : "抵付消费金额（") + part.expense_currency + "）"],
          ["account_amount", (refund ? "实际退入 / 抵扣（" : "实际扣款 / 信用使用（") + (part.account_currency || "先选账户") + "）"]]) {
          if (key === "account_amount" && part.account_currency === part.expense_currency) continue;
          const input = document.createElement("input"); input.type = "text"; input.inputMode = "decimal"; input.value = part[key] || "";
          input.dataset.fundingAmountKey = key;
          input.addEventListener("input", () => {
            part[key] = input.value;
            if (key === "expense_amount" && part.account_currency === part.expense_currency) part.account_amount = input.value;
            save();
          }); label(text, input);
        }
        if (!refund) row.append(openingOption(part, save));
        const remove = document.createElement("button"); remove.type = "button"; remove.className = "product-button product-button--quiet";
        remove.textContent = refund ? "移除这个去向" : "移除这项付款"; remove.onclick = () => { parts = parts.filter(p => p !== part); save(); render(); };
        row.append(remove); holder.append(row);
      });
      disabled();
    }
    function syncSinglePayerTotal(rerenderCurrency) {
      const nextTotal = total();
      if (parts.length === 1) {
        const part = parts[0];
        const nextCurrency = currency();
        const tracksTotal = part.expense_amount === "" || part.expense_amount === lastSyncedTotal;
        const currencyChanged = part.expense_currency !== nextCurrency;
        if (tracksTotal || currencyChanged) {
          part.expense_currency = nextCurrency;
          if (tracksTotal) part.expense_amount = nextTotal;
          if (part.account_currency === part.expense_currency) part.account_amount = part.expense_amount;
          const amountInput = holder.querySelector('[data-funding-amount-key="expense_amount"]');
          if (amountInput && !rerenderCurrency && !currencyChanged) amountInput.value = part.expense_amount;
          else if (currencyChanged) render();
          save();
        }
      }
      lastSyncedTotal = nextTotal;
    }
    function disabled() {
      const locked = raw.readOnly || raw.disabled || raw.closest("fieldset:disabled") ||
        (form.dataset.offsetDraftPhase && form.dataset.offsetDraftPhase !== "editing") ||
        (form.dataset.expensereviewDraftPhase && form.dataset.expensereviewDraftPhase !== "editing");
      editor.querySelector("[data-funding-add]").disabled = locked || parts.length >= 8;
      holder.querySelectorAll("input, select, button").forEach(control => { control.disabled = locked; });
    }
    function restore() {
      if (renderedRaw !== raw.value) { parts = JSON.parse(raw.value || "[]"); renderedRaw = raw.value; lastSyncedTotal = total(); render(); }
      else disabled();
    }
    editor.querySelector("[data-funding-add]").onclick = () => {
      parts.push({component_id: crypto.randomUUID(), account_public_id: "", account_row_version: 0,
        expense_currency: currency(), expense_amount: "", account_currency: "", account_amount: ""}); save(); render();
    };
    totalControl()?.addEventListener("input", () => syncSinglePayerTotal(false));
    currencyControl()?.addEventListener("change", () => syncSinglePayerTotal(true));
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
