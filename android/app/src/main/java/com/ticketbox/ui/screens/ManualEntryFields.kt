package com.ticketbox.ui.screens

import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.res.stringResource
import com.ticketbox.R
import com.ticketbox.ui.screens.expense.ExpenseCurrencyFieldOptions
import com.ticketbox.ui.screens.expense.ExpenseCurrencyFields
import com.ticketbox.ui.screens.expense.ExpenseEditTextField
import com.ticketbox.ui.screens.expense.ExpenseEditTextFieldState
import com.ticketbox.viewmodel.summary
import com.ticketbox.viewmodel.toSavedJson

@Composable
internal fun ManualAmountMerchantFields(editor: ManualDraftEditor, state: ManualExpenseSheetState, fieldsEnabled: Boolean) {
    val form = editor.value
    ExpenseCurrencyFields(
        currency = form.currency,
        onCurrencyChange = { editor.edit { copy(currency = it) } },
        amountText = form.amountText,
        onAmountChange = { editor.edit { copy(amountText = it) } },
        options = ExpenseCurrencyFieldOptions(
            enabled = fieldsEnabled,
            autoFocusAmount = state.continued,
            showFxHint = false,
            showSectionTitle = false,
            supportingText = stringResource(R.string.ledger_manual_amount_supporting_text),
        ),
    )
    ExpenseEditTextField(
        state = ExpenseEditTextFieldState(
            label = stringResource(R.string.ledger_manual_merchant_label),
            value = form.merchant,
            placeholder = stringResource(R.string.ledger_manual_merchant_placeholder),
            enabled = fieldsEnabled,
        ),
        onValueChange = { editor.edit { copy(merchant = it) } },
        modifier = Modifier.fillMaxWidth(),
    )
    ManualRecentMerchants(
        recentMerchants = state.recentMerchants,
        selectedMerchant = form.merchant,
        enabled = fieldsEnabled,
        onPick = editor::pickRecent,
    )
}

@Composable
internal fun ManualCategoryFields(editor: ManualDraftEditor, categories: List<String>, fieldsEnabled: Boolean) {
    val changeCategory: (String) -> Unit = { selected ->
        editor.edit { copy(category = selected, categoryChoice = if (categoryChoice == "one_off") "one_off" else "manual") }
    }
    ExpenseEditTextField(
        state = ExpenseEditTextFieldState(
            label = stringResource(R.string.ledger_manual_category_label),
            value = editor.value.category,
            enabled = fieldsEnabled,
        ),
        onValueChange = changeCategory,
        modifier = Modifier.fillMaxWidth(),
    )
    ManualCategoryChoices(
        categories = categories,
        selectedCategory = editor.value.category,
        enabled = fieldsEnabled,
        onCategoryChange = changeCategory,
    )
    Row(verticalAlignment = androidx.compose.ui.Alignment.CenterVertically) {
        Text(stringResource(R.string.category_single_use), modifier = Modifier.weight(1f))
        com.ticketbox.ui.components.AppSwitch(
            checked = editor.value.categoryChoice == "one_off",
            onCheckedChange = { editor.edit { copy(categoryChoice = if (it) "one_off" else "manual") } },
            enabled = fieldsEnabled,
            contentDescription = stringResource(R.string.category_single_use),
            modifier = Modifier.testTag("manual-category-single-use"),
        )
    }
}

@Composable
internal fun ManualNoteAndTime(editor: ManualDraftEditor, currentTime: com.ticketbox.viewmodel.ExpenseTimeForm, fieldsEnabled: Boolean) {
    ExpenseEditTextField(
        state = ExpenseEditTextFieldState(
            label = stringResource(R.string.ledger_manual_note_label),
            value = editor.value.note,
            enabled = fieldsEnabled,
            singleLine = false,
            minLines = 1,
        ),
        onValueChange = { editor.edit { copy(note = it) } },
        modifier = Modifier.fillMaxWidth(),
    )
    // Most entries are for now: the date stays one row until someone needs to change it.
    com.ticketbox.ui.screens.settings.SettingsDetailRow(
        title = stringResource(R.string.calendar_input_title),
        subtitle = currentTime.summary(),
        icon = R.drawable.ic_lucide_calendar_check,
        modifier = Modifier.testTag("manual-expense-time-section"),
    ) { com.ticketbox.ui.screens.expense.ExpenseTimeEditor(currentTime, { time ->
        editor.edit { copy(timeFormJson = time.toSavedJson(), expenseTime = time.resolve().instant.orEmpty()) }
    }, fieldsEnabled, showTitle = false) }
}
