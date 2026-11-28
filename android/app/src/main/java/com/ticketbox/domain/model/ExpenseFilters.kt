package com.ticketbox.domain.model

import java.time.Instant
import java.time.LocalDate
import java.time.OffsetDateTime
import java.time.YearMonth
import java.time.ZoneId

private val TAG_SPLIT_REGEX = Regex("[,，;；\\n]+")

data class ExpenseFilterCriteria(
    val month: String = "",
    val category: String = "",
    val tag: String = "",
    val query: String = "",
    val zoneId: ZoneId = ZoneId.systemDefault(),
)

fun expenseLedgerMonth(
    expense: Expense,
    zoneId: ZoneId = ZoneId.systemDefault(),
): String? {
    return expense.ledgerLocalDate(zoneId)?.let { YearMonth.from(it).toString() }
}

/**
 * The most-recently-used merchants from the confirmed cache, each carrying the
 * category last paired with it — fuel for the manual-entry sheet's "最近" quick
 * fill. Ordered newest-first by the expense's own timestamp (ISO-8601 strings
 * sort in time order), de-duplicated by merchant so the first (most recent)
 * occurrence wins both the slot and its category. Blank merchants are skipped.
 *
 * This is a pure derivation over already-confirmed rows the user created or
 * approved — tapping a chip is a manual fill, so it does not run afoul of the
 * "AI/OCR only fills blanks" rule.
 */
private fun Expense.recentSortKey(): String? =
    if (accountingTime != null) accountingTime.accountingDate else expenseTime ?: confirmedAt ?: createdAt

private fun Expense.hasReusableRecentCategory(): Boolean {
    if (categoryOneOff) return false
    val sub = originalSubmission?.takeIf { rowVersion <= 1L } ?: return true
    if (sub.categoryChoice != "one_off") return true
    return sub.category != null && normalizeExpenseCategory(sub.category) != normalizeExpenseCategory(category)
}

fun recentLedgerMerchants(
    expenses: List<Expense>,
    limit: Int = 8,
): List<RecentMerchant> {
    if (limit <= 0) return emptyList()
    val order = mutableListOf<String>()
    val seen = mutableSetOf<String>()
    val displayByKey = mutableMapOf<String, String>()
    val categoryByKey = mutableMapOf<String, String>()
    for (expense in expenses.sortedByDescending { it.recentSortKey() }) {
        val merchant = expense.merchant?.trim().orEmpty()
        if (merchant.isEmpty()) continue
        val key = merchant.lowercase()
        if (seen.add(key) && order.size < limit) {
            order += key
            displayByKey[key] = merchant
        }
        if (key in displayByKey && key !in categoryByKey && expense.hasReusableRecentCategory()) {
            categoryByKey[key] = expense.category
        }
    }
    return order.map { key ->
        RecentMerchant(merchant = displayByKey.getValue(key), category = categoryByKey[key].orEmpty())
    }
}

/**
 * Step a ``yyyy-MM`` ledger month by [delta] months, returning the new
 * ``yyyy-MM`` string. Blank or unparseable input (e.g. the "全部月份" sentinel)
 * yields null so the caller can hide the prev/next affordance rather than
 * inventing a month. Pure — drives the ledger inline ‹ › month switch.
 */
fun shiftLedgerMonth(month: String, delta: Long): String? {
    val parsed = runCatching { YearMonth.parse(month.trim()) }.getOrNull() ?: return null
    return parsed.plusMonths(delta).toString()
}

internal fun Expense.normalizedTagNames(): List<String> {
    val raw = tags ?: return emptyList()
    val seen = mutableSetOf<String>()
    return TAG_SPLIT_REGEX.split(raw)
        .map { it.trim().replace(Regex("\\s+"), " ") }
        .filter { it.isNotBlank() }
        .filter { seen.add(it.lowercase()) }
}

private fun Expense.ledgerLocalDate(zoneId: ZoneId): LocalDate? {
    accountingTime?.let { evidence ->
        return evidence.accountingDate?.let { runCatching { LocalDate.parse(it) }.getOrNull() }
    }
    val value = expenseTime ?: confirmedAt ?: return null
    return runCatching { Instant.parse(value).atZone(zoneId).toLocalDate() }
        .recoverCatching { OffsetDateTime.parse(value).toInstant().atZone(zoneId).toLocalDate() }
        .recoverCatching { LocalDate.parse(value.take(10)) }
        .getOrNull()
}
