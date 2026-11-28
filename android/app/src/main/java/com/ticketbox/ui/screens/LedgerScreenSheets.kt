package com.ticketbox.ui.screens

import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.ModalBottomSheet
import androidx.compose.material3.SheetValue
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.material3.rememberModalBottomSheetState
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberUpdatedState
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.res.stringResource
import com.ticketbox.R
import com.ticketbox.domain.model.shiftLedgerMonth
import com.ticketbox.ui.asString
import com.ticketbox.ui.components.AppSheetScaffold
import com.ticketbox.ui.components.MonthPickerListState
import com.ticketbox.ui.components.MonthPickerSheet
import com.ticketbox.ui.components.displayMonthLabel
import com.ticketbox.ui.screens.ledger.LedgerBulkEditSheet
import com.ticketbox.ui.screens.ledger.LedgerBulkEditSheetActions
import com.ticketbox.ui.screens.ledger.LedgerBulkEditSheetState
import com.ticketbox.ui.screens.ledger.LedgerMonthStepper
import com.ticketbox.ui.screens.ledger.LedgerMonthStepperState
import com.ticketbox.ui.screens.ledger.LedgerToolsSheet
import com.ticketbox.ui.screens.ledger.LedgerToolsSheetActions
import com.ticketbox.ui.screens.ledger.LedgerToolsSheetState
import com.ticketbox.viewmodel.LedgerMonthsLoadState
import com.ticketbox.viewmodel.LedgerUiState
import kotlinx.coroutines.flow.first

@OptIn(ExperimentalMaterial3Api::class)
@Composable
internal fun LedgerSheets(
    state: LedgerUiState,
    chromeState: LedgerScreenChromeState,
    actions: LedgerScreenActions,
    canExport: Boolean,
) {
    LedgerMonthPickerHost(state = state, chromeState = chromeState, actions = actions)
    LedgerManualSheetHost(state = state, chromeState = chromeState, actions = actions)
    LedgerToolsSheetHost(
        state = state,
        chromeState = chromeState,
        actions = actions,
        canExport = canExport,
    )
    LedgerBulkEditHost(state = state, chromeState = chromeState, actions = actions)
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
private fun LedgerMonthPickerHost(
    state: LedgerUiState,
    chromeState: LedgerScreenChromeState,
    actions: LedgerScreenActions,
) {
    if (!chromeState.showMonthPicker) return
    ModalBottomSheet(onDismissRequest = { chromeState.showMonthPicker = false }) {
        LedgerMonthStepper(
            state = LedgerMonthStepperState(
                label = if (!state.monthReady) stringResource(R.string.financial_month_label)
                    else displayMonthLabel(state.monthFilter).takeIf { state.monthFilter.isNotBlank() }
                    ?: stringResource(R.string.ledger_inline_month_all),
                previousMonth = shiftLedgerMonth(state.monthFilter, -1L),
                nextMonth = shiftLedgerMonth(state.monthFilter, 1L),
            ),
            onMonthChange = actions.onMonthChange,
        )
        MonthPickerSheet(
            months = state.months,
            selectedMonth = state.monthFilter.takeIf { state.monthReady },
            description = stringResource(R.string.ledger_month_picker_description),
            listState = ledgerMonthPickerListState(state.monthsLoadState),
            onSelectMonth = { month ->
                actions.onMonthChange(month)
                chromeState.showMonthPicker = false
            },
        )
    }
}

internal fun ledgerMonthPickerListState(loadState: LedgerMonthsLoadState): MonthPickerListState = when (loadState) {
    LedgerMonthsLoadState.Unknown -> MonthPickerListState.Unknown
    LedgerMonthsLoadState.Loading -> MonthPickerListState.Loading
    LedgerMonthsLoadState.Loaded -> MonthPickerListState.Loaded
    LedgerMonthsLoadState.Failed -> MonthPickerListState.Failed
}

// The CSV export endpoint only scopes by month/category/tag — the data-quality
// filter is client-side, so exporting under it would silently dump the
// unfiltered scope. Disable the affordance instead of mis-scoping the file.
internal fun ledgerExportAvailable(state: LedgerUiState): Boolean =
    state.items.isNotEmpty() && !state.exporting && state.exportFile == null && state.dataQualityFilter == null

@OptIn(ExperimentalMaterial3Api::class)
@Composable
private fun LedgerManualSheetHost(
    state: LedgerUiState,
    chromeState: LedgerScreenChromeState,
    actions: LedgerScreenActions,
) {
    if (state.readOnly) {
        LaunchedEffect(Unit) { chromeState.showManualSheet = false }
        return
    }
    val binding = state.sessionBindingKey
    val session = rememberSaveable(binding, saver = LedgerManualEntrySession.saver(binding)) { LedgerManualEntrySession(binding) }
    val fundsRepository = LocalFundsRepository.current
    session.invalidateIfChanged(state.ledgerCurrency)
    LaunchedEffect(state.manualCreateResult) {
        val receipt = state.manualCreateResult ?: return@LaunchedEffect
        chromeState.lastManualCreation = receipt
        val draftBeforeAccept = session.editor?.value
        val resolvedFunding = if (session.continueRequested && !receipt.pendingSync && draftBeforeAccept != null && fundsRepository != null) {
            val access = fundsRepository.access().first()
            if (access != null) {
                fundsRepository.reads.accounts(access.binding).fold(
                    onSuccess = { read -> resolveContinuedFunding(true, receipt.pendingSync, draftBeforeAccept, read.value, read.fromCache) },
                    onFailure = { "[]" },
                )
            } else "[]"
        } else "[]"
        val matchedCurrent = session.accepted(receipt, resolvedFunding)
        if (matchedCurrent) chromeState.showManualSheet = session.continued
        if (matchedCurrent || receipt.clientRef != null) actions.onManualCreateSettled()
    }
    if (!chromeState.showManualSheet) return
    val dismiss = {
        if (state.manualCreateResult?.clientRef != session.editor?.value?.clientRef || state.manualCreateResult == null) {
            chromeState.showManualSheet = false
            actions.onManualCreateSettled()
        }
    }
    com.ticketbox.ui.components.AppBusyGuardedSheet(
        isSubmitting = state.creatingManual, onDismiss = dismiss, skipPartiallyExpanded = true,
    ) {
        PreparedManualExpenseSheet(state, actions, session, dismiss)
    }
}

@Composable
private fun PreparedManualExpenseSheet(state: LedgerUiState, actions: LedgerScreenActions,
    session: LedgerManualEntrySession, onDismiss: () -> Unit) {
    var loading by remember { mutableStateOf(true) }
    var attempt by remember { mutableIntStateOf(0) }
    val captured = session.currency
    LaunchedEffect(attempt, captured) {
        if (captured != null) session.prepared(captured)
        else {
            loading = true
            session.prepared(actions.onPrepareManualCreate())
            loading = false
        }
    }
    if (captured == null) {
        AppSheetScaffold(title = stringResource(R.string.ledger_manual_sheet_title)) {
            if (loading) {
                CircularProgressIndicator()
                Text(stringResource(R.string.ledger_manual_currency_loading))
            } else {
                Text(stringResource(R.string.currency_unconfirmed_write_blocked))
                TextButton(onClick = { attempt++ }) { Text(stringResource(R.string.common_retry)) }
            }
        }
    } else {
        val editor = session.editor ?: return
        androidx.compose.runtime.key(editor.value.clientRef) {
            ManualExpenseForm(
                state = ManualExpenseSheetState(categories = state.categories, saving = state.creatingManual,
                    recentMerchants = state.recentMerchants, initialCurrency = editor.value.currency,
                    ledgerHomeCurrency = editor.value.homeCurrency, continued = session.continued,
                    errorMessage = state.manualCreateError?.asString()),
                actions = ManualExpenseSheetActions(
                    onCreate = { actions.onManualCreate(session.beginSubmit(it, continueEntry = false)) },
                    onCreateAndContinue = { draft -> actions.onManualCreate(session.beginSubmit(draft, continueEntry = true)) },
                    onDiscard = { session.discard(); actions.onManualCreateSettled() },
                    onDismiss = onDismiss,
                ),
                editor = editor,
            )
        }
    }
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
private fun LedgerToolsSheetHost(
    state: LedgerUiState,
    chromeState: LedgerScreenChromeState,
    actions: LedgerScreenActions,
    canExport: Boolean,
) {
    if (!chromeState.showLedgerTools) return
    val sheetState = rememberModalBottomSheetState(skipPartiallyExpanded = true)
    ModalBottomSheet(onDismissRequest = { chromeState.showLedgerTools = false }, sheetState = sheetState) {
        val openSecondaryPage: (() -> Unit) -> Unit = { open ->
            chromeState.showLedgerTools = false
            open()
        }
        LedgerToolsSheet(
            state = LedgerToolsSheetState(
                ledger = state,
                canExport = canExport,
            ),
            actions = LedgerToolsSheetActions(
                onCategoryChange = actions.onCategoryChange,
                onTagChange = actions.onTagChange,
                onQueryChange = actions.onQueryChange,
                onClearFilters = actions.onClearFilters,
                onViewModeChange = actions.onViewModeChange,
                onSync = actions.onSync,
                onExportCsv = actions.onExportCsv,
                onOpenLibrary = { openSecondaryPage(actions.onOpenLibrary) },
                onDismiss = { chromeState.showLedgerTools = false },
            ),
        )
    }
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
private fun LedgerBulkEditHost(
    state: LedgerUiState,
    chromeState: LedgerScreenChromeState,
    actions: LedgerScreenActions,
) {
    if (!chromeState.showBulkEdit || !state.selectionMode) return
    val applying by rememberUpdatedState(state.applyingBatch)
    val sheetState = rememberModalBottomSheetState(
        skipPartiallyExpanded = true,
        confirmValueChange = { it != SheetValue.Hidden || !applying },
    )
    ModalBottomSheet(
        onDismissRequest = { if (!applying) chromeState.showBulkEdit = false },
        sheetState = sheetState,
    ) {
        LedgerBulkEditSheet(
            state = LedgerBulkEditSheetState(
                selectedCount = state.selectedCount,
                selectedHaveTags = state.selectedHaveTags,
                categories = state.categories,
                applying = state.applyingBatch,
                selectedExpenses = state.selectedExpenses,
                canModify = !state.readOnly,
                message = state.message.takeIf { state.messageTone == com.ticketbox.domain.model.MessageTone.Danger },
            ),
            actions = LedgerBulkEditSheetActions(
                // A1: reason 随动作贯通到 backend 原子批量更正（Codex 接缝：
                // LedgerScreenActions 的这两个字段类型随之变为 (String, String)）。
                onApplyCategory = { category, reason -> actions.onApplyBatchCategory(category, reason) },
                onApplyTags = { tags, reason -> actions.onApplyBatchTags(tags, reason) },
                onDismiss = { chromeState.showBulkEdit = false },
            ),
        )
    }
}
