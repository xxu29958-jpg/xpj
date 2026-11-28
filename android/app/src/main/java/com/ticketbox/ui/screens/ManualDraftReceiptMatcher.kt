package com.ticketbox.ui.screens

import com.ticketbox.data.repository.readExpenseFunding
import com.ticketbox.domain.model.CurrencyCode
import com.ticketbox.domain.model.Expense
import com.ticketbox.domain.model.ExpenseAccountingTime
import com.ticketbox.domain.model.ExpenseTimeInput
import com.ticketbox.domain.model.ManualExpenseSubmission
import com.ticketbox.domain.model.normalizeExpenseCategory
import com.ticketbox.presentation.parseMinorAmount
import com.ticketbox.viewmodel.readExpenseTimeForm

private fun ManualExpenseSheetDraft.canonicalTimeKey(): String {
    val form = readExpenseTimeForm(timeFormJson) ?: return "raw:$expenseTime"
    val resolved = form.resolve()
    val inp = resolved.input
    return if (inp != null) {
        listOf(
            inp.precision, inp.calendarRevision.toString(), inp.userLocalDate.orEmpty(),
            inp.instantUtc.orEmpty(), inp.sourceTimezone.orEmpty(),
            inp.sourceUtcOffsetSeconds?.toString().orEmpty(), inp.accountingDate.orEmpty(),
        ).joinToString("|")
    } else if (resolved.instant != null) {
        "instant:${resolved.instant}:${form.sourceZone}:${form.offsetSeconds}"
    } else {
        "unresolved:${form.precision}:${form.date}:${form.time}:${form.sourceZone}:${form.offsetSeconds}:${form.calendarRevision}"
    }
}

internal fun ManualExpenseSheetDraft.contentFingerprint(): String = listOf(
    parseMinorAmount(amountText, currency)?.toString().orEmpty(),
    currency.storageKey, merchant.trim(), normalizeExpenseCategory(category),
    note.trim(), categoryChoice.orEmpty(), fundingJson, canonicalTimeKey(),
).joinToString("\u001f")

private fun String?.matchesDraftMerchant(expectedMerchant: String): Boolean {
    val raw = orEmpty().trim()
    return if (expectedMerchant.isEmpty()) raw.isEmpty() || raw == "手动" else raw == expectedMerchant
}

private fun ExpenseAccountingTime?.matchesDraftTime(draft: ManualExpenseSheetDraft): Boolean {
    val actual = this ?: return true
    if (actual.precision == "unknown") return true
    val expected = readExpenseTimeForm(draft.timeFormJson)?.resolve()?.input ?: return true
    val sameInstantAndZone = actual.precision == expected.precision &&
        actual.userLocalDate == expected.userLocalDate &&
        actual.instantUtc == expected.instantUtc &&
        actual.sourceTimezone == expected.sourceTimezone &&
        actual.sourceUtcOffsetSeconds == expected.sourceUtcOffsetSeconds
    val sameAccountingDay = expected.accountingDate == null || actual.accountingDate == expected.accountingDate
    return sameInstantAndZone && sameAccountingDay
}

private fun ExpenseTimeInput?.matchesExpectedTime(expected: ExpenseTimeInput?): Boolean {
    if (this == null || expected == null) return true
    val sameZone = precision == expected.precision &&
        userLocalDate == expected.userLocalDate &&
        instantUtc == expected.instantUtc &&
        sourceTimezone == expected.sourceTimezone &&
        sourceUtcOffsetSeconds == expected.sourceUtcOffsetSeconds
    return sameZone && (expected.accountingDate == null || accountingDate == expected.accountingDate)
}

private fun ManualExpenseSubmission.matchesDraftMoneyAndFields(
    draft: ManualExpenseSheetDraft,
    expectedMinor: Long,
): Boolean {
    val subCurrency = originalCurrency?.let(CurrencyCode::fromStorageKeyOrNull) ?: draft.currency
    val subMinor = originalAmount?.let { parseMinorAmount(it, subCurrency) }
    return subMinor == expectedMinor &&
        subCurrency == draft.currency &&
        merchant.matchesDraftMerchant(draft.merchant.trim()) &&
        normalizeExpenseCategory(category) == normalizeExpenseCategory(draft.category) &&
        categoryChoice.orEmpty() == draft.categoryChoice.orEmpty() &&
        note?.trim().orEmpty() == draft.note.trim()
}

private fun ManualExpenseSubmission.matchesDraft(
    draft: ManualExpenseSheetDraft,
    expectedMinor: Long,
): Boolean {
    val expectedFunding = runCatching { readExpenseFunding(draft.fundingJson, draft.currency, expectedMinor) }.getOrNull()
    val expectedTime = readExpenseTimeForm(draft.timeFormJson)?.resolve()?.input
    return matchesDraftMoneyAndFields(draft, expectedMinor) &&
        funding.orEmpty() == expectedFunding.orEmpty() &&
        timeInput.matchesExpectedTime(expectedTime)
}

internal fun Expense.matchesSubmittedDraft(draft: ManualExpenseSheetDraft): Boolean {
    val expectedMinor = parseMinorAmount(draft.amountText, draft.currency) ?: return false
    originalSubmission?.let { return it.matchesDraft(draft, expectedMinor) }
    val actualMinor = originalAmountMinor ?: amountCents
    return actualMinor == expectedMinor &&
        originalCurrencyCode == draft.currency &&
        merchant.matchesDraftMerchant(draft.merchant.trim()) &&
        category == normalizeExpenseCategory(draft.category) &&
        note?.trim().orEmpty() == draft.note.trim() &&
        accountingTime.matchesDraftTime(draft)
}
