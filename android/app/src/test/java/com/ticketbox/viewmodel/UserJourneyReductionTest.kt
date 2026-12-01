package com.ticketbox.viewmodel

import com.squareup.moshi.Moshi
import com.ticketbox.data.local.PendingMutationStatus
import com.ticketbox.data.local.PendingMutationType
import com.ticketbox.data.repository.ExpenseCommandAcceptance
import com.ticketbox.data.repository.ExpenseFundingInput
import com.ticketbox.data.repository.FakeExpenseDao
import com.ticketbox.data.repository.UploadBatchRequest
import com.ticketbox.data.repository.confirmedExpenseDtoFixture
import com.ticketbox.data.repository.fundingInputAdapter
import com.ticketbox.data.repository.readExpenseFunding
import com.ticketbox.data.repository.toEntity
import com.ticketbox.domain.model.CurrencyCode
import com.ticketbox.domain.model.DEFAULT_EXPENSE_CATEGORIES
import com.ticketbox.domain.model.ExpenseDraft
import com.ticketbox.domain.model.FinancialAccount
import com.ticketbox.domain.model.PendingEnrichmentOutcome
import com.ticketbox.domain.model.PendingEnrichmentTask
import com.ticketbox.presentation.parseMinorAmount
import com.ticketbox.ui.navigation.*
import com.ticketbox.ui.screens.*
import com.ticketbox.ui.screens.pending.PendingUploadSelectionUiState
import com.ticketbox.ui.screens.pending.captureReviewTarget
import java.io.File
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.test.TestScope
import kotlinx.coroutines.test.advanceUntilIdle
import kotlin.test.*

@OptIn(ExperimentalCoroutinesApi::class)
internal class UserJourneyReductionTest : PendingViewModelReviewTestBase() {
    @Test fun j2PickerThroughBatchAdmissionNeedsFiveActionsAndOneBatchDecision() = review {
        val base = JourneyTrace()
        val baseFake = FakeReviewActions()
        val baseVm = pendingViewModel(baseFake); advanceUntilIdle()
        val baseLaunch = LaunchActionState()
        val sel = LaunchAction.UploadSharedImages(LaunchIntentRequest.ShareImages(UPLOAD_TEST_BATCH, listOf("a", "b")))
        base.act("open picker") { baseLaunch.post(LaunchAction.OpenImagePicker) }
        base.act("choose images") { baseLaunch.consume(LaunchAction.OpenImagePicker); baseLaunch.post(sel) }
        base.act("submit upload", blockingWait = true) {
            baseLaunch.retryUpload(); baseLaunch.beginUpload(sel, uploadTestBinding())
            baseLaunch.finishUpload(sel, baseVm.acceptUploads(UploadBatchRequest(UPLOAD_TEST_BATCH, sel.selection.uris, uploadTestBinding(), "UTC") { null }))
        }
        baseFake.pending = listOf(expense(1), expense(2), expense(3))
        baseFake.uploadIntents.publish(observedUpload(1, PendingMutationStatus.Done), observedUpload(2, PendingMutationStatus.Done))
        advanceUntilIdle()
        val baseActions = pendingScreenChromeActions(baseVm, {}, PendingInboxNavigationActions({}, {}),
            PendingFilterRequestState(), PendingUploadSelectionUiState(0, false, {}, {}))
        base.act("dismiss upload banner") { baseActions.onDismissCompletedUpload() }
        for (id in listOf(1L, 2L)) {
            val item = baseFake.pending.first { it.id == id }
            base.act("confirm ready row $id", decision = true, blockingWait = true) { baseVm.confirm(item); advanceUntilIdle() }
        }
        assertEquals(listOf(1L, 2L), baseFake.confirmedIds)
        base.expect(actions = 6, waits = 3, decisions = 2, repeats = 0)

        val cand = JourneyTrace()
        val fake = FakeReviewActions()
        val vm = pendingViewModel(fake); advanceUntilIdle()
        val launch = LaunchActionState()
        cand.act("open picker") { launch.post(LaunchAction.OpenImagePicker) }
        cand.act("choose images") { launch.consume(LaunchAction.OpenImagePicker); launch.post(sel) }
        cand.act("submit upload", blockingWait = true) {
            launch.retryUpload(); assertTrue(launch.beginUpload(sel, uploadTestBinding()))
            launch.finishUpload(sel, vm.acceptUploads(UploadBatchRequest(UPLOAD_TEST_BATCH, sel.selection.uris, uploadTestBinding(), "UTC") { null }))
        }
        fake.pending = listOf(expense(1), expense(2), expense(3))
        fake.uploadIntents.publish(observedUpload(1, PendingMutationStatus.Done), observedUpload(2, PendingMutationStatus.Done))
        advanceUntilIdle()
        val target = assertNotNull(captureReviewTarget(vm.uiState.value, 0))
        val actions = pendingScreenChromeActions(vm, {}, PendingInboxNavigationActions({}, {}),
            PendingFilterRequestState(), PendingUploadSelectionUiState(0, false, {}, {}))
        cand.act("review batch") { actions.onDismissCompletedUpload(); target.open(actions) }
        cand.act("approve batch", decision = true, blockingWait = true) { vm.confirmReadyExpenses(); advanceUntilIdle() }
        assertEquals(listOf(1L, 2L), fake.confirmedIds)
        cand.expect(actions = 5, waits = 2, decisions = 1, repeats = 0)
        JourneyTelemetryRecorder.record("J2_batch_upload_review", base, cand)
    }

    @Test fun j2FiveDetailReceiptsUseSixNavigationActionsWithFiveSeparateApprovals() = review {
        val base = runFiveDetailReviewTrace(chainedNext = false)
        base.expect(actions = 15, waits = 10, decisions = 5, repeats = 0)
        val cand = runFiveDetailReviewTrace(chainedNext = true)
        cand.expect(actions = 11, waits = 10, decisions = 5, repeats = 0)
        assertEquals(6, cand.actions - cand.decisions)
        verifyReceiptlessDoneAutoExitsWithoutUserClick()
        verifyStaleBindingCannotConsumeReceiptOrNavigateOnNextTap()
        JourneyTelemetryRecorder.record("J2_detail_5_receipts", base, cand)
    }

    @Test fun j3ThreeEntriesUseOnePreparationAndEightActionsWithoutRepeatInput() = review {
        val base = runManualThreeEntriesTrace(continuous = false, withFunding = false)
        base.expect(actions = 12, waits = 6, decisions = 3, repeats = 2)
        val cand = runManualThreeEntriesTrace(continuous = true, withFunding = false)
        cand.expect(actions = 8, waits = 4, decisions = 3, repeats = 0)
        JourneyTelemetryRecorder.record("J3_manual_3_same_merchant_no_funding", base, cand)
    }

    @Test fun j3SameMerchantAndAccountComparesBaselineAndOutboxPendingSyncTraces() = review {
        val base = runManualThreeEntriesTrace(continuous = false, withFunding = true)
        base.expect(actions = 18, waits = 6, decisions = 3, repeats = 4)
        val cand = runManualThreeEntriesTrace(continuous = true, withFunding = true)
        cand.expect(actions = 14, waits = 4, decisions = 3, repeats = 2)
        val onlineWallet = FinancialAccount("cash", "钱包", "book", 1, "cash", "CNY", "shared", null, null, 8, false, null, 0, "2026-01-01", "manual", null, true)
        val onlineFunding = fundingInputAdapter.toJson(listOf(ExpenseFundingInput("p1", "cash", 7, "钱包", "CNY", "CNY", "12", "12", false)))
        val carriedOnline = continuedSingleFundingJson(false, CurrencyCode.CNY, onlineFunding, listOf(onlineWallet))
        assertEquals(8L, fundingInputAdapter.fromJson(carriedOnline)?.single()?.accountVersion)
        JourneyTelemetryRecorder.record("J3_manual_3_same_merchant_with_outbox_funding", base, cand)
    }

    @Test fun j4OnePasteAndOneExplicitConnectionDecision() {
        val base = JourneyTrace()
        val baseForm = PairingEntryForm(ServerUrlEntryConfig("", true))
        base.act("enter server url", input = "server_url") { baseForm.changeUrl("https://family.example.test") }
        base.act("enter pairing code", input = "pairing_code") { baseForm.changeCode("12345678") }
        var baseBound: PairingQrLink? = null
        base.act("bind", decision = true, blockingWait = true) { baseBound = PairingQrLink(baseForm.serverUrl, baseForm.pairingCode) }
        assertEquals(PairingQrLink("https://family.example.test", "12345678"), baseBound)
        base.expect(actions = 3, waits = 1, decisions = 1, repeats = 0)

        val cand = JourneyTrace()
        val form = PairingEntryForm(ServerUrlEntryConfig("", true))
        var bound: PairingQrLink? = null
        cand.act("paste", input = "connection_handoff") { form.paste("https://family.example.test 1234 5678") }
        assertNull(bound)
        assertTrue(form.complete)
        cand.act("bind", decision = true, blockingWait = true) { bound = PairingQrLink(form.serverUrl, form.pairingCode) }
        assertEquals(PairingQrLink("https://family.example.test", "12345678"), bound)
        cand.expect(actions = 2, waits = 1, decisions = 1, repeats = 0)
        JourneyTelemetryRecorder.record("J4_pairing_paste_and_bind", base, cand)
    }

    @Test fun j5ReentryRefreshResumesWithoutAnyRecoveryAction() = review {
        val base = JourneyTrace()
        val baseFake = FakeReviewActions(listOf(expense(1)))
        baseFake.uploadIntents.publish(observedUpload(1, PendingMutationStatus.Done))
        baseFake.enrichmentTasks.responder = { Result.failure(IllegalStateException("offline")) }
        val baseVm = pendingViewModel(baseFake, enrichmentTaskReader = baseFake.enrichmentTasks); advanceUntilIdle()
        assertEquals(PendingEnrichmentFeedbackKind.Unavailable, baseVm.uiState.value.enrichment.feedback?.kind)
        baseFake.enrichmentTasks.responder = { Result.success(PendingEnrichmentTask("completed", PendingEnrichmentOutcome.Updated)) }
        base.act("manual retry observation", decision = true, blockingWait = true) {
            baseVm.retryEnrichmentObservation(); advanceUntilIdle()
        }
        assertEquals(PendingEnrichmentFeedbackKind.Updated, baseVm.uiState.value.enrichment.feedback?.kind)
        base.expect(actions = 1, waits = 1, decisions = 1, repeats = 0)

        val cand = JourneyTrace()
        val fake = FakeReviewActions(listOf(expense(1)))
        fake.uploadIntents.publish(observedUpload(1, PendingMutationStatus.Done))
        fake.enrichmentTasks.responder = { Result.failure(IllegalStateException("offline")) }
        val vm = pendingViewModel(fake, enrichmentTaskReader = fake.enrichmentTasks); advanceUntilIdle()
        assertEquals(PendingEnrichmentFeedbackKind.Unavailable, vm.uiState.value.enrichment.feedback?.kind)
        fake.enrichmentTasks.responder = { Result.success(PendingEnrichmentTask("completed", PendingEnrichmentOutcome.Updated)) }
        vm.refresh(); advanceUntilIdle()
        assertEquals(PendingEnrichmentFeedbackKind.Updated, vm.uiState.value.enrichment.feedback?.kind)
        assertEquals(listOf("task-1", "task-1"), fake.enrichmentTasks.fetchedTaskIds)
        cand.expect(actions = 0, waits = 0, decisions = 0, repeats = 0)
        JourneyTelemetryRecorder.record("J5_paused_enrichment_reentry_resume", base, cand)
    }

    private suspend fun TestScope.runFiveDetailReviewTrace(chainedNext: Boolean): JourneyTrace {
        val trace = JourneyTrace()
        val dao = FakeExpenseDao()
        val rowPkByServerId = (1L..5L).associateWith { id ->
            dao.insert(confirmedExpenseDtoFixture().copy(id = id, publicId = "p-$id", status = "pending", confirmedAt = null).toEntity("owner"))
        }
        val navBackStack = mutableListOf("pending")
        if (!chainedNext) {
            while (true) {
                val nextId = dao.getPending("owner").mapNotNull { it.serverId }.firstOrNull() ?: break
                lateinit var pair: Pair<ExpenseEditViewModel, FakeExpenseEditActions>
                trace.act("open $nextId", blockingWait = true) { navBackStack += "edit/$nextId"; pair = openDetailEditor(nextId) }
                trace.act("confirm $nextId", decision = true, blockingWait = true) { completeDetailConfirm(dao, rowPkByServerId, nextId, pair, withReceipt = true) }
                val receipt = assertNotNull(pair.first.uiState.value.confirmationReceipt)
                val exit = ExpenseEditExitActions(onBack = {}, onCompleted = { navBackStack.removeAt(navBackStack.lastIndex) })
                val receiptActions = pair.first.buildCompletionReceiptActions(
                    receipt = receipt, nextId = dao.observeNextPendingId("owner", nextId).first(),
                    readCurrentBinding = { pair.second.binding }, exit = exit,
                )
                assertNull(receiptActions.next)
                trace.act("return to list") { receiptActions.completed() }
            }
        } else {
            var currentId = 1L
            lateinit var pair: Pair<ExpenseEditViewModel, FakeExpenseEditActions>
            trace.act("open first", blockingWait = true) { navBackStack += "edit/$currentId"; pair = openDetailEditor(currentId) }
            while (true) {
                trace.act("confirm $currentId", decision = true, blockingWait = true) { completeDetailConfirm(dao, rowPkByServerId, currentId, pair, withReceipt = true) }
                val receipt = assertNotNull(pair.first.uiState.value.confirmationReceipt)
                val candidateNextId = dao.observeNextPendingId("owner", currentId).first()
                var nextOpenedId: Long? = null
                val exit = ExpenseEditExitActions(
                    onBack = {}, onCompleted = { navBackStack.removeAt(navBackStack.lastIndex) },
                    onOpenNextPending = { target, _ -> nextOpenedId = target },
                )
                val receiptActions = pair.first.buildCompletionReceiptActions(
                    receipt = receipt, nextId = candidateNextId,
                    readCurrentBinding = { pair.second.binding }, exit = exit,
                )
                if (receiptActions.next != null) {
                    trace.act("next", blockingWait = true) {
                        receiptActions.next.invoke(); currentId = assertNotNull(nextOpenedId); navBackStack[navBackStack.lastIndex] = "edit/$currentId"
                        pair = openDetailEditor(currentId)
                    }
                } else {
                    trace.act("return") { receiptActions.completed() }
                    break
                }
            }
        }
        assertEquals(listOf("pending"), navBackStack)
        assertTrue(dao.getPending("owner").isEmpty())
        assertEquals(5, dao.getConfirmed("owner").size)
        return trace
    }

    private suspend fun TestScope.runManualThreeEntriesTrace(continuous: Boolean, withFunding: Boolean): JourneyTrace {
        val trace = JourneyTrace()
        val wallet = FinancialAccount("cash", "钱包", "book", 1, "cash", "CNY", "shared", null, null, 7, false, null, 0, "2026-01-01", "manual", null, true)
        val repo = FakeLedgerActions(listOf(expense(10, merchant = "茶馆", category = "餐饮")), manualCreate = ManualCreateBehavior(pendingSync = true))
        val vm = LedgerViewModel(repo, CapabilityDebtActions()); advanceUntilIdle()
        var seed = ContinuedManualSeed()
        var homeCurrency: CurrencyCode? = null
        var preparations = 0
        if (continuous) trace.act("open manual sheet", blockingWait = true) { homeCurrency = vm.prepareManualEntry().also { preparations++ } }
        for (amount in listOf("12", "15", "19")) {
            if (!continuous) {
                seed = ContinuedManualSeed()
                trace.act("open manual sheet", blockingWait = true) { homeCurrency = vm.prepareManualEntry().also { preparations++ } }
            }
            val currency = seed.currency ?: assertNotNull(homeCurrency)
            var draftUi = ManualExpenseSheetDraft("", currency, seed.merchant, seed.category, "", "2026-11-28T04:00:00Z", fundingJson = seed.fundingJson)
            trace.act("amount") { draftUi = draftUi.copy(amountText = amount) }
            if (draftUi.merchant.isEmpty()) trace.act("pick recent merchant", input = "merchant/category") {
                val recent = vm.uiState.value.recentMerchants.single { it.merchant == "茶馆" }
                draftUi = draftUi.copy(merchant = recent.merchant, category = recent.category)
            }
            if (withFunding) {
                assertEquals("[]", draftUi.fundingJson)
                trace.act("open funding picker") {}
                trace.act("select wallet", input = "funding_wallet") {
                    val row = ExpenseFundingInput("part-$amount", wallet.publicId, wallet.rowVersion, wallet.name, "CNY", "CNY", amount, amount, false)
                    draftUi = draftUi.copy(fundingJson = fundingInputAdapter.toJson(listOf(row)))
                }
            }
            val outgoing = buildManualOutgoingDraft(draftUi, homeCurrency)
            trace.act("save", decision = true, blockingWait = true) { vm.createManualExpense(outgoing); advanceUntilIdle() }
            val receipt = assertNotNull(vm.uiState.value.manualCreateResult)
            assertTrue(receipt.pendingSync)
            if (continuous && amount != "19") {
                seed = nextContinuedManualSeed(seed.seq, receipt, draftUi, listOf(wallet.copy(rowVersion = 8)))
                if (withFunding) assertEquals("[]", seed.fundingJson)
            }
            vm.manualCreateSettled()
        }
        assertEquals(3, repo.manualCreateCallCount)
        assertEquals(if (continuous) 1 else 3, preparations)
        return trace
    }
}

private fun buildManualOutgoingDraft(draftUi: ManualExpenseSheetDraft, homeCurrency: CurrencyCode?): ExpenseDraft {
    val minor = assertNotNull(parseMinorAmount(draftUi.amountText, draftUi.currency))
    return ExpenseDraft(
        funding = readExpenseFunding(draftUi.fundingJson, draftUi.currency, minor),
        amountCents = null, originalCurrencyCode = draftUi.currency, originalAmountMinor = minor,
        merchant = draftUi.merchant.ifBlank { null }, category = draftUi.category, note = draftUi.note,
        expenseTime = draftUi.expenseTime, tags = null, valueScore = null, regretScore = null,
        ledgerHomeCurrency = homeCurrency,
    )
}

@OptIn(ExperimentalCoroutinesApi::class)
private suspend fun TestScope.openDetailEditor(id: Long): Pair<ExpenseEditViewModel, FakeExpenseEditActions> {
    val fake = FakeExpenseEditActions().apply {
        val target = baseExpense.copy(id = id, publicId = "p-$id", status = "pending")
        fetchExpenseResponder = { Result.success(target) }
        saveAndConfirmResponder = { _, exp, _ -> Result.success(ExpenseCommandAcceptance(exp, listOf(100L + id))) }
    }
    val vm = ExpenseEditViewModel(expenseId = id, repository = fake)
    advanceUntilIdle()
    assertEquals(id, vm.uiState.value.expense?.id)
    return vm to fake
}

@OptIn(ExperimentalCoroutinesApi::class)
private suspend fun TestScope.verifyReceiptlessDoneAutoExitsWithoutUserClick() {
    val dao = FakeExpenseDao()
    val pk = dao.insert(confirmedExpenseDtoFixture().copy(id = 99L, publicId = "p-99", status = "pending", confirmedAt = null).toEntity("owner"))
    val navBackStack = mutableListOf("pending", "edit/99")
    val pair = openDetailEditor(99L)
    completeDetailConfirm(dao, mapOf(99L to pk), 99L, pair, withReceipt = false)
    val vm = pair.first
    assertNull(vm.uiState.value.confirmationReceipt)
    val exit = ExpenseEditExitActions(onBack = {}, onCompleted = { navBackStack.removeAt(navBackStack.lastIndex) })
    assertTrue(vm.autoExitIfReceiptlessDone(vm.uiState.value, exit))
    assertEquals(listOf("pending"), navBackStack)
}

@OptIn(ExperimentalCoroutinesApi::class)
private suspend fun TestScope.verifyStaleBindingCannotConsumeReceiptOrNavigateOnNextTap() {
    val dao = FakeExpenseDao()
    val pk10 = dao.insert(confirmedExpenseDtoFixture().copy(id = 10L, publicId = "p-10", status = "pending", confirmedAt = null).toEntity("owner"))
    val pair = openDetailEditor(10L)
    completeDetailConfirm(dao, mapOf(10L to pk10), 10L, pair, withReceipt = true)
    val (vm, fake) = pair
    val receipt = assertNotNull(vm.uiState.value.confirmationReceipt)
    val opened = mutableListOf<Long>()
    var liveBinding = fake.binding
    val exit = ExpenseEditExitActions(onBack = {}, onCompleted = {}, onOpenNextPending = { target, _ -> opened += target })
    val actions = vm.buildCompletionReceiptActions(receipt, 20L, { liveBinding }, exit)
    val nextAction = assertNotNull(actions.next)
    liveBinding = fake.binding.copy(ledgerId = "switched_ledger")
    nextAction.invoke()
    assertTrue(opened.isEmpty())
    assertTrue(vm.uiState.value.done)
    assertNotNull(vm.uiState.value.confirmationReceipt)
    liveBinding = fake.binding
    nextAction.invoke()
    assertEquals(listOf(20L), opened)
    assertFalse(vm.uiState.value.done)
}

@OptIn(ExperimentalCoroutinesApi::class)
private suspend fun TestScope.completeDetailConfirm(
    dao: FakeExpenseDao, rowPkByServerId: Map<Long, Long>, id: Long, editorPair: Pair<ExpenseEditViewModel, FakeExpenseEditActions>, withReceipt: Boolean,
) {
    val (vm, fake) = editorPair
    val target = assertNotNull(vm.uiState.value.expense)
    vm.confirm(ExpenseDraft(amountCents = target.amountCents, merchant = target.merchant, category = target.category, note = null, expenseTime = null, tags = null, valueScore = null, regretScore = null))
    advanceUntilIdle()
    val currentEntity = dao.getPending("owner").single { it.serverId == id }
    dao.update(currentEntity.copy(id = rowPkByServerId.getValue(id), status = "confirmed"))
    val receipt = if (!withReceipt) null else com.ticketbox.domain.model.ExpenseConfirmationReceipt(
        id = id, publicId = target.publicId, rowVersion = target.rowVersion + 1, factRevision = 1L,
        status = "confirmed", amountCents = target.amountCents ?: 1000L, homeCurrency = "CNY",
        originalCurrencyCode = "CNY", originalAmountMinor = target.originalAmountMinor ?: 1000L,
        exchangeRateToCny = null, exchangeRateDate = null, exchangeRateSource = null,
        merchant = target.merchant, category = target.category, accountingTime = null,
        confirmedAt = "2026-11-28T04:00:00Z",
    )
    val doneCmd = observedExpenseCommand(100L + id, target, PendingMutationType.ConfirmExpense, PendingMutationStatus.Done, fake.binding, confirmationReceipt = receipt)
    fake.commands.value = fake.commands.value.copy(commands = listOf(doneCmd))
    advanceUntilIdle()
    assertTrue(vm.uiState.value.done)
}

private class JourneyTrace {
    private val startedNs = System.nanoTime()
    val events = mutableListOf<String>()
    private val inputGroups = mutableListOf<String>()
    var decisions = 0; private set
    var waits = 0; private set
    val actions get() = events.size
    val repeats get() = inputGroups.size - inputGroups.distinct().size
    var elapsedMs = 0.0; private set

    inline fun act(label: String, decision: Boolean = false, blockingWait: Boolean = false, input: String? = null, run: () -> Unit) {
        run()
        events += label
        if (decision) decisions++
        if (blockingWait) waits++
        if (input != null) inputGroups += input
    }

    fun expect(actions: Int, waits: Int, decisions: Int, repeats: Int) {
        elapsedMs = (System.nanoTime() - startedNs) / 1_000_000.0
        assertEquals(actions, this.actions, events.toString())
        assertEquals(waits, this.waits, events.toString())
        assertEquals(decisions, this.decisions, events.toString())
        assertEquals(repeats, this.repeats, events.toString())
    }

    fun toMap(): Map<String, Any> = mapOf(
        "operation_count" to actions,
        "blocking_waits" to waits,
        "jvm_elapsed_ms" to kotlin.math.round(elapsedMs * 100.0) / 100.0,
        "repeated_input_count" to repeats,
        "manual_decision_count" to decisions,
    )
}

private object JourneyTelemetryRecorder {
    private val journeys = linkedMapOf<String, Map<String, Any>>()
    private val adapter = Moshi.Builder().build().adapter(Map::class.java).indent("  ")

    @Synchronized
    fun record(name: String, baseline: JourneyTrace, candidate: JourneyTrace) {
        journeys[name] = mapOf("baseline" to baseline.toMap(), "candidate" to candidate.toMap())
        val outPath = System.getenv("JOURNEY_ANDROID_TELEMETRY_JSON")?.takeIf(String::isNotBlank) ?: return
        val payload = linkedMapOf<String, Any>(
            "subject_sha" to (System.getenv("JOURNEY_SUBJECT_SHA") ?: ""),
            "measurement_mode" to "android_jvm_same_rubric_trace",
            "journeys" to LinkedHashMap(journeys),
        )
        File(outPath).writeText(adapter.toJson(payload) + "\n", Charsets.UTF_8)
    }
}
