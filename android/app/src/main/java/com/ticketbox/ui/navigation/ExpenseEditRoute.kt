package com.ticketbox.ui.navigation

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.ArrowBack
import androidx.compose.material.icons.filled.Refresh
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.res.stringResource
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import androidx.lifecycle.viewmodel.compose.viewModel
import com.ticketbox.R
import com.ticketbox.ui.asString
import com.ticketbox.ui.components.AppAction
import com.ticketbox.ui.components.AppActionRow
import com.ticketbox.ui.components.AppPageRole
import com.ticketbox.ui.components.AppSecondaryPageChrome
import com.ticketbox.ui.components.AppSecondaryScrollableColumn
import com.ticketbox.ui.components.SkeletonBlock
import com.ticketbox.ui.components.SkeletonScaffold
import com.ticketbox.ui.design.AppAlpha
import com.ticketbox.ui.design.AppSpacing
import com.ticketbox.ui.screens.ExpenseEditActionAvailability
import com.ticketbox.ui.screens.ExpenseEditItemizationActions
import com.ticketbox.ui.screens.ExpenseEditMediaActions
import com.ticketbox.ui.screens.ExpenseEditPrimaryActions
import com.ticketbox.ui.screens.ExpenseEditRelatedActions
import com.ticketbox.ui.screens.ExpenseEditScreen
import com.ticketbox.ui.screens.ExpenseEditScreenActions
import com.ticketbox.ui.screens.ExpenseEditScreenState
import com.ticketbox.ui.screens.ExpenseEditSplitEditingActions
import com.ticketbox.ui.screens.expense.ItemsEditorSheetActions
import com.ticketbox.ui.screens.expense.SplitsEditorSheetActions
import com.ticketbox.viewmodel.originalCommandAccepted
import com.ticketbox.viewmodel.canLeaveOriginalSelection
import com.ticketbox.viewmodel.reviewOriginalBaseline
import com.ticketbox.viewmodel.refreshFx
import com.ticketbox.viewmodel.editFunding
import com.ticketbox.viewmodel.reviewPendingFunding
import com.ticketbox.viewmodel.retryFx
import com.ticketbox.viewmodel.loadFxReview
import com.ticketbox.viewmodel.ExpenseEditUiState
import com.ticketbox.viewmodel.ExpenseEditViewModel
import com.ticketbox.viewmodel.acknowledgeItemsMismatch
import com.ticketbox.viewmodel.addItemRow
import com.ticketbox.viewmodel.closeItemsEditor
import com.ticketbox.viewmodel.closeSplitsEditor
import com.ticketbox.viewmodel.evenSplitAmounts
import com.ticketbox.viewmodel.expenseEditViewModelFactory
import com.ticketbox.viewmodel.openItemsEditor
import com.ticketbox.viewmodel.openSplitsEditor
import com.ticketbox.viewmodel.removeItemRow
import com.ticketbox.viewmodel.saveItems
import com.ticketbox.viewmodel.saveSplits
import com.ticketbox.viewmodel.updateItemDraft
import com.ticketbox.viewmodel.updateSplitAmount
import com.ticketbox.viewmodel.updateSplitIncluded

internal data class ExpenseEditExitActions(
    val onBack: () -> Unit,
    val onCompleted: (adviceInputsChanged: Boolean) -> Unit,
    val onOpenNextPending: ((Long, Boolean) -> Unit)? = null,
    val scopedBatchIds: List<Long> = emptyList(),
)

@Composable
internal fun ExpenseEditRoute(
    expenseId: Long,
    screenFactory: MainScreenFactory,
    exit: ExpenseEditExitActions,
    related: ExpenseFactNavigation,
    financialDataRevision: Int = 0,
) {
    val editViewModel: ExpenseEditViewModel = viewModel(
        key = "expense-edit-$expenseId",
        factory = expenseEditViewModelFactory(expenseId, screenFactory.repository, LocalNotificationTask.current?.binding),
    )
    val editState by editViewModel.uiState.collectAsStateWithLifecycle()
    val expense = editState.expense

    if (editViewModel.ExpenseEditorCompletion(editState, screenFactory, exit, related, financialDataRevision)) return

    if (expense == null) {
        ExpenseEditLoadingRoute(
            state = editState,
            onBack = exit.onBack,
            onRetry = editViewModel::retryLoadExpense,
        )
        return
    }

    if (expense.pendingSync) {
        ManualExpenseSubmissionRoute(expense.clientRef.orEmpty(), screenFactory, exit, related, financialDataRevision)
        return
    }

    // A1 责任分流：confirmed 账单的事实/更正是独立 Owner —— 旧编辑 VM 不再
    // 渲染 confirmed（save/reject/PUT affordance 物理失权），改交 Fact owner。
    // pending（及其它待整理状态）保持原编辑屏。
    if (expense.status == "confirmed") {
        ExpenseFactRoute(
            expenseId = expense.id,
            screenFactory = screenFactory,
            onExit = { adviceInputsChanged ->
                if (adviceInputsChanged) exit.onCompleted(true) else exit.onBack()
            },
            related = related,
            financialDataRevision = financialDataRevision,
        )
        return
    }

    val original = originalAttachmentViewModel(expenseId, screenFactory)
    val canLeave = { original?.canLeaveOriginalSelection() != false }
    androidx.activity.compose.BackHandler { if (!editState.saving && canLeave()) editViewModel.closeOrRetain(exit) }
    ExpenseEditScreen(
        originalContent = { ExpenseEditOriginalTask(expenseId, screenFactory, editViewModel, editState) },
        screenState = ExpenseEditScreenState(
            expense = expense,
            editState = editState,
            actionAvailability = ExpenseEditActionAvailability(
                allowConfirm = expense.status == "pending",
                // A1: confirmed 不再可达此屏（上方已分流），pending 之外的状态
                // （rejected 等）同样没有 reject 入口。
                allowReject = expense.status == "pending",
            ),
        ),
        actions = ExpenseEditScreenActions(
            primary = expenseEditPrimaryActions(editViewModel, exit, canLeave),
            media = expenseEditMediaActions(editViewModel),
            related = expenseEditRelatedActions(editViewModel).copy(
                onOpenDuplicateReference = { if (canLeave()) related.onOpenExpense(it) },
                onFundingChange = editViewModel::editFunding,
                onFundingReview = { editViewModel.reviewPendingFunding(screenFactory.fundsRepository) },
            ),
            itemization = expenseEditItemizationActions(editViewModel),
            splitEditing = expenseEditSplitEditingActions(editViewModel),
        ),
    )
}

@Composable
private fun ExpenseEditOriginalTask(id: Long, factory: MainScreenFactory, vm: ExpenseEditViewModel, state: ExpenseEditUiState) {
    OriginalAttachmentRoute(id, factory, vm::originalCommandAccepted)
    if (state.originalBaselineRequired) {
        Text(stringResource(R.string.original_edit_baseline))
        androidx.compose.material3.TextButton(onClick = vm::reviewOriginalBaseline,
            enabled = !state.expenseLoading) { Text(stringResource(R.string.original_edit_review)) }
    }
}

private fun expenseEditPrimaryActions(
    viewModel: ExpenseEditViewModel,
    exit: ExpenseEditExitActions,
    canLeave: () -> Boolean,
): ExpenseEditPrimaryActions = ExpenseEditPrimaryActions(
    onSave = { if (canLeave()) viewModel.save(it) },
    onRefreshFx = viewModel::refreshFx,
    onRetryFx = viewModel::retryFx,
    onLoadFxReview = viewModel::loadFxReview,
    onConfirm = { if (canLeave()) viewModel.confirm(it) },
    onReject = { if (canLeave()) viewModel.reject() },
    onDone = { if (canLeave()) viewModel.closeOrRetain(exit) },
)

private fun ExpenseEditViewModel.closeOrRetain(exit: ExpenseEditExitActions) {
    if (consumeDone()) exit.onCompleted(consumeDoneAdviceInputsChanged()) else exit.onBack()
}

private fun expenseEditMediaActions(viewModel: ExpenseEditViewModel): ExpenseEditMediaActions = ExpenseEditMediaActions(
    onRetryOcr = viewModel::retryOcr,
    onRecognizeText = viewModel::recognizeText,
    onOpenRecognizeText = viewModel::openRecognizeTextDialog,
    onDismissRecognizeText = viewModel::closeRecognizeTextDialog,
    onLoadFullImage = viewModel::loadFullImage,
)

private fun expenseEditRelatedActions(viewModel: ExpenseEditViewModel): ExpenseEditRelatedActions =
    ExpenseEditRelatedActions(
        onKeepDuplicate = viewModel::markNotDuplicate,
    )

private fun expenseEditItemizationActions(viewModel: ExpenseEditViewModel): ExpenseEditItemizationActions =
    ExpenseEditItemizationActions(
        onAcknowledgeItemsMismatch = viewModel::acknowledgeItemsMismatch,
        onEditItems = viewModel::openItemsEditor,
        editor = ItemsEditorSheetActions(
            onUpdate = viewModel::updateItemDraft,
            onAddRow = viewModel::addItemRow,
            onRemoveRow = viewModel::removeItemRow,
            onSave = viewModel::saveItems,
            onDismiss = viewModel::closeItemsEditor,
        ),
    )

private fun expenseEditSplitEditingActions(viewModel: ExpenseEditViewModel): ExpenseEditSplitEditingActions =
    ExpenseEditSplitEditingActions(
        onEditSplits = viewModel::openSplitsEditor,
        editor = SplitsEditorSheetActions(
            onToggleMember = viewModel::updateSplitIncluded,
            onUpdateAmount = viewModel::updateSplitAmount,
            onEvenSplit = viewModel::evenSplitAmounts,
            onSave = viewModel::saveSplits,
            onDismiss = viewModel::closeSplitsEditor,
        ),
    )

@Composable
private fun ExpenseEditLoadingRoute(
    state: ExpenseEditUiState,
    onBack: () -> Unit,
    onRetry: () -> Unit,
) {
    AppSecondaryScrollableColumn(
        chrome = AppSecondaryPageChrome(
            role = AppPageRole.Edit,
            title = stringResource(R.string.expense_edit_loading_header_title),
            subtitle = stringResource(R.string.expense_edit_loading_header_subtitle),
            backText = stringResource(R.string.expense_edit_loading_back_button),
            onBack = onBack,
            hasBottomBar = false,
            verticalArrangement = Arrangement.spacedBy(AppSpacing.compactGap),
        ),
    ) {
        if (state.expenseLoading) {
            ExpenseEditLoadingInline(
                title = stringResource(R.string.expense_edit_loading_state_title),
                body = stringResource(R.string.expense_edit_loading_state_body),
            )
        } else {
            ExpenseEditLoadFailedInline(
                title = stringResource(R.string.expense_edit_loading_empty_title),
                body = state.message?.asString() ?: stringResource(R.string.expense_edit_loading_empty_fallback),
                onBack = onBack,
                onRetry = onRetry,
            )
        }
    }
}

@Composable
private fun ExpenseEditLoadingInline(
    title: String,
    body: String,
) {
    Column(
        modifier = Modifier.fillMaxWidth(),
        verticalArrangement = Arrangement.spacedBy(AppSpacing.compactGap),
    ) {
        HorizontalDivider(color = MaterialTheme.colorScheme.outlineVariant.copy(alpha = AppAlpha.subtle))
        Text(text = title, style = MaterialTheme.typography.titleMedium)
        Text(
            text = body,
            color = MaterialTheme.colorScheme.onSurfaceVariant,
            style = MaterialTheme.typography.bodyMedium,
        )
        SkeletonScaffold(
            isLoading = true,
            skeleton = {
                Column(verticalArrangement = Arrangement.spacedBy(AppSpacing.smallGap)) {
                    SkeletonBlock(modifier = Modifier.fillMaxWidth(0.74f).height(AppSpacing.compactGap))
                    SkeletonBlock(modifier = Modifier.fillMaxWidth(0.46f).height(AppSpacing.compactGap))
                }
            },
            content = {},
        )
    }
}

@Composable
private fun ExpenseEditLoadFailedInline(
    title: String,
    body: String,
    onBack: () -> Unit,
    onRetry: () -> Unit,
) {
    Column(
        modifier = Modifier.fillMaxWidth(),
        verticalArrangement = Arrangement.spacedBy(AppSpacing.compactGap),
    ) {
        HorizontalDivider(color = MaterialTheme.colorScheme.outlineVariant.copy(alpha = AppAlpha.subtle))
        Text(text = title, style = MaterialTheme.typography.titleMedium)
        Text(
            text = body,
            color = MaterialTheme.colorScheme.onSurfaceVariant,
            style = MaterialTheme.typography.bodyMedium,
        )
        AppActionRow(
            primary = AppAction(
                text = stringResource(R.string.expense_edit_loading_reload_button),
                icon = Icons.Filled.Refresh,
                onClick = onRetry,
            ),
            secondary = AppAction(
                text = stringResource(R.string.expense_edit_loading_back_button),
                icon = Icons.AutoMirrored.Filled.ArrowBack,
                onClick = onBack,
            ),
            showDivider = false,
        )
    }
}
