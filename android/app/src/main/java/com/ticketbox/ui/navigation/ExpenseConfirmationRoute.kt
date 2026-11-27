package com.ticketbox.ui.navigation

import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import com.ticketbox.domain.model.ExpenseConfirmationReceipt
import com.ticketbox.ui.screens.expense.ExpenseConfirmationScreen
import com.ticketbox.viewmodel.ExpenseEditUiState
import com.ticketbox.viewmodel.ExpenseEditViewModel

@Composable
internal fun ExpenseEditViewModel.ExpenseEditorCompletion(state: ExpenseEditUiState, factory: MainScreenFactory,
    exit: ExpenseEditExitActions, related: ExpenseFactNavigation, financialDataRevision: Int): Boolean {
    LaunchedEffect(state.done, state.confirmationReceipt) {
        if (state.done && state.confirmationReceipt == null && consumeDone()) {
            exit.onCompleted(consumeDoneAdviceInputsChanged())
        }
    }
    state.confirmationReceipt?.let { receipt ->
        val next = nextPendingAction(factory, receipt.id, exit)
        ExpenseConfirmationRoute(receipt, factory, related, financialDataRevision, ReceiptActions(next) {
            consumeDone()
            exit.onCompleted(consumeDoneAdviceInputsChanged())
        })
    }
    return state.done || state.confirmationReceipt != null
}

@Composable
private fun ExpenseEditViewModel.nextPendingAction(factory: MainScreenFactory, confirmedId: Long,
    exit: ExpenseEditExitActions): (() -> Unit)? {
    val binding = fxBinding ?: return null
    val open = exit.onOpenNextPending ?: return null
    val repo = factory.repository
    val id by remember(binding, confirmedId) { repo.observeNextPendingId(binding, confirmedId) }.collectAsStateWithLifecycle(null)
    return receiptNextAction(confirmedId, id, canOpen = {
        repo.captureDeferredLedgerBinding() == binding && consumeDone()
    }) { target -> open(target, consumeDoneAdviceInputsChanged()) }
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
