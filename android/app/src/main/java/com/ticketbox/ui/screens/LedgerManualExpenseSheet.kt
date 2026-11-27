package com.ticketbox.ui.screens

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Check
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.res.stringResource
import com.ticketbox.R
import com.ticketbox.domain.model.CurrencyCode
import com.ticketbox.domain.model.DEFAULT_EXPENSE_CATEGORIES
import com.ticketbox.domain.model.ExpenseDraft
import com.ticketbox.domain.model.FinancialAccount
import com.ticketbox.domain.model.MessageTone
import com.ticketbox.domain.model.RecentMerchant
import com.ticketbox.presentation.parseMinorAmount
import com.ticketbox.ui.components.AppCompactChips
import com.ticketbox.ui.components.AppFilterChip
import com.ticketbox.ui.components.AppFilterChipOptions
import com.ticketbox.ui.components.AppSheetAction
import com.ticketbox.ui.components.AppSheetActionFeedback
import com.ticketbox.ui.components.AppSheetActionFeedbackState
import com.ticketbox.ui.components.AppSheetScaffold
import com.ticketbox.ui.design.AppSpacing

data class ManualExpenseSheetState(
    val categories: List<String>,
    val saving: Boolean,
    val recentMerchants: List<RecentMerchant> = emptyList(),
    val initialCurrency: CurrencyCode,
    val ledgerHomeCurrency: CurrencyCode = initialCurrency,
    val errorMessage: String? = null,
    val editable: Boolean = true,
    val continued: Boolean = false,
)

data class ManualExpenseSheetActions(
    val onCreate: (ExpenseDraft) -> Unit,
    val onDismiss: () -> Unit,
    val onCreateAndContinue: ((ExpenseDraft, String) -> Unit)? = null,
    val onDiscard: (() -> Unit)? = null,
)

data class ManualExpenseSheetInitials(
    val merchant: String = "",
    val category: String = DEFAULT_EXPENSE_CATEGORIES.first(),
    val note: String = "",
    val amountMinor: Long? = null,
    val amountText: String? = null,
    val expenseTime: String? = null,
    val timeFormJson: String? = null,
    val fundingJson: String = "[]",
    val categoryChoice: String? = null,
)

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun ManualExpenseSheet(
    state: ManualExpenseSheetState,
    actions: ManualExpenseSheetActions,
    initials: ManualExpenseSheetInitials = ManualExpenseSheetInitials(),
    onDraftChange: ((ManualExpenseSheetDraft) -> Unit)? = null,
) {
    val editor = rememberManualEditor { initials.toDraft(state.initialCurrency) }
    LaunchedEffect(editor.value) { onDraftChange?.invoke(editor.value) }
    ManualExpenseForm(state, actions, editor)
}

@Composable
internal fun ManualExpenseForm(state: ManualExpenseSheetState, actions: ManualExpenseSheetActions, editor: ManualDraftEditor) {
    val form = editor.value
    val time = editor.timeForm()
    var message by rememberSaveable { mutableStateOf<String?>(null) }
    var accounts by remember { mutableStateOf(emptyList<FinancialAccount>()) }
    val invalidAmount = stringResource(R.string.ledger_manual_amount_invalid)
    val timeError = time.resolve().error?.let { stringResource(it) }

    fun submit(continueEntry: Boolean) {
        if (!state.editable || state.saving) return
        val outcome = form.submission(state.ledgerHomeCurrency, time, invalidAmount, timeError)
        message = outcome.exceptionOrNull()?.message
        outcome.onSuccess { draft ->
            if (continueEntry) actions.onCreateAndContinue?.invoke(draft, form.nextFunding(accounts))
            else actions.onCreate(draft)
        }
    }

    val fieldsEnabled = state.editable && !state.saving
    Column(
        modifier = Modifier.fillMaxWidth(),
    ) {
        AppSheetScaffold(
            title = stringResource(R.string.ledger_manual_sheet_title),
            subtitle = stringResource(R.string.ledger_manual_sheet_subtitle),
            actions = {
                ManualExpenseActionSlot(
                    feedbackMessage = message ?: state.errorMessage,
                    saving = state.saving,
                    editable = state.editable,
                    actions = actions,
                    onSubmit = ::submit,
                )
            },
        ) {
            if (state.continued) Text(stringResource(R.string.journey_manual_saved))
            ManualAmountMerchantFields(editor, state, fieldsEnabled)
            ExpenseFundingFields(form.fundingJson, ExpenseFundingAmount(form.currency, parseMinorAmount(form.amountText, form.currency),
                onAccounts = { accounts = it }), fieldsEnabled) { editor.edit { copy(fundingJson = it) } }
            ManualCategoryFields(editor, state.categories, fieldsEnabled)
            ManualNoteAndTime(editor, time, fieldsEnabled)
            if (form.edited && actions.onDiscard != null) {
                androidx.compose.material3.TextButton(onClick = actions.onDiscard, enabled = fieldsEnabled) {
                    Text(stringResource(R.string.journey_manual_discard))
                }
            }
        }
    }
}

@Composable
private fun ManualExpenseActionSlot(
    feedbackMessage: String?,
    saving: Boolean,
    editable: Boolean,
    actions: ManualExpenseSheetActions,
    onSubmit: (Boolean) -> Unit,
) {
    AppSheetActionFeedback(
        state = AppSheetActionFeedbackState(
            statusMessage = feedbackMessage,
            statusTone = MessageTone.Danger,
        ),
        primary = AppSheetAction(
            text = if (saving) {
                stringResource(R.string.ledger_manual_saving_button)
            } else {
                stringResource(R.string.ledger_manual_save_button)
            },
            icon = Icons.Filled.Check,
            enabled = editable && !saving,
            onClick = { onSubmit(false) },
        ),
        secondary = actions.onCreateAndContinue?.let {
            AppSheetAction(stringResource(R.string.journey_manual_continue), enabled = editable && !saving, onClick = { onSubmit(true) })
        },
    )
    androidx.compose.material3.TextButton(onClick = actions.onDismiss, enabled = !saving, modifier = Modifier.fillMaxWidth()) {
        Text(stringResource(R.string.common_cancel))
    }
}

@Composable
internal fun ManualCategoryChoices(
    categories: List<String>,
    selectedCategory: String,
    enabled: Boolean = true,
    onCategoryChange: (String) -> Unit,
) {
    if (categories.isEmpty()) return
    AppCompactChips {
        FlowRow(
            modifier = Modifier.fillMaxWidth(),
            horizontalArrangement = Arrangement.spacedBy(AppSpacing.miniGap),
            verticalArrangement = Arrangement.spacedBy(AppSpacing.miniGap),
        ) {
            categories.forEach { item ->
                SelectableFilterChip(
                    selected = selectedCategory == item,
                    label = item,
                    enabled = enabled,
                    onClick = { onCategoryChange(item) },
                )
            }
        }
    }
}

/**
 * Quick-fill chips of the user's recently-used merchants on the manual-entry
 * sheet. One tap fills the merchant field and carries the category last paired
 * with it (see [recentLedgerMerchants]). Tapping is an explicit manual action,
 * so this is not an AI/OCR auto-fill of a blank field.
 */
@Composable
internal fun ManualRecentMerchants(
    recentMerchants: List<RecentMerchant>,
    selectedMerchant: String,
    enabled: Boolean = true,
    onPick: (RecentMerchant) -> Unit,
) {
    if (recentMerchants.isEmpty()) return
    Column(verticalArrangement = Arrangement.spacedBy(AppSpacing.miniGap)) {
        Text(
            text = stringResource(R.string.ledger_manual_recent_label),
            color = MaterialTheme.colorScheme.onSurfaceVariant,
            style = MaterialTheme.typography.labelMedium,
        )
        AppCompactChips {
            FlowRow(
                modifier = Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.spacedBy(AppSpacing.miniGap),
                verticalArrangement = Arrangement.spacedBy(AppSpacing.miniGap),
            ) {
                recentMerchants.forEach { recent ->
                    SelectableFilterChip(
                        selected = selectedMerchant == recent.merchant,
                        label = recent.merchant,
                        enabled = enabled,
                        onClick = { onPick(recent) },
                    )
                }
            }
        }
    }
}

@Composable
fun SelectableFilterChip(
    selected: Boolean,
    label: String,
    onClick: () -> Unit,
    enabled: Boolean = true,
) {
    AppFilterChip(
        selected = selected,
        onClick = onClick,
        label = label,
        options = AppFilterChipOptions(
            enabled = enabled,
            selectedContainerColor = MaterialTheme.colorScheme.primary.copy(alpha = 0.22f),
        ),
    )
}
