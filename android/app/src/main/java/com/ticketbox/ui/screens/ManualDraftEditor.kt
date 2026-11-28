package com.ticketbox.ui.screens

import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.saveable.Saver
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import com.squareup.moshi.JsonClass
import com.squareup.moshi.Moshi
import com.ticketbox.data.repository.fundingInputAdapter
import com.ticketbox.data.repository.readExpenseFunding
import com.ticketbox.domain.model.CurrencyCode
import com.ticketbox.domain.model.DEFAULT_EXPENSE_CATEGORIES
import com.ticketbox.domain.model.ExpenseDraft
import com.ticketbox.domain.model.FinancialAccount
import com.ticketbox.domain.model.normalizeExpenseCategory
import com.ticketbox.presentation.formatMinorAmountInput
import com.ticketbox.presentation.nowUtcIso
import com.ticketbox.presentation.parseMinorAmount
import com.ticketbox.ui.screens.expense.rememberLedgerCalendar
import com.ticketbox.viewmodel.ExpenseTimeForm
import com.ticketbox.viewmodel.readExpenseTimeForm
import com.ticketbox.viewmodel.toSavedJson
import java.time.ZoneId
import java.util.UUID

@JsonClass(generateAdapter = true)
data class ManualExpenseSheetDraft(
    val amountText: String,
    val currency: CurrencyCode,
    val merchant: String,
    val category: String,
    val note: String,
    val expenseTime: String,
    val timeFormJson: String? = null,
    val fundingJson: String = "[]",
    val categoryChoice: String? = null,
    val manualCategorySelected: Boolean = categoryChoice == "manual",
    val clientRef: String = UUID.randomUUID().toString(),
    val edited: Boolean = false,
    val homeCurrency: CurrencyCode = currency,
)

internal fun ManualExpenseSheetInitials.toDraft(currency: CurrencyCode) = ManualExpenseSheetDraft(
    amountText ?: formatMinorAmountInput(amountMinor, currency), currency, merchant,
    category.ifBlank { DEFAULT_EXPENSE_CATEGORIES.first() }, note, expenseTime ?: nowUtcIso(),
    timeFormJson, fundingJson, categoryChoice,
)

internal fun ManualExpenseSheetDraft.nextFunding(accounts: List<FinancialAccount>, fromCache: Boolean = false): String {
    if (fromCache) return "[]"
    val row = fundingInputAdapter.fromJson(fundingJson)?.singleOrNull() ?: return "[]"
    val account = accounts.firstOrNull {
        it.publicId == row.accountId && !it.archived && it.creditKind != "one_off" &&
            it.rowVersion > row.accountVersion && it.currencyCode == row.accountCurrency &&
            row.expenseCurrency == currency.storageKey
    } ?: return "[]"
    return fundingInputAdapter.toJson(listOf(row.copy(componentId = UUID.randomUUID().toString(), accountVersion = account.rowVersion,
        accountName = account.name, expenseAmount = "", accountAmount = "", includedInOpening = false)))
}

internal fun resolveContinuedFunding(
    continueRequested: Boolean,
    pendingSync: Boolean,
    draft: ManualExpenseSheetDraft?,
    accounts: List<FinancialAccount>,
    fromCache: Boolean = false,
): String = if (continueRequested && !pendingSync && draft != null) draft.nextFunding(accounts, fromCache) else "[]"

internal class ManualDraftEditor(initial: ManualExpenseSheetDraft) {
    var value by mutableStateOf(initial)

    fun edit(change: ManualExpenseSheetDraft.() -> ManualExpenseSheetDraft) {
        value = value.change().copy(edited = true)
    }

    fun detachClientRef(nextRef: String = UUID.randomUUID().toString()) {
        value = value.copy(clientRef = nextRef, edited = true)
    }

    fun selectCategory(selected: String) {
        edit {
            copy(
                category = selected,
                manualCategorySelected = true,
                categoryChoice = if (categoryChoice == "one_off") "one_off" else "manual",
            )
        }
    }

    fun toggleCategoryOneOff(oneOff: Boolean) {
        edit {
            copy(categoryChoice = if (oneOff) "one_off" else if (manualCategorySelected) "manual" else null)
        }
    }

    fun pickRecent(picked: com.ticketbox.domain.model.RecentMerchant) {
        edit {
            if (picked.category.isBlank()) {
                copy(merchant = picked.merchant, category = if (manualCategorySelected) category else DEFAULT_EXPENSE_CATEGORIES.first())
            } else {
                copy(
                    merchant = picked.merchant,
                    category = picked.category,
                    manualCategorySelected = false,
                    categoryChoice = categoryChoice.takeIf { it == "one_off" },
                )
            }
        }
    }

    fun startNext(funding: String, home: CurrencyCode) {
        val oneOff = value.categoryChoice == "one_off"
        value = ManualExpenseSheetInitials(
            merchant = value.merchant,
            category = if (oneOff) DEFAULT_EXPENSE_CATEGORIES.first() else value.category,
            fundingJson = funding,
            categoryChoice = null,
        ).toDraft(value.currency).copy(edited = true, homeCurrency = home)
    }
}

private val manualDraftAdapter = Moshi.Builder().build().adapter(ManualExpenseSheetDraft::class.java)
private val editorSaver = Saver<ManualDraftEditor, String>(
    save = { manualDraftAdapter.toJson(it.value) },
    restore = { ManualDraftEditor(requireNotNull(manualDraftAdapter.fromJson(it))) },
)

@Composable
internal fun rememberManualEditor(initial: () -> ManualExpenseSheetDraft) =
    rememberSaveable(saver = editorSaver) { ManualDraftEditor(initial()) }

@Composable
internal fun ManualDraftEditor.timeForm(): ExpenseTimeForm {
    val rule = rememberLedgerCalendar().rule
    val form = remember(value.clientRef, value.timeFormJson) {
        value.timeFormJson?.let { requireNotNull(readExpenseTimeForm(it)) }
            ?: ExpenseTimeForm.initial(value.expenseTime, null, rule, ZoneId.systemDefault())
    }
    androidx.compose.runtime.SideEffect {
        if (value.timeFormJson == null) value = value.copy(timeFormJson = form.toSavedJson(), expenseTime = form.resolve().instant.orEmpty())
    }
    return form
}

internal fun ManualExpenseSheetDraft.submission(home: CurrencyCode, timeForm: ExpenseTimeForm,
    invalidAmount: String, timeError: String?): Result<ExpenseDraft> = runCatching {
    val minor = requireNotNull(parseMinorAmount(amountText, currency)) { invalidAmount }
    require(timeError == null) { timeError.orEmpty() }
    val time = timeForm.resolve()
    ExpenseDraft(funding = readExpenseFunding(fundingJson, currency, minor), amountCents = null,
        originalCurrencyCode = currency, originalAmountMinor = minor, merchant = merchant.ifBlank { null },
        category = normalizeExpenseCategory(category), categoryChoice = categoryChoice, note = note,
        expenseTime = time.instant, timeInput = time.input, tags = null, valueScore = null, regretScore = null,
        ledgerHomeCurrency = home, clientRef = clientRef)
}
