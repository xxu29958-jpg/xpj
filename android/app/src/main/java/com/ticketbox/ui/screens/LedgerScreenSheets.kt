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
import androidx.compose.runtime.key
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberUpdatedState
import androidx.compose.runtime.saveable.listSaver
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.saveable.rememberSaveableStateHolder
import androidx.compose.runtime.setValue
import androidx.compose.ui.res.stringResource
import com.ticketbox.R
import com.ticketbox.data.repository.ExpenseFundingInput
import com.ticketbox.data.repository.fundingInputAdapter
import com.ticketbox.domain.model.CurrencyCode
import com.ticketbox.domain.model.DEFAULT_EXPENSE_CATEGORIES
import com.ticketbox.domain.model.Expense
import com.ticketbox.domain.model.FinancialAccount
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
import java.util.UUID
import kotlinx.coroutines.flow.firstOrNull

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

internal data class ContinuedManualSeed(
    val seq: Int = 0,
    val currency: CurrencyCode? = null,
    val merchant: String = "",
    val category: String = DEFAULT_EXPENSE_CATEGORIES.first(),
    val fundingJson: String = "[]",
)

private val ContinuedManualSeedSaver = listSaver<ContinuedManualSeed, String>(
    save = { listOf(it.seq.toString(), it.currency?.storageKey.orEmpty(), it.merchant, it.category, it.fundingJson) },
    restore = {
        ContinuedManualSeed(
            seq = it[0].toIntOrNull() ?: 0,
            currency = CurrencyCode.fromStorageKeyOrNull(it[1]),
            merchant = it[2],
            category = it[3].ifBlank { DEFAULT_EXPENSE_CATEGORIES.first() },
            fundingJson = it[4].ifBlank { "[]" },
        )
    },
)

internal fun nextContinuedManualSeed(
    previousSeq: Int,
    receipt: Expense,
    submitted: ManualExpenseSheetDraft?,
    accounts: List<FinancialAccount> = emptyList(),
): ContinuedManualSeed {
    val currency = submitted?.currency ?: receipt.originalCurrencyCode
    val merchant = submitted?.merchant ?: receipt.merchant.orEmpty()
    val nextCategory = if (submitted?.categoryChoice == "one_off") {
        DEFAULT_EXPENSE_CATEGORIES.first()
    } else {
        submitted?.category?.ifBlank { DEFAULT_EXPENSE_CATEGORIES.first() } ?: receipt.category
    }
    val nextFunding = continuedSingleFundingJson(receipt.pendingSync, currency, submitted?.fundingJson.orEmpty(), accounts)
    return ContinuedManualSeed(previousSeq + 1, currency, merchant, nextCategory, nextFunding)
}

internal fun continuedSingleFundingJson(
    pendingSync: Boolean,
    currency: CurrencyCode?,
    rawFundingJson: String,
    accounts: List<FinancialAccount>,
): String {
    if (pendingSync || currency == null) return "[]"
    val single = runCatching { fundingInputAdapter.fromJson(rawFundingJson) }.getOrNull()?.singleOrNull() ?: return "[]"
    val live = accounts.firstOrNull {
        it.publicId == single.accountId && !it.archived && it.creditKind != "one_off"
    } ?: return "[]"
    val carried = ExpenseFundingInput(
        UUID.randomUUID().toString(),
        live.publicId,
        live.rowVersion,
        live.name,
        live.currencyCode,
        currency.storageKey,
    )
    return fundingInputAdapter.toJson(listOf(carried))
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
private fun LedgerManualSheetHost(
    state: LedgerUiState,
    chromeState: LedgerScreenChromeState,
    actions: LedgerScreenActions,
) {
    if (!chromeState.showManualSheet || state.readOnly) return
    val dismissManualSheet = {
        chromeState.continueManualEntry = false
        chromeState.showManualSheet = false
        actions.onManualCreateSettled()
    }
    val sheetState = rememberModalBottomSheetState(skipPartiallyExpanded = true)
    val draftState = rememberSaveableStateHolder()
    ModalBottomSheet(onDismissRequest = dismissManualSheet, sheetState = sheetState) {
        draftState.SaveableStateProvider("manual-entry") {
            PreparedManualExpenseSheet(state, chromeState, actions, dismissManualSheet)
        }
    }
}

@Composable
private fun PreparedManualExpenseSheet(
    state: LedgerUiState,
    chromeState: LedgerScreenChromeState,
    actions: LedgerScreenActions,
    onDismiss: () -> Unit,
) {
    var currency by rememberSaveable { mutableStateOf<CurrencyCode?>(null) }
    var loading by remember { mutableStateOf(true) }
    var attempt by remember { mutableIntStateOf(0) }
    var seed by rememberSaveable(stateSaver = ContinuedManualSeedSaver) { mutableStateOf(ContinuedManualSeed()) }
    var latestDraft by remember { mutableStateOf<ManualExpenseSheetDraft?>(null) }
    var submittedDraft by remember { mutableStateOf<ManualExpenseSheetDraft?>(null) }
    val fundsRepo = LocalFundsRepository.current
    LaunchedEffect(attempt) {
        if (currency != null) { loading = false; return@LaunchedEffect }
        loading = true; currency = actions.onPrepareManualCreate(); loading = false
    }
    LaunchedEffect(state.manualCreateError) {
        if (state.manualCreateError != null) chromeState.continueManualEntry = false
    }
    LaunchedEffect(state.manualCreateResult, chromeState.continueManualEntry) {
        val created = state.manualCreateResult ?: return@LaunchedEffect
        if (!chromeState.continueManualEntry) return@LaunchedEffect
        val liveAccounts = fundsRepo?.access()?.firstOrNull()?.let { access ->
            fundsRepo.reads.accounts(access.binding).getOrNull()?.value
        }.orEmpty()
        seed = nextContinuedManualSeed(seed.seq, created, submittedDraft, liveAccounts)
        chromeState.continueManualEntry = false
        actions.onManualCreateSettled()
    }
    val captured = currency
    if (captured == null) {
        AppSheetScaffold(title = stringResource(R.string.ledger_manual_sheet_title)) {
            if (loading) { CircularProgressIndicator(); Text(stringResource(R.string.ledger_manual_currency_loading)) }
            else {
                Text(stringResource(R.string.currency_unconfirmed_write_blocked))
                TextButton(onClick = { attempt++ }) { Text(stringResource(R.string.common_retry)) }
            }
        }
    } else key(seed.seq) {
        ManualExpenseSheet(
            state = ManualExpenseSheetState(
                categories = state.categories,
                saving = state.creatingManual || state.manualCreateResult != null,
                recentMerchants = state.recentMerchants,
                initialCurrency = seed.currency ?: captured,
                ledgerHomeCurrency = captured,
                errorMessage = state.manualCreateError?.asString(),
                continued = seed.seq > 0,
            ),
            actions = ManualExpenseSheetActions(
                onCreate = { chromeState.continueManualEntry = false; actions.onManualCreate(it) },
                onDismiss = onDismiss,
                onCreateAndContinue = {
                    submittedDraft = latestDraft
                    chromeState.continueManualEntry = true
                    actions.onManualCreate(it)
                },
            ),
            initials = ManualExpenseSheetInitials(merchant = seed.merchant, category = seed.category, fundingJson = seed.fundingJson),
            onDraftChange = { latestDraft = it },
        )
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
                onApplyCategory = { category, reason -> actions.onApplyBatchCategory(category, reason) },
                onApplyTags = { tags, reason -> actions.onApplyBatchTags(tags, reason) },
                onDismiss = { chromeState.showBulkEdit = false },
            ),
        )
    }
}
