package com.ticketbox.viewmodel

import com.ticketbox.data.local.PendingMutationStatus
import com.ticketbox.data.repository.UploadBatchRequest
import com.ticketbox.domain.model.CurrencyCode
import com.ticketbox.domain.model.PendingEnrichmentOutcome
import com.ticketbox.domain.model.PendingEnrichmentTask
import com.ticketbox.ui.navigation.*
import com.ticketbox.ui.screens.*
import com.ticketbox.ui.screens.pending.PendingUploadSelectionUiState
import com.ticketbox.ui.screens.pending.captureReviewTarget
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.test.advanceUntilIdle
import java.time.ZoneOffset
import kotlin.test.*

@OptIn(ExperimentalCoroutinesApi::class)
internal class UserJourneyReductionTest : PendingViewModelReviewTestBase() {
    @Test fun j2PickerThroughBatchAdmissionNeedsFiveActionsAndOneBatchDecision() = review {
        val trace = JourneyTrace()
        val fake = FakeReviewActions()
        val vm = pendingViewModel(fake)
        advanceUntilIdle()
        val launch = LaunchActionState()
        val selection = LaunchAction.UploadSharedImages(LaunchIntentRequest.ShareImages(UPLOAD_TEST_BATCH, listOf("a", "b")))
        trace.act("open picker") { launch.post(LaunchAction.OpenImagePicker) }
        trace.act("choose images") { launch.consume(LaunchAction.OpenImagePicker); launch.post(selection) }
        trace.act("submit upload") { launch.retryUpload() }
        val binding = uploadTestBinding()
        assertTrue(launch.beginUpload(selection, binding))
        launch.finishUpload(selection, vm.acceptUploads(UploadBatchRequest(UPLOAD_TEST_BATCH, selection.selection.uris, binding, "UTC") { null }))
        assertNull(launch.pending)
        fake.pending = listOf(expense(1), expense(2), expense(3))
        fake.uploadIntents.publish(observedUpload(1, PendingMutationStatus.Done), observedUpload(2, PendingMutationStatus.Done))
        advanceUntilIdle()
        val target = assertNotNull(captureReviewTarget(vm.uiState.value, 0))
        assertTrue(target.bulk)
        val actions = pendingScreenChromeActions(vm, {}, PendingInboxNavigationActions({}, {}),
            PendingFilterRequestState(), PendingUploadSelectionUiState(0, false, {}, {}))
        trace.act("review batch") { actions.onDismissCompletedUpload(); target.open(actions) }
        trace.act("approve batch", decision = true) { vm.confirmReadyExpenses() }
        advanceUntilIdle()
        assertEquals(listOf(1L, 2L), fake.confirmedIds)
        trace.expect(actions = 5, decisions = 1, repeats = 0)
    }

    @Test fun j2FiveDetailReceiptsUseSixNavigationActionsWithFiveSeparateApprovals() {
        val trace = JourneyTrace()
        val pending = (1L..5L).toMutableList()
        var opened: Long? = null
        trace.act("open first") { opened = pending.first() }
        while (pending.isNotEmpty()) {
            val current = assertNotNull(opened)
            trace.act("confirm", decision = true) { assertEquals(current, pending.removeAt(0)) }
            val next = receiptNextAction(current, pending.firstOrNull(), { true }) { opened = it }
            if (next != null) trace.act("next", run = next) else trace.act("return") { opened = null }
        }
        assertNull(opened)
        trace.expect(actions = 11, decisions = 5, repeats = 0)
        assertEquals(6, trace.actions - trace.decisions)
    }

    @Test fun j3ThreeEntriesUseOnePreparationAndEightActionsWithoutRepeatInput() = review {
        val trace = JourneyTrace()
        val repo = FakeLedgerActions(listOf(expense(10, merchant = "茶馆", category = "餐饮")))
        val vm = LedgerViewModel(repo, CapabilityDebtActions())
        advanceUntilIdle()
        val session = LedgerManualEntrySession("owner/device/book")
        var preparations = 0
        trace.act("open manual sheet") { session.prepared(vm.prepareManualEntry().also { preparations++ }) }
        val editor = assertNotNull(session.editor)
        val refs = mutableSetOf<String>()
        for (amount in listOf("12", "15", "19")) {
            trace.act("amount") { editor.edit { copy(amountText = amount) } }
            if (editor.value.merchant.isEmpty()) trace.act("pick recent merchant", input = "merchant/category") {
                editor.pickRecent(vm.uiState.value.recentMerchants.single { it.merchant == "茶馆" })
            }
            val form = editor.value
            assertTrue(refs.add(form.clientRef))
            val time = ExpenseTimeForm.initial(form.expenseTime, null, null, ZoneOffset.UTC)
            trace.act("save", decision = true) {
                session.nextFunding = "[]".takeUnless { amount == "19" }
                vm.createManualExpense(form.submission(CurrencyCode.CNY, time, "invalid", null).getOrThrow())
            }
            advanceUntilIdle()
            assertTrue(session.accepted(assertNotNull(vm.uiState.value.manualCreateResult).clientRef))
            vm.manualCreateSettled()
        }
        assertNull(session.editor)
        assertEquals(3, repo.manualCreateCallCount)
        assertEquals(1, preparations)
        trace.expect(actions = 8, decisions = 3, repeats = 0)
    }

    @Test fun j4OnePasteAndOneExplicitConnectionDecision() {
        val trace = JourneyTrace()
        val form = PairingEntryForm(ServerUrlEntryConfig("", true))
        var bound: PairingQrLink? = null
        trace.act("paste", input = "connection") { form.paste("https://family.example.test 1234 5678") }
        assertNull(bound)
        assertTrue(form.complete)
        trace.act("bind", decision = true) { bound = PairingQrLink(form.serverUrl, form.pairingCode) }
        assertEquals(PairingQrLink("https://family.example.test", "12345678"), bound)
        trace.expect(actions = 2, decisions = 1, repeats = 0)
    }

    @Test fun j5ReentryRefreshResumesWithoutAnyRecoveryAction() = review {
        val trace = JourneyTrace()
        val fake = FakeReviewActions(listOf(expense(1)))
        fake.uploadIntents.publish(observedUpload(1, PendingMutationStatus.Done))
        fake.enrichmentTasks.responder = { Result.failure(IllegalStateException("offline")) }
        val vm = pendingViewModel(fake, enrichmentTaskReader = fake.enrichmentTasks)
        advanceUntilIdle()
        assertEquals(PendingEnrichmentFeedbackKind.Unavailable, vm.uiState.value.enrichment.feedback?.kind)
        fake.enrichmentTasks.responder = { Result.success(PendingEnrichmentTask("completed", PendingEnrichmentOutcome.Updated)) }
        vm.refresh()
        advanceUntilIdle()
        if (vm.uiState.value.enrichment.feedback?.kind == PendingEnrichmentFeedbackKind.Unavailable) {
            trace.act("retry observation") { vm.retryEnrichmentObservation() }
            advanceUntilIdle()
        }
        assertEquals(PendingEnrichmentFeedbackKind.Updated, vm.uiState.value.enrichment.feedback?.kind)
        assertEquals(listOf("task-1", "task-1"), fake.enrichmentTasks.fetchedTaskIds)
        trace.expect(actions = 0, decisions = 0, repeats = 0)
    }
}

private class JourneyTrace {
    val events = mutableListOf<String>()
    private val inputGroups = mutableListOf<String>()
    var decisions = 0
        private set
    val actions get() = events.size

    inline fun act(label: String, decision: Boolean = false, input: String? = null, run: () -> Unit) {
        run()
        events += label
        if (decision) decisions++
        if (input != null) inputGroups += input
    }

    fun expect(actions: Int, decisions: Int, repeats: Int) {
        assertEquals(actions, this.actions, events.toString())
        assertEquals(decisions, this.decisions, events.toString())
        assertEquals(repeats, inputGroups.size - inputGroups.distinct().size, events.toString())
    }
}
