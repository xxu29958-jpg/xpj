package com.ticketbox.data.repository

import com.ticketbox.data.local.PendingMutationStatus
import com.ticketbox.data.local.PendingMutationType
import com.ticketbox.data.remote.ApiService
import com.ticketbox.data.remote.dto.ConfirmedExpenseStreamItemDto
import com.ticketbox.data.remote.dto.ConfirmedStreamEntryKindDto
import com.ticketbox.data.remote.dto.ExpenseDto
import com.ticketbox.data.remote.dto.ExpenseLineageStatusDto
import com.ticketbox.data.remote.dto.ExpenseManualCreateRequestDto
import com.ticketbox.data.remote.dto.ExpenseUpdateRequest
import com.ticketbox.data.remote.dto.PaginatedExpensesDto
import com.ticketbox.domain.model.CurrencyCode
import com.ticketbox.domain.model.DEFAULT_EXPENSE_CATEGORIES
import com.ticketbox.domain.model.ExpenseSourceValues
import com.ticketbox.domain.model.RecentMerchant
import com.ticketbox.ui.screens.ManualExpenseSheetInitials
import com.ticketbox.ui.screens.ManualDraftEditor
import com.ticketbox.ui.screens.toDraft
import com.ticketbox.viewmodel.LedgerViewModel
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.flow.emptyFlow
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.test.StandardTestDispatcher
import kotlinx.coroutines.test.TestScope
import kotlinx.coroutines.test.advanceUntilIdle
import kotlinx.coroutines.test.resetMain
import kotlinx.coroutines.test.runTest
import kotlinx.coroutines.test.setMain
import java.io.IOException
import java.lang.reflect.Proxy
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertFalse
import kotlin.test.assertNotNull
import kotlin.test.assertNull
import kotlin.test.assertTrue

/**
 * issue #65 slice 4: offline-aware manual create end-to-end at the repository
 * layer. Every create appears immediately as a pending local row before transport;
 * a create-response-loss lets a later edit address the row
 * via ``local:{client_ref}``, and a synced create replaces the temp local
 * identity with the server identity.
 */
internal class ExpenseManualCreateOfflineTest : ExpensePendingRepositoryOutboxTestBase() {

    private val activeLedger = "family"

    private class ManualCreateApi(
        private val dto: ExpenseDto? = null,
        private val failure: Throwable? = null,
        // A direct PATCH that WOULD succeed if attempted — so a test can prove the
        // FIFO guard diverted to the queue (updateExpenseCalls stays 0) rather than
        // relying on a thrown exception to fall through to the offline branch.
        private val updateDto: ExpenseDto? = null,
    ) : ApiService by FakeApiService(events = mutableListOf(), confirmedFailuresRemaining = 0) {
        var lastRequest: ExpenseManualCreateRequestDto? = null
            private set
        var updateExpenseCalls = 0
            private set
        var fetchedExpense: ExpenseDto? = null
        var fetchExpenseFailure: Throwable? = null
        var streamDtos: List<ConfirmedExpenseStreamItemDto>? = null

        override suspend fun confirmedExpenses(query: Map<String, String>): PaginatedExpensesDto {
            val custom = streamDtos ?: return FakeApiService(mutableListOf(), 0).confirmedExpenses(query)
            return PaginatedExpensesDto(items = custom, page = 1, pageSize = 200, total = custom.size)
        }

        override suspend fun expense(id: Long): ExpenseDto {
            fetchExpenseFailure?.let { throw it }
            return requireNotNull(fetchedExpense) { "ManualCreateApi.expense($id) not configured" }
        }

        override suspend fun createManualExpense(request: ExpenseManualCreateRequestDto): ExpenseDto {
            lastRequest = request
            failure?.let { throw it }
            return requireNotNull(dto) { "ManualCreateApi needs a dto or a failure" }
        }

        override suspend fun updateExpense(
            id: String,
            request: ExpenseUpdateRequest,
            idempotencyKey: String?,
        ): ExpenseDto {
            updateExpenseCalls++
            return requireNotNull(updateDto) { "ManualCreateApi.updateExpense not configured" }
        }
    }

    private fun confirmedDto(id: Long = 42L, rowVersion: Long = 1L): ExpenseDto =
        successExpenseDto().copy(originalAmountMinor = 12345, source = "手动记账", id = id, status = "confirmed", rowVersion = rowVersion, publicId = "server-pub-$id")

    private fun outbox(dao: FakePendingMutationDao): OutboxRepository =
        testOutboxRepository(
            dao = dao,
            bindingProvider = { testOutboxBinding(ledgerId = activeLedger) },
        )

    private fun createRepo(api: ApiService, dao: FakeExpenseDao, outbox: OutboxRepository): ExpenseRepository =
        ExpenseRepository(
            expenseDao = dao,
            binding = testServerSessionBinding(
                apiClient = TestApiServiceFactory(api),
                settingsStore = seededSettingsStore(),
                tokenStore = ledgerSessionFixture(activeLedger, "家庭账本"),
            ),
            deviceNameProvider = { "Android Test" },
            offlineMutations = ExpenseOfflineMutationWiring(
                outbox = outbox,
                expenseStateTokenAdapter = com.ticketbox.OutboxAdapterGraph().expenseStateTokenAdapter,
                recognizeTextAdapter = com.ticketbox.OutboxAdapterGraph().recognizeTextAdapter,
                patchExpenseAdapter = moshi().adapter(ExpenseUpdateRequest::class.java),
                manualCreateAdapter = moshi().adapter(ExpenseManualCreateRequestDto::class.java),
            recurringPaymentCreateAdapter = com.ticketbox.OutboxAdapterGraph().recurringPaymentCreateAdapter,
            correctionAdapter = com.ticketbox.OutboxAdapterGraph().correctionAdapter,
            billSplitReceiptAdapter = com.ticketbox.OutboxAdapterGraph().billSplitReceiptAdapter,
        billSplitAcceptAdapter = com.ticketbox.OutboxAdapterGraph().billSplitAcceptAdapter,
        billSplitAcceptedAdapter = com.ticketbox.OutboxAdapterGraph().billSplitAcceptedAdapter,
            billSplitCreateAdapter = com.ticketbox.OutboxAdapterGraph().billSplitCreateAdapter,
            legacyCorrectionAdapter = com.ticketbox.OutboxAdapterGraph().legacyCorrectionAdapter,
        ),
        )

    @Test
    fun `exact-binding create reuses the original outbox row for the same clientRef`() = runTest {
        val dao = FakeExpenseDao()
        val pendingDao = FakePendingMutationDao()
        val outbox = outbox(pendingDao)
        val repo = createRepo(ManualCreateApi(failure = IOException("airplane mode")), dao, outbox)
        val binding = requireNotNull(repo.captureDeferredLedgerBinding())
        val ref = "period-payment-ref"

        repo.manualCreation.create(draft.copy(categoryChoice = "one_off"), binding, ref).getOrThrow()
        repo.manualCreation.create(draft.copy(merchant = "第二次不应入队", categoryChoice = "manual"), binding, ref).getOrThrow()

        assertEquals(1, pendingDao.rows.size)
        val original = pendingDao.rows.values.single()
        assertEquals("expense:local:$ref", original.targetId)
        assertEquals(PendingMutationType.CreateExpense.wireValue, original.type)
        val seen = repo.manualCreation.observe(binding, ref).first()
        assertNotNull(seen)
        assertEquals(ref, seen.request?.clientRef)
        assertEquals("one_off", seen.request?.categoryChoice)
        assertNull(seen.acceptedExpenseId)
    }

    @Test
    fun repeatedLedgerDraftReadsItsOriginalAdmissionAndNextDraftCreatesAnotherRow() = runTest {
        val pending = FakePendingMutationDao()
        val dao = FakeExpenseDao()
        val api = ManualCreateApi()
        val repo = createRepo(api, dao, outbox(pending))
        val original = draft.copy(clientRef = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa")
        val first = repo.createManualExpense(original).getOrThrow()
        val retry = repo.createManualExpense(original.copy(merchant = "later edit")).getOrThrow()
        val next = repo.createManualExpense(original.copy(clientRef = "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb")).getOrThrow()
        assertEquals(first, retry)
        assertTrue(first.id != next.id)
        assertEquals(setOf(first.clientRef, next.clientRef), dao.getConfirmed(activeLedger).map { it.clientRef }.toSet())
        assertEquals(2, pending.rows.size)
        val publication = ExpenseReceiptPublication(dao) {}
        publication.applyServerIdentity(activeLedger, requireNotNull(first.clientRef), confirmedDto(id = 71L, rowVersion = 1L))
        val firstOutboxId = pending.rows.values.single { it.targetId == "expense:local:${first.clientRef}" }.id
        pending.markDone(firstOutboxId, "done", "2026-09-16T00:00:00Z", null, expenseAcceptanceReceiptJson(71L))
        val correctedDto = confirmedDto(id = 71L, rowVersion = 2L).copy(amountCents = 3400L, originalAmountMinor = 3400L)
        assertTrue(publication.publishSnapshot(activeLedger, correctedDto))
        assertCorrectedRetryReceipt(repo.createManualExpense(original).getOrThrow(), first.clientRef, pending)
        dao.applyConfirmedStreamSyncForLedger(
            activeLedger,
            listOf(correctedDto.toEntity(activeLedger)),
            emptyList(),
            replaceCache = true,
            pruneScope = com.ticketbox.data.local.ConfirmedStreamPruneScope(null, null),
        )
        assertCorrectedRetryReceipt(repo.createManualExpense(original).getOrThrow(), first.clientRef, pending)
        dao.clearForLedger(activeLedger)
        api.fetchedExpense = correctedDto
        assertCorrectedRetryReceipt(repo.createManualExpense(original).getOrThrow(), first.clientRef, pending)
        dao.clearForLedger(activeLedger)
        api.fetchExpenseFailure = IOException("offline after cache clear")
        val offlineRetry = repo.createManualExpense(original)
        assertTrue(offlineRetry.isFailure)
        assertTrue(offlineRetry.exceptionOrNull()?.message?.contains("原提交已受理") == true)
        assertEquals(2, pending.rows.size)
        assertUnacceptedClearedCacheRetries(repo, original, pending)
    }

    @Test
    fun `offline create writes a pending local row and queues CreateExpense`() = runTest {
        val dao = FakeExpenseDao()
        val pendingDao = FakePendingMutationDao()
        val outbox = outbox(pendingDao)
        val api = ManualCreateApi(failure = IOException("airplane mode"))
        val repo = createRepo(api, dao, outbox)

        val expense = repo.createManualExpense(draft).getOrThrow()

        // Optimistic projection surfaced to the UI immediately.
        assertTrue(expense.pendingSync, "an offline create must be pendingSync")
        assertTrue(expense.id < 0, "a not-yet-synced row carries a negative local id: ${expense.id}")
        assertNotNull(expense.clientRef, "the optimistic expense must carry its client_ref")

        // The local row is cached as a confirmed manual entry (shows in the ledger list).
        val cached = dao.getConfirmed(activeLedger).single()
        assertNull(cached.serverId, "no server id until the CreateExpense row syncs")
        assertEquals(expense.clientRef, cached.clientRef)
        assertEquals(ExpenseSourceValues.MANUAL_ENTRY, cached.source)

        // Exactly one CreateExpense outbox row, addressed by the local ref, no prior version.
        val row = pendingDao.rows.values.single()
        assertEquals(PendingMutationType.CreateExpense.wireValue, row.type)
        assertEquals("expense:local:${expense.clientRef}", row.targetId)
        assertEquals(0L, row.expectedRowVersion)
        assertEquals(PendingMutationStatus.Pending.wireValue, row.status)
        assertTrue("\"client_ref\"" in row.payload, "payload must carry client_ref: ${row.payload}")
        val original = requireNotNull(moshi().adapter(ExpenseManualCreateRequestDto::class.java).fromJson(row.payload))
        assertEquals("CNY", original.homeCurrencyCode)
        assertNull(original.categoryChoice, "A legacy or untouched category is not an explicit preference")
        assertEquals("CNY", original.originalCurrency)
        assertEquals("123.45", original.originalAmount)
        assertEquals("CNY", cached.homeCurrencyCode)
        assertNull(row.idempotencyKey, "create idempotency is the body client_ref, not a header key")
    }

    @Test
    fun `a pending offline create is loadable from the local cache by its negative id`() = runTest {
        // issue #65 slice 5: the editable-pending path — the edit VM loads a
        // not-yet-synced row from the local cache (the server can't resolve its
        // negative id).
        val dao = FakeExpenseDao()
        val pendingDao = FakePendingMutationDao()
        val outbox = outbox(pendingDao)
        val repo = createRepo(ManualCreateApi(failure = IOException("airplane mode")), dao, outbox)
        val pending = repo.createManualExpense(draft).getOrThrow()

        val loaded = repo.fetchExpenseFromLocalCache(pending.id).getOrThrow()
        assertEquals(pending.id, loaded.id)
        assertEquals(pending.clientRef, loaded.clientRef)
        assertTrue(loaded.pendingSync, "the cached row is still pending")

        // A non-existent local id (cache cleared) surfaces a failure.
        assertTrue(repo.fetchExpenseFromLocalCache(-99999L).isFailure)
    }

    @Test
    fun `fetchExpenseFromLocalCache still finds the row after it synced (nav-vs-sync race)`() = runTest {
        // issue #65 slice 5 review (F2): if the CreateExpense outbox drains in the
        // window between the list tap and the edit load, the row keeps its Room PK
        // but gains a server id. Matching by Room PK (not serverId == null) means
        // the edit screen still loads it — now as the synced, positive-id row.
        val dao = FakeExpenseDao()
        val outbox = outbox(FakePendingMutationDao())
        val repo = createRepo(ManualCreateApi(), dao, outbox)
        // The row was created locally (Room PK) and has since synced (serverId set).
        val roomPk = dao.insert(
            draft.toLocalCreateEntity(activeLedger, "ref-x").copy(serverId = 77L, publicId = "server-pub-77"),
        )

        val loaded = repo.fetchExpenseFromLocalCache(-roomPk).getOrThrow()

        assertEquals(77L, loaded.id, "the row loads by Room PK whether or not it has synced")
        assertFalse(loaded.pendingSync, "a synced row is no longer pending")
    }

    @Test
    fun `confirmed server row is loadable from cache by its positive domain id`() = runTest {
        val dao = FakeExpenseDao()
        val repo = createRepo(ManualCreateApi(), dao, outbox(FakePendingMutationDao()))
        dao.insert(confirmedDto(id = 77L).toEntity(activeLedger))

        val loaded = repo.fetchExpenseFromLocalCache(77L).getOrThrow()

        assertEquals(77L, loaded.id)
        assertEquals("confirmed", loaded.status)
    }

    @Test
    fun `online create persists the original and optimistic row before any transport`() = runTest {
        val dao = FakeExpenseDao()
        val pendingDao = FakePendingMutationDao()
        val outbox = outbox(pendingDao)
        val api = ManualCreateApi(dto = confirmedDto(id = 42L))
        val repo = createRepo(api, dao, outbox)

        val expense = repo.createManualExpense(draft).getOrThrow()

        assertTrue(expense.id < 0L)
        assertTrue(expense.pendingSync)
        assertNull(api.lastRequest, "transport belongs only to CreateExpenseDispatcher")
        val original = pendingDao.rows.values.single()
        val request = requireNotNull(moshi().adapter(ExpenseManualCreateRequestDto::class.java).fromJson(original.payload))
        assertEquals(expense.clientRef, request.clientRef)
        assertEquals("expense:local:${expense.clientRef}", original.targetId)
        assertEquals(expense.clientRef, dao.getConfirmed(activeLedger).single().clientRef)
        assertNull(dao.getConfirmed(activeLedger).single().serverId)
    }

    @Test
    fun `a later edit of a create-response-lost row addresses it by local ref`() = runTest {
        val dao = FakeExpenseDao()
        val pendingDao = FakePendingMutationDao()
        val outbox = outbox(pendingDao)
        // Create offline → local row + queued CreateExpense (response lost / airplane mode).
        // The direct PATCH would SUCCEED if attempted (updateDto set), so the only
        // way this edit ends up Queued against the local ref is the FIFO guard
        // diverting it behind the unresolved CreateExpense — not a fallback exception.
        val api = ManualCreateApi(failure = IOException("airplane mode"), updateDto = confirmedDto())
        val repo = createRepo(api, dao, outbox)
        val pending = repo.createManualExpense(draft).getOrThrow()

        val outcome = repo.saveExpenseAllowingOffline(requireNotNull(repo.captureDeferredLedgerBinding()), pending.id, draft, baseline = pending)
            .getOrThrow()

        assertEquals(0, api.updateExpenseCalls, "Admission must not send the later PATCH inline")
        assertEquals(listOf(pendingDao.rows.values.last().id), outcome.rowIds)
        assertEquals(0L, pending.rowVersion, "a local record has never observed a server OCC version")
        assertEquals("新商家", outcome.expense.merchant)
        val patchRow = pendingDao.rows.values.single { it.type == PendingMutationType.PatchExpense.wireValue }
        assertEquals(0L, patchRow.expectedRowVersion)
        assertEquals(
            "expense:local:${pending.clientRef}",
            patchRow.targetId,
            "a later edit of a pending create must replay against the local ref",
        )
    }

    @Test
    fun `syncing a create replaces the temp local identity with the server identity`() = runTest {
        val dao = FakeExpenseDao()
        val clientRef = "abc-123"
        // Seed the optimistic local row as the offline create would have.
        dao.insert(draft.toLocalCreateEntity(activeLedger, clientRef))
        assertNull(dao.getConfirmed(activeLedger).single().serverId, "precondition: row has no server id")

        // Dispatch the CreateExpense replay with the write-back wired exactly as
        // AppContainer wires it (DAO.applyLocalCreateServerIdentity).
        val api = ManualCreateApi(dto = confirmedDto(id = 77L, rowVersion = 3L))
        val dispatcher = CreateExpenseDispatcher(
            apiProvider = { api },
            payloadAdapter = moshi().adapter(ExpenseManualCreateRequestDto::class.java),
            applyServerIdentity = { ledgerId, ref, created ->
                dao.applyLocalCreateServerIdentity(ledgerId, created.toEntity(ledgerId).copy(clientRef = ref))
            },
        )
        val payload = moshi().adapter(ExpenseManualCreateRequestDto::class.java)
            .toJson(draft.toManualCreateRequest(clientRef = clientRef))
        val row = OutboxRow(
            id = 1L,
            serverUrl = "https://api.example.com",
            ledgerId = activeLedger,
            type = PendingMutationType.CreateExpense,
            targetId = "expense:local:$clientRef",
            payloadJson = payload,
            expectedRowVersion = 0L,
            status = PendingMutationStatus.InFlight,
            retryCount = 0,
            lastError = null,
            createdAt = "2026-05-20T12:00:00.000Z",
            attemptedAt = "2026-05-20T12:00:00.000Z",
            completedAt = null,
            idempotencyKey = null,
        )

        val result = dispatcher.dispatch(row)

        assertTrue(result is DispatchResult.Success)
        assertEquals(3L, result.newRowVersion)
        assertNotNull(result.receiptJson)
        val synced = dao.getConfirmed(activeLedger).single()
        assertEquals(77L, synced.serverId, "the temp local row is promoted to the server id")
        assertEquals(3L, synced.rowVersion)
        assertEquals("server-pub-77", synced.publicId)
        assertEquals(77L, synced.toDomain().id, "domain id flips from negative local to positive server id")
        assertFalse(synced.toDomain().pendingSync, "the row is no longer pending after sync")
    }

    @Test
    fun periodPaymentOriginReusesTheOriginalClientRefWithoutGuessingMerchantOrAmount() = runTest {
        val dao = FakeExpenseDao()
        val pendingDao = FakePendingMutationDao()
        val outbox = outbox(pendingDao)
        val repo = createRepo(ManualCreateApi(failure = IOException("airplane mode")), dao, outbox)
        val binding = requireNotNull(repo.captureDeferredLedgerBinding())
        val origin = RecurringPaymentOrigin("rec-1", "2026-08", 3)
        repo.manualCreation.create(draft, binding, "august-ref", origin).getOrThrow()
        repo.manualCreation.create(draft.copy(merchant = "另一家"), binding, "other-ref").getOrThrow()
        val found = repo.manualCreation.observeOrigin(binding, origin).first()
        assertTrue(found is RecurringPaymentOriginLookup.Found)
        assertEquals("august-ref", found.projection.request?.clientRef)
        assertTrue(repo.manualCreation.observeOrigin(binding, origin.copy(period = "2026-09")).first() is RecurringPaymentOriginLookup.Absent)
        assertEquals(2, pendingDao.rows.size)
        val wrapped = pendingDao.rows.values.single { it.targetId == "expense:local:august-ref" }
        val stored = requireNotNull(com.ticketbox.OutboxAdapterGraph().recurringPaymentCreateAdapter.fromJson(wrapped.payload))
        assertEquals("rec-1", stored.seriesPublicId)
        assertEquals("2026-08", stored.period)
        assertEquals("august-ref", stored.request.clientRef)
    }

    @Test
    fun samePeriodOriginReusesTheOriginalCommandWhenASecondClientRefArrives() = runTest {
        val dao = FakeExpenseDao()
        val pendingDao = FakePendingMutationDao()
        val outbox = outbox(pendingDao)
        val repo = createRepo(ManualCreateApi(failure = IOException("airplane mode")), dao, outbox)
        val binding = requireNotNull(repo.captureDeferredLedgerBinding())
        val origin = RecurringPaymentOrigin("rec-1", "2026-08", 3)
        val first = repo.manualCreation.create(draft, binding, "first-ref", origin).getOrThrow()
        val reused = repo.manualCreation.create(draft.copy(merchant = "另一家"), binding, "second-ref", origin).getOrThrow()
        assertEquals("first-ref", (first as ManualExpenseCreateAdmission.Accepted).clientRef)
        assertEquals("first-ref", (reused as ManualExpenseCreateAdmission.Accepted).clientRef)
        assertEquals(1, pendingDao.rows.size)
        val found = repo.manualCreation.observeOrigin(binding, origin).first()
        assertTrue(found is RecurringPaymentOriginLookup.Found)
        assertEquals("first-ref", found.projection.request?.clientRef)
    }

    @Test
    fun unwrappedN1PayloadIsBoundToOriginThenANewClientRefDoesNotEnqueue() = runTest {
        val dao = FakeExpenseDao()
        val pendingDao = FakePendingMutationDao()
        val outbox = outbox(pendingDao)
        val repo = createRepo(ManualCreateApi(failure = IOException("airplane mode")), dao, outbox)
        val binding = requireNotNull(repo.captureDeferredLedgerBinding())
        val origin = RecurringPaymentOrigin("rec-1", "2026-08", 3)
        repo.manualCreation.create(draft, binding, "legacy-ref").getOrThrow()
        val raw = pendingDao.rows.values.single().payload
        assertNull(decodeRecurringPaymentOrigin(com.ticketbox.OutboxAdapterGraph().recurringPaymentCreateAdapter, raw))
        assertEquals(
            RecurringPaymentOriginAdopt.Bound,
            repo.manualCreation.adoptOrigin(binding, "legacy-ref", origin.seriesPublicId, origin.period, origin.occurrenceRowVersion),
        )
        val upgraded = repo.manualCreation.create(draft, binding, "upgraded-ref", origin).getOrThrow()
        assertEquals("legacy-ref", (upgraded as ManualExpenseCreateAdmission.Accepted).clientRef)
        assertEquals(1, pendingDao.rows.size)
        val wrapped = requireNotNull(com.ticketbox.OutboxAdapterGraph().recurringPaymentCreateAdapter.fromJson(pendingDao.rows.values.single().payload))
        assertEquals("rec-1", wrapped.seriesPublicId)
        assertEquals("2026-08", wrapped.period)
        assertEquals("legacy-ref", wrapped.request.clientRef)
    }

    @Test
    fun duplicateOriginRowsFailClosedInsteadOfLookingAbsent() = runTest {
        val dao = FakeExpenseDao()
        val pendingDao = FakePendingMutationDao()
        val outbox = outbox(pendingDao)
        val repo = createRepo(ManualCreateApi(failure = IOException("airplane mode")), dao, outbox)
        val binding = requireNotNull(repo.captureDeferredLedgerBinding())
        val origin = RecurringPaymentOrigin("rec-1", "2026-08", 3)
        repo.manualCreation.create(draft, binding, "first-ref", origin).getOrThrow()
        val first = pendingDao.rows.values.single()
        pendingDao.insert(first.copy(id = 0L, targetId = "expense:local:dup-ref"))
        val lookup = repo.manualCreation.observeOrigin(binding, origin).first()
        assertTrue(lookup is RecurringPaymentOriginLookup.Conflict)
        assertTrue(repo.manualCreation.create(draft, binding, "third-ref", origin).isFailure)
        assertEquals(2, pendingDao.rows.size)
    }

    @Test
    fun adoptOriginDoesNotEnqueueWhenTheOriginalCommandIsMissing() = runTest {
        val dao = FakeExpenseDao()
        val pendingDao = FakePendingMutationDao()
        val outbox = outbox(pendingDao)
        val repo = createRepo(ManualCreateApi(failure = IOException("airplane mode")), dao, outbox)
        val binding = requireNotNull(repo.captureDeferredLedgerBinding())
        assertEquals(
            RecurringPaymentOriginAdopt.Missing,
            repo.manualCreation.adoptOrigin(binding, "legacy-ref", "rec-1", "2026-08", 3),
        )
        assertEquals(0, pendingDao.rows.size)
    }

    @Test
    fun adoptOriginFailsClosedWhenTheLeftoverRefDoesNotMatchTheBoundOrigin() = runTest {
        val dao = FakeExpenseDao()
        val pendingDao = FakePendingMutationDao()
        val outbox = outbox(pendingDao)
        val repo = createRepo(ManualCreateApi(failure = IOException("airplane mode")), dao, outbox)
        val binding = requireNotNull(repo.captureDeferredLedgerBinding())
        val origin = RecurringPaymentOrigin("rec-1", "2026-08", 3)
        repo.manualCreation.create(draft, binding, "origin-a", origin).getOrThrow()
        assertEquals(
            RecurringPaymentOriginAdopt.Conflict,
            repo.manualCreation.adoptOrigin(binding, "legacy-ref", origin.seriesPublicId, origin.period, origin.occurrenceRowVersion),
        )
        assertEquals(1, pendingDao.rows.size)
        assertEquals("expense:local:origin-a", pendingDao.rows.values.single().targetId)
    }

    @Test
    fun retireOriginKeepsTheCommandButStopsAdoptAndCreateFromReoccupyingIt() = runTest {
        val dao = FakeExpenseDao()
        val pendingDao = FakePendingMutationDao()
        val outbox = outbox(pendingDao)
        val repo = createRepo(ManualCreateApi(failure = IOException("airplane mode")), dao, outbox)
        val binding = requireNotNull(repo.captureDeferredLedgerBinding())
        val origin = RecurringPaymentOrigin("rec-1", "2026-08", 3)
        val originAdapter = com.ticketbox.OutboxAdapterGraph().recurringPaymentCreateAdapter
        repo.manualCreation.create(draft, binding, "first-ref", origin).getOrThrow()
        val firstId = pendingDao.rows.values.single { it.targetId == "expense:local:first-ref" }.id
        pendingDao.markDone(firstId, "done", "2026-09-16T00:00:00Z", null, expenseAcceptanceReceiptJson(71))
        assertEquals(
            RecurringPaymentOriginRetire.Retired,
            repo.manualCreation.retireOrigin(binding, origin, "first-ref"),
        )
        assertTrue(repo.manualCreation.observeOrigin(binding, origin).first() is RecurringPaymentOriginLookup.Absent)
        val retired = assertNotNull(
            decodeRecurringPaymentPayload(
                originAdapter,
                pendingDao.rows.values.single { it.targetId == "expense:local:first-ref" }.payload,
            ),
        )
        assertTrue(retired.retired)
        assertEquals("rec-1", retired.seriesPublicId)
        assertEquals("2026-08", retired.period)
        assertEquals("first-ref", retired.request.clientRef)
        assertEquals("新商家", retired.request.merchant)
        assertNull(decodeRecurringPaymentOrigin(originAdapter, pendingDao.rows[firstId]!!.payload))
        assertEquals(
            RecurringPaymentOriginAdopt.Missing,
            repo.manualCreation.adoptOrigin(binding, "first-ref", origin.seriesPublicId, origin.period, origin.occurrenceRowVersion),
        )
        assertTrue(repo.manualCreation.observeOrigin(binding, origin).first() is RecurringPaymentOriginLookup.Absent)
        val replayed = repo.manualCreation.create(draft, binding, "first-ref", origin).getOrThrow()
        assertEquals("first-ref", (replayed as ManualExpenseCreateAdmission.Accepted).clientRef)
        assertTrue(repo.manualCreation.observeOrigin(binding, origin).first() is RecurringPaymentOriginLookup.Absent)
        assertEquals(1, pendingDao.rows.size)
        val second = repo.manualCreation.create(draft, binding, "second-ref", origin).getOrThrow()
        assertEquals("second-ref", (second as ManualExpenseCreateAdmission.Accepted).clientRef)
        assertEquals(2, pendingDao.rows.size)
        val found = repo.manualCreation.observeOrigin(binding, origin).first()
        assertTrue(found is RecurringPaymentOriginLookup.Found)
        assertEquals("second-ref", found.projection.request?.clientRef)
    }

    @Test
    fun retireOriginOfADoesNotStripALaterActiveB() = runTest {
        val dao = FakeExpenseDao()
        val pendingDao = FakePendingMutationDao()
        val outbox = outbox(pendingDao)
        val repo = createRepo(ManualCreateApi(failure = IOException("airplane mode")), dao, outbox)
        val binding = requireNotNull(repo.captureDeferredLedgerBinding())
        val origin = RecurringPaymentOrigin("rec-1", "2026-08", 3)
        val originAdapter = com.ticketbox.OutboxAdapterGraph().recurringPaymentCreateAdapter
        repo.manualCreation.create(draft, binding, "first-ref", origin).getOrThrow()
        assertEquals(
            RecurringPaymentOriginRetire.CommandActive(PendingMutationStatus.Pending),
            repo.manualCreation.retireOrigin(binding, origin, "first-ref"),
        )
        val firstId = pendingDao.rows.values.single { it.targetId == "expense:local:first-ref" }.id
        pendingDao.markDone(firstId, "done", "2026-09-16T00:00:00Z", null, expenseAcceptanceReceiptJson(71))
        assertEquals(
            RecurringPaymentOriginRetire.Retired,
            repo.manualCreation.retireOrigin(binding, origin, "first-ref"),
        )
        repo.manualCreation.create(draft, binding, "second-ref", origin).getOrThrow()
        val before = pendingDao.rows.values.single { it.targetId == "expense:local:second-ref" }.payload
        val boundB = assertNotNull(decodeRecurringPaymentPayload(originAdapter, before))
        assertTrue(!boundB.retired)
        assertEquals("second-ref", boundB.request.clientRef)
        repo.manualCreation.retireOrigin(binding, origin, "first-ref")
        assertEquals(before, pendingDao.rows.values.single { it.targetId == "expense:local:second-ref" }.payload)
        val found = repo.manualCreation.observeOrigin(binding, origin).first()
        assertTrue(found is RecurringPaymentOriginLookup.Found)
        assertEquals("second-ref", found.projection.request?.clientRef)
        val third = repo.manualCreation.create(draft, binding, "third-ref", origin).getOrThrow()
        assertEquals("second-ref", (third as ManualExpenseCreateAdmission.Accepted).clientRef)
        assertEquals(2, pendingDao.rows.size)
    }

    @Test
    fun olderGenerationOccupantBlocksUntilExplicitlyRetired() = runTest {
        val dao = FakeExpenseDao()
        val pendingDao = FakePendingMutationDao()
        val outbox = outbox(pendingDao)
        val repo = createRepo(ManualCreateApi(failure = IOException("airplane mode")), dao, outbox)
        val binding = requireNotNull(repo.captureDeferredLedgerBinding())
        val firstGeneration = RecurringPaymentOrigin("rec-1", "2026-08", occurrenceRowVersion = 7)
        repo.manualCreation.create(draft, binding, "first-ref", firstGeneration).getOrThrow()
        val later = RecurringPaymentOrigin("rec-1", "2026-08", occurrenceRowVersion = 9)
        assertTrue(repo.manualCreation.observeOrigin(binding, later).first() is RecurringPaymentOriginLookup.Absent)
        val blocked = repo.manualCreation.create(draft, binding, "second-ref", later).getOrThrow()
        assertEquals(
            ManualExpenseCreateAdmission.Blocked(
                RecurringPaymentAdmissionBlock.DifferentGeneration,
                RecurringPaymentPeriodOccupant.Occupied("first-ref", 7),
            ),
            blocked,
        )
        assertEquals(1, pendingDao.rows.size)
        val original = repo.manualCreation.observeOrigin(binding, firstGeneration).first()
        assertTrue(original is RecurringPaymentOriginLookup.Found)
        assertEquals("first-ref", original.projection.request?.clientRef)
        assertEquals(
            RecurringPaymentOriginRetire.CommandActive(PendingMutationStatus.Pending),
            repo.manualCreation.retireOrigin(binding, firstGeneration, "first-ref"),
        )
        val firstId = pendingDao.rows.values.single { it.targetId == "expense:local:first-ref" }.id
        pendingDao.markDone(firstId, "done", "2026-09-16T00:00:00Z", null, expenseAcceptanceReceiptJson(71))
        assertEquals(
            RecurringPaymentOriginRetire.Retired,
            repo.manualCreation.retireOrigin(binding, firstGeneration, "first-ref"),
        )
        val admitted = repo.manualCreation.create(draft, binding, "second-ref", later).getOrThrow()
        assertEquals("second-ref", (admitted as ManualExpenseCreateAdmission.Accepted).clientRef)
        assertEquals(2, pendingDao.rows.size)
        val found = repo.manualCreation.observeOrigin(binding, later).first()
        assertTrue(found is RecurringPaymentOriginLookup.Found)
        assertEquals("second-ref", found.projection.request?.clientRef)
        val retired = repo.manualCreation.observeOrigin(binding, firstGeneration).first()
        assertTrue(retired is RecurringPaymentOriginLookup.Absent)
    }

    @Test
    fun manualCreateRejectsReboundLedgerBeforeEnqueuing() = runTest {
        val dao = FakeExpenseDao()
        val pendingDao = FakePendingMutationDao()
        val outbox = outbox(pendingDao)
        val repo = createRepo(ManualCreateApi(failure = IOException("offline")), dao, outbox)
        val activeBinding = requireNotNull(repo.captureDeferredLedgerBinding())
        val staleClickedBinding = activeBinding.copy(ledgerId = "switched-away-ledger")
        val outcome = repo.createManualExpense(draft.copy(clientRef = "cross-ledger-ref"), staleClickedBinding)
        assertTrue(outcome.isFailure)
        assertTrue(pendingDao.rows.isEmpty())
        assertTrue(dao.getConfirmed(activeLedger).isEmpty())
        verifySyncedStreamOneOffExcludedInLedgerViewModel(this)
    }

    @OptIn(ExperimentalCoroutinesApi::class)
    private suspend fun verifySyncedStreamOneOffExcludedInLedgerViewModel(scope: TestScope) {
        val dao = FakeExpenseDao()
        val pendingDao = FakePendingMutationDao()
        val outbox = outbox(pendingDao)
        val api = ManualCreateApi(failure = IOException("offline"))
        val repo = createRepo(api, dao, outbox)
        val binding = requireNotNull(repo.captureDeferredLedgerBinding())
        repo.manualCreation.create(
            draft.copy(merchant = "老茶社", category = "餐饮", categoryChoice = "manual", expenseTime = "2026-09-06T08:00:00Z"),
            binding, "reusable-older-ref",
        ).getOrThrow()
        repo.manualCreation.create(
            draft.copy(merchant = "独次会所", category = "商务招待", categoryChoice = "one_off", expenseTime = "2026-09-06T09:00:00Z"),
            binding, "one-off-only-ref",
        ).getOrThrow()
        repo.manualCreation.create(
            draft.copy(merchant = "老茶社", category = "商务招待", categoryChoice = "one_off", expenseTime = "2026-09-06T10:00:00Z"),
            binding, "one-off-newer-ref",
        ).getOrThrow()
        val dtoOlder = confirmedDto(201L).copy(merchant = "老茶社", category = "餐饮", expenseTime = "2026-09-06T08:00:00Z", createdAt = "2026-09-06T08:00:00Z", confirmedAt = "2026-09-06T08:00:00Z")
        val dtoOnlyOneOff = confirmedDto(202L).copy(merchant = "独次会所", category = "商务招待", expenseTime = "2026-09-06T09:00:00Z", createdAt = "2026-09-06T09:00:00Z", confirmedAt = "2026-09-06T09:00:00Z")
        val dtoNewerOneOff = confirmedDto(203L).copy(merchant = "老茶社", category = "商务招待", expenseTime = "2026-09-06T10:00:00Z", createdAt = "2026-09-06T10:00:00Z", confirmedAt = "2026-09-06T10:00:00Z")
        for ((ref, dto) in listOf("reusable-older-ref" to dtoOlder, "one-off-only-ref" to dtoOnlyOneOff, "one-off-newer-ref" to dtoNewerOneOff)) {
            val rowId = pendingDao.rows.values.single { it.targetId == "expense:local:$ref" }.id
            outbox.markDone(rowId, receiptJson = expenseAcceptanceReceiptJson(dto))
        }
        api.streamDtos = listOf(dtoNewerOneOff, dtoOnlyOneOff, dtoOlder).map { root ->
            ConfirmedExpenseStreamItemDto(
                entryKind = ConfirmedStreamEntryKindDto.Expense, streamDate = "2026-09-06",
                streamSortTime = root.createdAt, streamSortId = root.id, streamAmountCents = root.amountCents ?: 0L,
                root = root, lineageStatus = ExpenseLineageStatusDto.Confirmed, lineageHomeNetCents = root.amountCents ?: 0L,
            )
        }
        dao.clearForLedger(activeLedger)
        repo.syncConfirmed().getOrThrow()
        Dispatchers.setMain(StandardTestDispatcher(scope.testScheduler))
        try {
            val vm = LedgerViewModel(repo, stubRecentMerchantDebtActions())
            scope.advanceUntilIdle()
            val chips = vm.uiState.value.recentMerchants
            assertEquals(listOf(RecentMerchant("老茶社", "餐饮"), RecentMerchant("独次会所", "")), chips)
            val editor = ManualDraftEditor(ManualExpenseSheetInitials().toDraft(CurrencyCode.CNY))
            editor.pickRecent(chips.first { it.merchant == "独次会所" })
            assertEquals(listOf("独次会所", DEFAULT_EXPENSE_CATEGORIES.first(), null),
                listOf(editor.value.merchant, editor.value.category, editor.value.categoryChoice))
            editor.pickRecent(chips.first { it.merchant == "老茶社" })
            assertEquals(listOf("老茶社", "餐饮", null),
                listOf(editor.value.merchant, editor.value.category, editor.value.categoryChoice))
        } finally {
            Dispatchers.resetMain()
        }
    }
}

private fun assertCorrectedRetryReceipt(
    receipt: com.ticketbox.domain.model.Expense,
    expectedRef: String?,
    pending: FakePendingMutationDao,
) {
    assertEquals(71L, receipt.id)
    assertEquals(3400L, receipt.originalAmountMinor)
    assertEquals("123.45", receipt.originalSubmission?.originalAmount)
    assertEquals(expectedRef, receipt.clientRef)
    assertFalse(receipt.pendingSync)
    assertEquals(2, pending.rows.size)
}

private suspend fun assertUnacceptedClearedCacheRetries(
    repo: ExpenseRepository,
    original: com.ticketbox.domain.model.ExpenseDraft,
    pending: FakePendingMutationDao,
) {
    val unacceptedRef = "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"
    val secondOutboxId = pending.rows.values.single { it.targetId == "expense:local:$unacceptedRef" }.id
    val unacceptedPending = repo.createManualExpense(original.copy(clientRef = unacceptedRef))
    assertTrue(unacceptedPending.isFailure)
    assertTrue(unacceptedPending.exceptionOrNull()?.message?.contains("已入队待发送") == true)
    assertEquals(secondOutboxId, pending.rows.values.single { it.targetId == "expense:local:$unacceptedRef" }.id)
    assertEquals(2, pending.rows.size)
    pending.markFailed(secondOutboxId, "failed", "net")
    val unacceptedFailed = repo.createManualExpense(original.copy(clientRef = unacceptedRef))
    assertTrue(unacceptedFailed.isFailure)
    assertTrue(unacceptedFailed.exceptionOrNull()?.message?.contains("待同步队列重试") == true)
    assertEquals(secondOutboxId, pending.rows.values.single { it.targetId == "expense:local:$unacceptedRef" }.id)
    assertEquals(2, pending.rows.size)
    pending.markConflict(secondOutboxId, "conflict", "occ")
    val unacceptedConflict = repo.createManualExpense(original.copy(clientRef = unacceptedRef))
    assertTrue(unacceptedConflict.isFailure)
    assertTrue(unacceptedConflict.exceptionOrNull()?.message?.contains("待同步冲突中处理") == true)
    assertEquals(secondOutboxId, pending.rows.values.single { it.targetId == "expense:local:$unacceptedRef" }.id)
    assertEquals(2, pending.rows.size)
}

internal fun stubRecentMerchantDebtActions(): DebtActions = object : DebtActions by (Proxy.newProxyInstance(
    DebtActions::class.java.classLoader,
    arrayOf(DebtActions::class.java),
) { _, method, _ ->
    when (method.name) {
        "toString" -> "StubRecentMerchantDebtActions"
        "observeReadAccessDenials" -> emptyFlow<SnapshotAccessDenial>()
        "observeResourceDenials" -> emptyFlow<DebtReadResourceDenial>()
        else -> throw UnsupportedOperationException(method.name)
    }
} as DebtActions) {
    override fun canModifyLedger(): Boolean = true

    override suspend fun listDebts(
        lens: com.ticketbox.domain.model.DebtListLens,
        expectedBinding: LogicalSessionBinding?,
    ): Result<ReadSnapshot<DebtListPage>> = Result.success(
        ReadSnapshot(DebtListPage(debts = emptyList(), ledgerHomeCurrencyCode = "CNY"), "2026-09-06T00:00:00Z", false),
    )
}
