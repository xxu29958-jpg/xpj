package com.ticketbox.ui.navigation

import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import com.ticketbox.data.repository.LogicalSessionBinding
import com.ticketbox.domain.model.ExpenseConfirmationReceipt
import com.ticketbox.ui.screens.expense.ExpenseConfirmationScreen
import com.ticketbox.viewmodel.ExpenseEditUiState
import com.ticketbox.viewmodel.ExpenseEditViewModel

@Composable
internal fun ExpenseEditViewModel.ExpenseEditorCompletion(state: ExpenseEditUiState, factory: MainScreenFactory,
    exit: ExpenseEditExitActions, related: ExpenseFactNavigation, financialDataRevision: Int): Boolean {
    LaunchedEffect(state.done, state.confirmationReceipt) {
        autoExitIfReceiptlessDone(state, exit)
    }
    state.confirmationReceipt?.let { receipt ->
        val actions = resolveCompletionReceiptActions(receipt, factory, exit)
        ExpenseConfirmationRoute(receipt, factory, related, financialDataRevision, actions)
    }
    return state.done || state.confirmationReceipt != null
}

internal fun ExpenseEditViewModel.autoExitIfReceiptlessDone(
    state: ExpenseEditUiState,
    exit: ExpenseEditExitActions,
): Boolean {
    if (state.done && state.confirmationReceipt == null && consumeDone()) {
        exit.onCompleted(consumeDoneAdviceInputsChanged())
        return true
    }
    return false
}

internal fun ExpenseEditViewModel.buildCompletionReceiptActions(
    receipt: ExpenseConfirmationReceipt,
    nextId: Long?,
    readCurrentBinding: () -> LogicalSessionBinding?,
    exit: ExpenseEditExitActions,
): ReceiptActions {
    val open = exit.onOpenNextPending
    val next = if (open == null) null else receiptNextAction(
        receipt.id,
        nextId,
        canOpen = {
            val currentBinding = readCurrentBinding()
            currentBinding != null && currentBinding == fxBinding && consumeDone()
        },
    ) { target -> open(target, consumeDoneAdviceInputsChanged()) }
    return ReceiptActions(next = next) {
        consumeDone()
        exit.onCompleted(consumeDoneAdviceInputsChanged())
    }
}

@Composable
private fun ExpenseEditViewModel.resolveCompletionReceiptActions(
    receipt: ExpenseConfirmationReceipt,
    factory: MainScreenFactory,
    exit: ExpenseEditExitActions,
): ReceiptActions {
    val binding = fxBinding
    val repo = factory.repository
    val batchIds = exit.scopedBatchIds
    val nextId = if (binding == null || exit.onOpenNextPending == null) null else {
        val observed by remember(binding, receipt.id, batchIds) {
            repo.observeNextPendingId(binding, receipt.id, batchIds)
        }.collectAsStateWithLifecycle(null)
        observed
    }
    return buildCompletionReceiptActions(receipt, nextId, repo::captureDeferredLedgerBinding, exit)
}

internal fun receiptNextAction(confirmedId: Long, nextId: Long?, canOpen: () -> Boolean, open: (Long) -> Unit): (() -> Unit)? {
    if (nextId == null || nextId == confirmedId) return null
    return { if (canOpen()) open(nextId) }
}

internal data class ReceiptActions(val next: (() -> Unit)?, val completed: () -> Unit)

/** The original result remains on its command; opening the bill reads the current fact owner. */
@Composable
internal fun ExpenseConfirmationRoute(
    receipt: ExpenseConfirmationReceipt,
    factory: MainScreenFactory,
    related: ExpenseFactNavigation,
    financialDataRevision: Int,
    actions: ReceiptActions,
) {
    var viewingFact by rememberSaveable(receipt.id, receipt.rowVersion) { mutableStateOf(false) }
    if (viewingFact) {
        ExpenseFactRoute(receipt.id, factory, { viewingFact = false }, related, financialDataRevision)
    } else {
        ExpenseConfirmationScreen(receipt, factory.ledgerRepository.currentLedgerName().orEmpty(),
            onOpenBill = { viewingFact = true }, onCompleted = actions.completed, onNextPending = actions.next)
    }
}
