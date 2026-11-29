package com.ticketbox.viewmodel

import com.ticketbox.ui.navigation.receiptNextAction
import com.ticketbox.ui.screens.pending.captureReviewTarget
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.test.advanceUntilIdle
import kotlin.test.*

@OptIn(ExperimentalCoroutinesApi::class)
internal class PendingJourneySnapshotTest : PendingViewModelReviewTestBase() {
    @Test fun sixthReadyReceiptAndNewRevisionCannotChangeTheApprovedSnapshot() = review {
        val ready = (1L..5L).map { expense(it).copy(rowVersion = 7) }
        val missing = expense(6, amountCents = null)
        val duplicate = expense(7, details = PendingExpenseDetails(duplicateStatus = "suspected"))
        val fake = FakeReviewActions(ready + missing + duplicate)
        val vm = pendingViewModel(fake)
        advanceUntilIdle()
        vm.openBulkConfirm()
        val frozen = assertIs<PendingSheet.BulkConfirm>(vm.uiState.value.activeSheet)
        assertEquals(ready, frozen.candidates)
        assertEquals(1, frozen.missingAmountSkipCount)
        assertEquals(1, frozen.duplicateSkipCount)
        fake.pending = ready.map { it.copy(rowVersion = 8) } + expense(6)
        vm.refresh()
        advanceUntilIdle()
        assertEquals(frozen, vm.uiState.value.activeSheet)
        vm.confirmReadyExpenses()
        advanceUntilIdle()
        assertEquals(ready, fake.admissions.map { it.second.expense })
    }

    @Test fun removedAndInFlightOriginalsAreExcludedAtAdmission() = review {
        val rows = (1L..4L).map { expense(it) }
        val fake = FakeReviewActions(rows)
        val vm = pendingViewModel(fake)
        advanceUntilIdle()
        vm.confirm(rows[0])
        advanceUntilIdle()
        vm.openBulkConfirm()
        assertEquals(rows.drop(1), assertIs<PendingSheet.BulkConfirm>(vm.uiState.value.activeSheet).candidates)
        vm.confirm(rows[1])
        advanceUntilIdle()
        fake.pending = rows - rows[2]
        vm.refresh()
        advanceUntilIdle()
        vm.confirmReadyExpenses()
        advanceUntilIdle()
        assertEquals(listOf(1L, 2L, 4L), fake.confirmedIds)
    }

    @Test fun captureTargetsOnlyItsOwnReadyReceiptsAndPreservesSingleDetailFallback() {
        val originals = listOf(2L, 3L).mapIndexed { index, id -> PendingUploadOriginalUi(index + 1, null, expenseId = id) }
        val state = PendingUiState(items = (1L..3L).map { expense(it) }, upload = PendingUploadUiState(originals = originals))
        assertEquals(listOf(2L, 3L), captureReviewTarget(state, 0)?.ids)
        assertEquals(listOf(2L), captureReviewTarget(state.copy(readOnly = true), 0)?.ids)
        assertEquals(listOf(3L), captureReviewTarget(state.copy(actionInProgressIds = setOf(2)), 0)?.ids)
        assertEquals(listOf(2L), captureReviewTarget(state.copy(items = emptyList()), 0)?.ids)
        assertNull(captureReviewTarget(state, 1))
        assertNull(captureReviewTarget(state.copy(uploadActionInProgress = true), 0))
        // R30-A2: Batch [10 ready, 20 missing amount] alongside out-of-batch 99 carries full batchIds=[10, 20]:
        val mixedOriginals = listOf(10L, 20L).mapIndexed { idx, id -> PendingUploadOriginalUi(idx + 1, null, expenseId = id) }
        val mixedState = PendingUiState(
            items = listOf(expense(99), expense(10), expense(20, amountCents = null)),
            upload = PendingUploadUiState(originals = mixedOriginals),
        )
        val singleBatchTarget = assertNotNull(captureReviewTarget(mixedState, 0))
        assertEquals(listOf(10L), singleBatchTarget.ids)
        assertEquals(listOf(10L, 20L), singleBatchTarget.batchIds)
        var capturedPair: Pair<Long, List<Long>>? = null
        singleBatchTarget.open(
            com.ticketbox.ui.screens.pending.PendingScreenChromeActions(
                onRefresh = {}, onUploadScreenshot = {}, onOpenRepaymentReview = {}, onOpenDataQuality = {},
                onRetryEnrichment = {}, onRetryCapacityUpload = {}, onDiscardCapacityUpload = {},
                uploadSelection = com.ticketbox.ui.screens.pending.PendingUploadSelectionUiState(0, false, {}, {}),
                onOpenUploadBatchExpense = { id, batch -> capturedPair = id to batch },
            ),
        )
        assertEquals(10L to listOf(10L, 20L), capturedPair)
    }

    @Test fun nextDetailActionRequiresAnotherReceiptAndTheCurrentBindingAtTap() {
        val opened = mutableListOf<Long>()
        assertNull(receiptNextAction(1, null, { true }, opened::add))
        assertNull(receiptNextAction(1, 1, { true }, opened::add))
        var current = true
        val next = assertNotNull(receiptNextAction(1, 3, { current }, opened::add))
        current = false
        next()
        assertTrue(opened.isEmpty())
        current = true
        next()
        assertEquals(listOf(3L), opened)
    }
}
