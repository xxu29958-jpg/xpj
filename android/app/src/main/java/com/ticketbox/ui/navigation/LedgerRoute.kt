package com.ticketbox.ui.navigation

import android.content.ActivityNotFoundException
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.runtime.State
import com.ticketbox.data.repository.LedgerAccessContext
import com.ticketbox.data.repository.logicalBindingAdapter
import androidx.compose.runtime.Composable
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.remember
import androidx.compose.runtime.key
import androidx.compose.ui.platform.LocalContext
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import androidx.lifecycle.viewmodel.compose.viewModel
import androidx.navigation.NavHostController
import com.ticketbox.ui.screens.LedgerLaunchRequest
import com.ticketbox.ui.screens.LedgerScreen
import com.ticketbox.ui.screens.LedgerScreenActions
import com.ticketbox.viewmodel.LedgerExportOutcome
import com.ticketbox.viewmodel.LedgerViewModel
import com.ticketbox.viewmodel.LedgerDataQualityFilter
import com.ticketbox.ui.components.LocalAccountingDateReview

@Composable
internal fun LedgerRoute(
    navController: NavHostController,
    shellState: MainShellState,
    screenFactory: MainScreenFactory,
    initialDataQualityFilter: LedgerDataQualityFilter? = null,
    onBack: (() -> Unit)? = null,
) {
    val access by rememberLedgerAccess(screenFactory)
    val binding = access?.binding
    val ledgerFactory = remember(screenFactory, shellState, initialDataQualityFilter) {
        screenFactory.repositoryViewModelFactory(shellState::markFinancialDataChanged, initialDataQualityFilter)
    }
    val ledgerViewModel: LedgerViewModel = viewModel(key = "ledger-$binding", factory = ledgerFactory)
    // Narrow hook (218-B4 review P2-23): manual creates and category batch
    // edits invalidate the advice cache; tag-only batches preserve it.
    LaunchedEffect(ledgerViewModel) {
        ledgerViewModel.onAdviceInputsChanged = {
            screenFactory.budgetRepository.invalidateBudgetAdvice()
        }
    }
    val state by ledgerViewModel.uiState.collectAsStateWithLifecycle()
    val context = LocalContext.current

    SyncLedgerAfterExpenseEdit(shellState, ledgerViewModel)
    SyncLedgerVocabulary(shellState, ledgerViewModel)
    if (initialDataQualityFilter == null) ApplyPendingLedgerDrill(shellState, ledgerViewModel)

    val exportLauncher = rememberLauncherForActivityResult(
        contract = ActivityResultContracts.CreateDocument("text/csv"),
    ) { uri ->
        val exportFile = ledgerViewModel.uiState.value.exportFile
        if (uri == null) {
            ledgerViewModel.exportFinished(LedgerExportOutcome.Cancelled)
            return@rememberLauncherForActivityResult
        }
        if (exportFile == null) {
            ledgerViewModel.exportFinished(LedgerExportOutcome.Failed)
            return@rememberLauncherForActivityResult
        }
        writeCsvExport(context, uri, exportFile) { ok ->
            ledgerViewModel.exportFinished(if (ok) LedgerExportOutcome.Saved else LedgerExportOutcome.Failed)
        }
    }

    LaunchedEffect(state.exportFile) {
        val exportFile = state.exportFile ?: return@LaunchedEffect
        if (state.exportDestinationPending) return@LaunchedEffect
        ledgerViewModel.exportLaunchHandled()
        try {
            exportLauncher.launch(exportFile.fileName)
        } catch (_: ActivityNotFoundException) {
            ledgerViewModel.exportFinished(LedgerExportOutcome.Failed)
        }
    }

    key(binding) {
        val actions = ledgerScreenActions(ledgerViewModel, navController, shellState, onBack)
        val boundActions = actions.copy(onManualCreate = {
            if (binding != null && screenFactory.repository.captureDeferredLedgerBinding() == binding) ledgerViewModel.createManualExpense(it, binding)
        })
        binding?.let { ManualTemplateHost(it, screenFactory.repository::captureDeferredLedgerBinding, shellState.launchAction, state, boundActions) }
        LedgerScreen(
            state = state.copy(readOnly = state.readOnly || access?.canModify != true, sessionBindingKey = binding?.let(logicalBindingAdapter::toJson).orEmpty()),
            launchRequest = LedgerLaunchRequest(
                openManualEntryRequested = shellState.launchAction.pending is LaunchAction.OpenManualEntry,
                onManualEntryConsumed = { shellState.launchAction.consume(LaunchAction.OpenManualEntry) },
            ),
            actions = boundActions,
        )
    }
}

@Composable
internal fun AccountingDateReviewRoute(
    navController: NavHostController, shellState: MainShellState, screenFactory: MainScreenFactory, onBack: () -> Unit,
) {
    CompositionLocalProvider(LocalAccountingDateReview provides null) {
        LedgerRoute(navController, shellState, screenFactory, LedgerDataQualityFilter.MissingAccountingDate, onBack)
    }
}

private fun ledgerScreenActions(
    ledgerViewModel: LedgerViewModel,
    navController: NavHostController,
    shellState: MainShellState,
    onBack: (() -> Unit)?,
): LedgerScreenActions = LedgerScreenActions(
    onBack = onBack,
    onMonthChange = ledgerViewModel::setMonthFilter,
    onCategoryChange = ledgerViewModel::setCategoryFilter,
    onTagChange = ledgerViewModel::setTagFilter,
    onQueryChange = ledgerViewModel::setQuery,
    onClearFilters = ledgerViewModel::clearFilters,
    onSync = ledgerViewModel::sync,
    onExportCsv = ledgerViewModel::exportCsv,
    onOpenGlobalSearch = { shellState.openSecondaryPage(ProductSecondaryPage.GlobalSearch) },
    onOpenLibrary = {
        shellState.openSecondaryPage(ProductSecondaryPage.TransactionsLibrary)
    },
    onManualCreate = ledgerViewModel::createManualExpense,
    onPrepareManualCreate = ledgerViewModel::prepareManualEntry,
    onResolveLedgerCurrency = ledgerViewModel::resolveLedgerCurrency,
    onViewModeChange = ledgerViewModel::setViewMode,
    onEdit = { navController.openExpense(it.id) },
    onOpenManualSubmission = { navController.navigate(manualExpenseSubmissionRoute(it)) },
    onEnterSelection = ledgerViewModel::enterSelection,
    onExitSelection = ledgerViewModel::exitSelection,
    onToggleSelect = ledgerViewModel::toggleSelected,
    onSelectAllVisible = ledgerViewModel::selectAllVisible,
    onApplyBatchCategory = ledgerViewModel::applyBatchCategory,
    onApplyBatchTags = ledgerViewModel::applyBatchTags,
    onManualCreateSettled = ledgerViewModel::manualCreateSettled,
    onBatchSettled = ledgerViewModel::batchSettled,
)

@Composable
private fun SyncLedgerAfterExpenseEdit(
    shellState: MainShellState,
    ledgerViewModel: LedgerViewModel,
) {
    LaunchedEffect(shellState.expenseEditCompletionRevision) {
        if (shellState.expenseEditCompletionRevision > 0) {
            ledgerViewModel.sync()
        }
    }
}

@Composable
private fun SyncLedgerVocabulary(
    shellState: MainShellState,
    ledgerViewModel: LedgerViewModel,
) {
    LaunchedEffect(shellState.transactionVocabularyRevision) {
        if (shellState.transactionVocabularyRevision > 0) {
            ledgerViewModel.refreshVocabulary()
        }
    }
}

@Composable
private fun ApplyPendingLedgerDrill(
    shellState: MainShellState,
    ledgerViewModel: LedgerViewModel,
) {
    // 消费统计页的月份、分类与标签范围（取走即清，
    // tab 过场重组不会重复覆盖用户随后手改的筛选)。
    LaunchedEffect(shellState.ledgerDrill.pending) {
        when (val request = shellState.ledgerDrill.consume()) {
            is LedgerDrillRequest.Category ->
                ledgerViewModel.applyDrillFilter(month = request.month, category = request.category, tag = request.tag)
            is LedgerDrillRequest.DataQuality ->
                ledgerViewModel.applyDataQualityFilter(request.filter)
            null -> Unit
        }
    }
}

@Composable
private fun rememberLedgerAccess(screenFactory: MainScreenFactory): State<LedgerAccessContext?> {
    return remember(screenFactory) { screenFactory.repository.observeLedgerAccess() }.collectAsStateWithLifecycle(
        initialValue = screenFactory.repository.captureDeferredLedgerBinding()?.let {
            LedgerAccessContext(it, screenFactory.repository.canModifyLedger())
        },
    )
}
