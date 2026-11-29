package com.ticketbox.data.repository

import android.app.Application
import android.os.Looper
import androidx.room.Room
import androidx.sqlite.db.SupportSQLiteDatabase
import androidx.sqlite.db.SupportSQLiteOpenHelper
import androidx.sqlite.db.framework.FrameworkSQLiteOpenHelperFactory
import com.squareup.moshi.Moshi
import com.squareup.moshi.kotlin.reflect.KotlinJsonAdapterFactory
import com.ticketbox.data.local.AppDatabase
import com.ticketbox.data.local.PendingMutationType
import com.ticketbox.data.remote.ApiService
import com.ticketbox.data.remote.dto.ConfirmedExpenseStreamItemDto
import com.ticketbox.data.remote.dto.ConfirmedStreamEntryKindDto
import com.ticketbox.data.remote.dto.ExpenseConfirmationReceiptDto
import com.ticketbox.data.remote.dto.ExpenseDto
import com.ticketbox.data.remote.dto.ExpenseLineageStatusDto
import com.ticketbox.data.remote.dto.ExpenseManualCreateRequestDto
import com.ticketbox.data.remote.dto.ExpenseStateTokenRequest
import com.ticketbox.data.remote.dto.ExpenseUpdateRequest
import com.ticketbox.data.remote.dto.PaginatedExpensesDto
import com.ticketbox.domain.model.CurrencyCode
import com.ticketbox.domain.model.DEFAULT_EXPENSE_CATEGORIES
import com.ticketbox.domain.model.ExpenseCorrectionDraft
import com.ticketbox.domain.model.RecentMerchant
import com.ticketbox.ui.screens.ManualDraftEditor
import com.ticketbox.ui.screens.ManualExpenseSheetInitials
import com.ticketbox.ui.screens.toDraft
import com.ticketbox.viewmodel.LedgerViewModel
import com.ticketbox.viewmodel.computeScalarChanges
import com.ticketbox.viewmodel.initialCorrectionFormState
import java.io.File
import java.io.IOException
import java.time.ZoneOffset
import java.util.UUID
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.flow.distinctUntilChanged
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.flow.produceIn
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.test.StandardTestDispatcher
import kotlinx.coroutines.test.TestScope
import kotlinx.coroutines.test.advanceUntilIdle
import kotlinx.coroutines.test.resetMain
import kotlinx.coroutines.test.runTest
import kotlinx.coroutines.test.setMain
import kotlinx.coroutines.withTimeout
import org.json.JSONArray
import org.json.JSONObject
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.RuntimeEnvironment
import org.robolectric.Shadows
import org.robolectric.annotation.Config
import org.robolectric.annotation.SQLiteMode
import kotlin.test.assertEquals
import kotlin.test.assertNotNull
import kotlin.test.assertNull
import kotlin.test.assertTrue

@RunWith(RobolectricTestRunner::class)
@Config(application = Application::class, sdk = [35])
@SQLiteMode(SQLiteMode.Mode.NATIVE)
class NextPendingReceiptRoomTest {
    @Test fun liveQueryExcludesCurrentReceiptOtherLedgerAndConfirmedRows() {
        runBlocking(Dispatchers.IO) {
            val db = Room.inMemoryDatabaseBuilder(RuntimeEnvironment.getApplication(), AppDatabase::class.java).build()
            try {
                val dao = db.expenseDao()
                val row = confirmedExpenseDtoFixture().copy(status = "pending")
                dao.insert(row.copy(id = 1, publicId = "receipt-1").toEntity("family"))
                dao.insert(row.copy(id = 2, publicId = "receipt-2").toEntity("other"))
                val ids = dao.observeNextPendingId("family", 1).distinctUntilChanged().produceIn(this)
                try {
                    withTimeout(10_000) {
                        assertNull(ids.receive())
                        val third = row.copy(id = 3, publicId = "receipt-3").toEntity("family")
                        val pk = dao.insert(third)
                        assertEquals(3L, ids.receive())
                        dao.update(third.copy(id = pk, status = "confirmed"))
                        assertNull(ids.receive())

                        // R30-A2: Batch [10, 20] with newer out-of-batch 99 stays strictly inside [10, 20],
                        // then emits null when [10, 20] is exhausted even though 99 remains pending!
                        val b10 = row.copy(id = 10, publicId = "b-10", createdAt = "2026-09-01T10:00:00Z").toEntity("family")
                        val b20 = row.copy(id = 20, publicId = "b-20", createdAt = "2026-09-01T10:01:00Z").toEntity("family")
                        val out99 = row.copy(id = 99, publicId = "out-99", createdAt = "2026-09-01T12:00:00Z").toEntity("family")
                        val pk10 = dao.insert(b10)
                        val pk20 = dao.insert(b20)
                        dao.insert(out99)
                        assertEquals(99L, dao.observeNextPendingId("family", 10L).first())
                        val scopedAfter10 = dao.observeNextPendingId(
                            "family", 10L, filterByBatch = true, batchIds = listOf(10L, 20L),
                        ).first()
                        assertEquals(20L, scopedAfter10)
                        dao.update(b10.copy(id = pk10, status = "confirmed"))
                        dao.update(b20.copy(id = pk20, status = "confirmed"))
                        val scopedAfter20 = dao.observeNextPendingId(
                            "family", 20L, filterByBatch = true, batchIds = listOf(10L, 20L),
                        ).first()
                        assertNull(scopedAfter20)
                        assertEquals(99L, dao.observeNextPendingId("family", 20L).first())
                    }
                } finally { ids.cancel() }
            } finally { db.close() }
        }
        Shadows.shadowOf(Looper.getMainLooper()).idle()
        verifyEmptyOutboxSyncOnRealRoom()
        verifyUpgradedV33CacheBeforeAndAfterSync()
        verifyStackedUnacceptedCorrectionsOnRealRoom()
        verifyDualVersionConfirmReplayPartialSyncOnRealRoom()
        Shadows.shadowOf(Looper.getMainLooper()).idle()
    }
}

private fun buildSynchronousRealRoom(): AppDatabase =
    Room.inMemoryDatabaseBuilder(RuntimeEnvironment.getApplication(), AppDatabase::class.java)
        .allowMainThreadQueries()
        .setQueryExecutor(Runnable::run)
        .setTransactionExecutor(Runnable::run)
        .build()

@OptIn(ExperimentalCoroutinesApi::class)
private fun drainRoomAndMain(scope: TestScope) {
    repeat(3) {
        Shadows.shadowOf(Looper.getMainLooper()).idle()
        scope.advanceUntilIdle()
    }
}

@OptIn(ExperimentalCoroutinesApi::class)
private fun verifyEmptyOutboxSyncOnRealRoom() = runTest {
    val db = buildSynchronousRealRoom()
    Dispatchers.setMain(StandardTestDispatcher(testScheduler))
    try {
        val harness = RealRoomOneOffHarness(db)
        assertTrue(harness.outbox.observeActiveByTypes(CATEGORY_INTENT_MUTATION_TYPES, includeCompleted = true).first().isEmpty())
        val teaOlder = harness.serverDto(301L, "老茶社", "餐饮", categoryOneOff = false)
        val webOneOffOnly = harness.serverDto(302L, "独次会所", "商务招待", categoryOneOff = true)
        val teaNewerOneOff = harness.serverDto(303L, "老茶社", "商务招待", categoryOneOff = true)
        harness.api.streamDtos = listOf(teaNewerOneOff, webOneOffOnly, teaOlder).map(harness::streamItem)
        harness.repo.syncConfirmed().getOrThrow()

        val vm = LedgerViewModel(harness.repo, stubRecentMerchantDebtActions())
        drainRoomAndMain(this)
        val chips = vm.uiState.value.recentMerchants
        assertEquals(listOf(RecentMerchant("老茶社", "餐饮"), RecentMerchant("独次会所", "")), chips)
        assertPickedDraftCategory(chips, "独次会所", DEFAULT_EXPENSE_CATEGORIES.first())
        assertPickedDraftCategory(chips, "老茶社", "餐饮")
    } finally {
        Dispatchers.resetMain()
        db.close()
        Shadows.shadowOf(Looper.getMainLooper()).idle()
    }
}

@OptIn(ExperimentalCoroutinesApi::class)
private fun verifyUpgradedV33CacheBeforeAndAfterSync() = runTest {
    val context: Application = RuntimeEnvironment.getApplication()
    val name = "v33-upgrade-recent-${UUID.randomUUID()}.db"
    RealRoomOneOffHarness.seedReleasedV33StreamDatabase(context, name)
    val db = Room.databaseBuilder(context, AppDatabase::class.java, name)
        .addMigrations(AppDatabase.Migration33To34)
        .allowMainThreadQueries()
        .setQueryExecutor(Runnable::run)
        .setTransactionExecutor(Runnable::run)
        .build()
    Dispatchers.setMain(StandardTestDispatcher(testScheduler))
    try {
        val harness = RealRoomOneOffHarness(db)
        harness.api.streamFailure = IOException("offline before first sync")
        assertTrue(harness.repo.syncConfirmed().isFailure)

        val vm = LedgerViewModel(harness.repo, stubRecentMerchantDebtActions())
        drainRoomAndMain(this)
        val preSyncChips = vm.uiState.value.recentMerchants
        assertEquals(listOf(RecentMerchant("独次会所", ""), RecentMerchant("老茶社", "")), preSyncChips)
        assertPickedDraftCategory(preSyncChips, "独次会所", DEFAULT_EXPENSE_CATEGORIES.first())
        assertPickedDraftCategory(preSyncChips, "老茶社", DEFAULT_EXPENSE_CATEGORIES.first())

        harness.api.streamFailure = null
        // R15-B2 + R15-EG1: Baseline server JSON omits "category_one_off" -> Moshi decodes null, Room keeps SQL NULL.
        val rawClub = harness.serverDto(302L, "独次会所", "商务招待", categoryOneOff = true)
        val rawTea = harness.serverDto(301L, "老茶社", "餐饮", categoryOneOff = false)
        val legacyPage = harness.decodePaginatedWireJson(listOf(rawClub, rawTea), omitCategoryOneOff = true)
        assertTrue(legacyPage.items.all { it.root.categoryOneOff == null })
        harness.api.streamDtos = legacyPage.items
        harness.repo.syncConfirmed().getOrThrow()
        drainRoomAndMain(this)
        harness.assertSqlNullCategoryOneOff(db, listOf(301L, 302L))
        val legacySyncChips = vm.uiState.value.recentMerchants
        assertEquals(listOf(RecentMerchant("独次会所", ""), RecentMerchant("老茶社", "")), legacySyncChips)
        assertPickedDraftCategory(legacySyncChips, "独次会所", DEFAULT_EXPENSE_CATEGORIES.first())
        assertPickedDraftCategory(legacySyncChips, "老茶社", DEFAULT_EXPENSE_CATEGORIES.first())

        val explicitPage = harness.decodePaginatedWireJson(listOf(rawClub, rawTea), omitCategoryOneOff = false)
        harness.api.streamDtos = explicitPage.items
        harness.repo.syncConfirmed().getOrThrow()
        drainRoomAndMain(this)
        val postSyncChips = vm.uiState.value.recentMerchants
        assertEquals(listOf(RecentMerchant("独次会所", ""), RecentMerchant("老茶社", "餐饮")), postSyncChips)
        assertPickedDraftCategory(postSyncChips, "独次会所", DEFAULT_EXPENSE_CATEGORIES.first())
        assertPickedDraftCategory(postSyncChips, "老茶社", "餐饮")
    } finally {
        Dispatchers.resetMain()
        db.close()
        context.deleteDatabase(name)
        Shadows.shadowOf(Looper.getMainLooper()).idle()
    }
}

@OptIn(ExperimentalCoroutinesApi::class)
private fun verifyStackedUnacceptedCorrectionsOnRealRoom() = runTest {
    val db = buildSynchronousRealRoom()
    Dispatchers.setMain(StandardTestDispatcher(testScheduler))
    try {
        val harness = RealRoomOneOffHarness(db)
        val binding = requireNotNull(harness.repo.captureDeferredLedgerBinding())
        harness.repo.manualCreation.create(
            harness.manualDraft("山水书店", "餐饮", "manual", "2026-09-07T08:00:00Z"),
            binding, "bookshop-create-ref",
        ).getOrThrow()
        val createdRow = harness.outbox.observeActiveByTypes(CATEGORY_INTENT_MUTATION_TYPES, includeCompleted = true)
            .first().single { it.targetId == "expense:local:bookshop-create-ref" }
        val v1Dto = harness.serverDto(304L, "山水书店", "餐饮", categoryOneOff = false, rowVersion = 1L)
        harness.outbox.markDone(createdRow.id, receiptJson = expenseAcceptanceReceiptJson(v1Dto))
        harness.api.streamDtos = listOf(harness.streamItem(v1Dto))
        harness.repo.syncConfirmed().getOrThrow()

        val vm = LedgerViewModel(harness.repo, stubRecentMerchantDebtActions())
        drainRoomAndMain(this)
        assertEquals(listOf(RecentMerchant("山水书店", "餐饮")), vm.uiState.value.recentMerchants)

        val baselineV1 = harness.repo.observeConfirmed().first().single { it.id == 304L }
        val corrBinding = assertNotNull(harness.repo.observeCorrections().first().access).binding
        val corr1Id = harness.repo.submitCorrection(
            corrBinding, baselineV1,
            ExpenseCorrectionDraft(reason = "单次商务招待", category = "商务招待", categoryChoice = "one_off"),
            originalInput = null,
        ).getOrThrow()
        harness.outbox.markDone(corr1Id)
        val v2Dto = harness.serverDto(304L, "山水书店", "商务招待", categoryOneOff = true, rowVersion = 2L)
        harness.api.streamDtos = listOf(harness.streamItem(v2Dto))
        harness.repo.syncConfirmed().getOrThrow()
        drainRoomAndMain(this)
        assertWithheldBookshopCategory(vm)

        verifyConsecutiveOneOffAndManualRefreshPoints(this, harness, vm, corrBinding)
    } finally {
        Dispatchers.resetMain()
        db.close()
        Shadows.shadowOf(Looper.getMainLooper()).idle()
    }
}

@OptIn(ExperimentalCoroutinesApi::class)
private suspend fun verifyConsecutiveOneOffAndManualRefreshPoints(
    scope: TestScope,
    harness: RealRoomOneOffHarness,
    vm: LedgerViewModel,
    corrBinding: LogicalSessionBinding,
) {
    val baselineV2 = harness.repo.observeConfirmed().first().single { it.id == 304L }
    val corr2OneOffId = harness.repo.submitCorrection(
        corrBinding, baselineV2,
        ExpenseCorrectionDraft(reason = "改为单次交通", category = "交通", categoryChoice = "one_off"),
        originalInput = null,
    ).getOrThrow()
    assertUnacceptedCorrectionStatesKeepOneOff(scope, harness.outbox, vm, corr2OneOffId)
    // R14-B1 + R14-EG1: Accepted on server, but stream GET failed (Room still holds v2 "商务招待").
    assertTrue(harness.outbox.markDone(corr2OneOffId, OutboxDoneSettlement(cacheRefreshVersion = 3L)))
    drainRoomAndMain(scope)
    assertWithheldBookshopCategory(vm)

    val v3OneOffDto = harness.serverDto(304L, "山水书店", "交通", categoryOneOff = true, rowVersion = 3L)
    harness.api.streamDtos = listOf(harness.streamItem(v3OneOffDto))
    harness.repo.syncConfirmed().getOrThrow()
    drainRoomAndMain(scope)
    assertWithheldBookshopCategory(vm)

    val baselineV3 = harness.repo.observeConfirmed().first().single { it.id == 304L }
    val corr3ManualId = harness.repo.submitCorrection(
        corrBinding, baselineV3,
        ExpenseCorrectionDraft(reason = "改为日常餐饮", category = "餐饮", categoryChoice = "manual"),
        originalInput = null,
    ).getOrThrow()
    assertUnacceptedCorrectionStatesKeepOneOff(scope, harness.outbox, vm, corr3ManualId)
    assertTrue(harness.outbox.markDone(corr3ManualId, OutboxDoneSettlement(cacheRefreshVersion = 4L)))
    drainRoomAndMain(scope)
    assertWithheldBookshopCategory(vm)

    val v4ManualDto = harness.serverDto(304L, "山水书店", "餐饮", categoryOneOff = false, rowVersion = 4L)
    harness.api.streamDtos = listOf(harness.streamItem(v4ManualDto))
    harness.repo.syncConfirmed().getOrThrow()
    drainRoomAndMain(scope)
    assertEquals(listOf(RecentMerchant("山水书店", "餐饮")), vm.uiState.value.recentMerchants)
    assertPickedDraftCategory(vm.uiState.value.recentMerchants, "山水书店", "餐饮")
    verifyMerchantChangingManualCorrectionRefreshPoint(scope, harness, vm, corrBinding)
}

@OptIn(ExperimentalCoroutinesApi::class)
private suspend fun verifyMerchantChangingManualCorrectionRefreshPoint(
    scope: TestScope,
    harness: RealRoomOneOffHarness,
    vm: LedgerViewModel,
    corrBinding: LogicalSessionBinding,
) {
    val baselineV4 = harness.repo.observeConfirmed().first().single { it.id == 304L }
    val corr4OneOffId = harness.repo.submitCorrection(
        corrBinding, baselineV4,
        ExpenseCorrectionDraft(reason = "改回单次商务招待", category = "商务招待", categoryChoice = "one_off"),
        originalInput = null,
    ).getOrThrow()
    harness.outbox.markDone(corr4OneOffId)
    val v5OneOffDto = harness.serverDto(304L, "山水书店", "商务招待", categoryOneOff = true, rowVersion = 5L)
    harness.api.streamDtos = listOf(harness.streamItem(v5OneOffDto))
    harness.repo.syncConfirmed().getOrThrow()
    drainRoomAndMain(scope)
    assertWithheldBookshopCategory(vm)

    // R15-B1 + R15-EG1: Merchant changed ("山水书店" -> "另一家店") with same category ("商务招待") + manual;
    // accepted at v6 while stream GET fails (Room still holds v5 "山水书店").
    val baselineV5 = harness.repo.observeConfirmed().first().single { it.id == 304L }
    val form = initialCorrectionFormState(baselineV5, ZoneOffset.UTC)
        .copy(reason = "更正商家并手选同分类", merchant = "另一家店", category = "商务招待", categoryChoice = "manual")
    val changes = computeScalarChanges(baselineV5, form, ZoneOffset.UTC)
    assertEquals("另一家店", changes.merchant)
    assertEquals("商务招待", changes.category)
    val corr5MerchantManualId = harness.repo.submitCorrection(
        corrBinding, baselineV5,
        ExpenseCorrectionDraft(
            reason = form.reason, merchant = changes.merchant, category = changes.category, categoryChoice = form.categoryChoice,
        ),
        originalInput = null,
    ).getOrThrow()
    assertTrue(harness.outbox.markDone(corr5MerchantManualId, OutboxDoneSettlement(cacheRefreshVersion = 6L)))
    drainRoomAndMain(scope)
    assertWithheldBookshopCategory(vm)

    val v6NewMerchantDto = harness.serverDto(304L, "另一家店", "商务招待", categoryOneOff = false, rowVersion = 6L)
    harness.api.streamDtos = listOf(harness.streamItem(v6NewMerchantDto))
    harness.repo.syncConfirmed().getOrThrow()
    drainRoomAndMain(scope)
    assertEquals(listOf(RecentMerchant("另一家店", "商务招待")), vm.uiState.value.recentMerchants)
    assertPickedDraftCategory(vm.uiState.value.recentMerchants, "另一家店", "商务招待")
}

@OptIn(ExperimentalCoroutinesApi::class)
private fun verifyDualVersionConfirmReplayPartialSyncOnRealRoom() = runTest {
    val db = buildSynchronousRealRoom()
    Dispatchers.setMain(StandardTestDispatcher(testScheduler))
    try {
        val harness = RealRoomOneOffHarness(db)
        val confirmRowId = harness.settleDualVersionConfirmReplay(305L, "云端咖啡", "餐饮")
        val settledBeforeSync = harness.outbox.observeActiveByTypes(CATEGORY_INTENT_MUTATION_TYPES, includeCompleted = true)
            .first().single { it.id == confirmRowId }
        assertEquals(5L, expenseConfirmationReceiptSnapshot(settledBeforeSync)?.rowVersion)
        assertEquals(9L, expenseRefreshVersion(settledBeforeSync.lastError))

        // Partial month sync writes peer's v9 (categoryOneOff = true) into Room while refresh marker 9L stays in Outbox.
        val v9PeerOneOff = harness.serverDto(305L, "云端咖啡", "餐饮", categoryOneOff = true, rowVersion = 9L)
        harness.api.streamDtos = listOf(harness.streamItem(v9PeerOneOff))
        harness.repo.syncConfirmed(month = "2026-09").getOrThrow()
        val settledAfterPartial = harness.outbox.observeActiveByTypes(CATEGORY_INTENT_MUTATION_TYPES, includeCompleted = true)
            .first().single { it.id == confirmRowId }
        assertEquals(9L, expenseRefreshVersion(settledAfterPartial.lastError))

        val vm = LedgerViewModel(harness.repo, stubRecentMerchantDebtActions())
        drainRoomAndMain(this)
        assertEquals(listOf(RecentMerchant("云端咖啡", "")), vm.uiState.value.recentMerchants)
        assertPickedDraftCategory(vm.uiState.value.recentMerchants, "云端咖啡", DEFAULT_EXPENSE_CATEGORIES.first())

        harness.repo.syncConfirmed().getOrThrow()
        drainRoomAndMain(this)
        val settledAfterFull = harness.outbox.observeActiveByTypes(CATEGORY_INTENT_MUTATION_TYPES, includeCompleted = true)
            .first().single { it.id == confirmRowId }
        assertNull(expenseRefreshVersion(settledAfterFull.lastError))
        assertEquals(listOf(RecentMerchant("云端咖啡", "")), vm.uiState.value.recentMerchants)
        assertPickedDraftCategory(vm.uiState.value.recentMerchants, "云端咖啡", DEFAULT_EXPENSE_CATEGORIES.first())
    } finally {
        Dispatchers.resetMain()
        db.close()
        Shadows.shadowOf(Looper.getMainLooper()).idle()
    }
}

@OptIn(ExperimentalCoroutinesApi::class)
private suspend fun assertUnacceptedCorrectionStatesKeepOneOff(
    scope: TestScope,
    outbox: OutboxRepository,
    vm: LedgerViewModel,
    corr2Id: Long,
) {
    drainRoomAndMain(scope)
    assertWithheldBookshopCategory(vm)
    outbox.markFailed(corr2Id, "network error")
    drainRoomAndMain(scope)
    assertWithheldBookshopCategory(vm)
    outbox.markConflict(corr2Id, "state_conflict")
    drainRoomAndMain(scope)
    assertWithheldBookshopCategory(vm)
}

private fun assertWithheldBookshopCategory(vm: LedgerViewModel) {
    val chips = vm.uiState.value.recentMerchants
    assertEquals(listOf(RecentMerchant("山水书店", "")), chips)
    assertPickedDraftCategory(chips, "山水书店", DEFAULT_EXPENSE_CATEGORIES.first())
}

private fun assertPickedDraftCategory(chips: List<RecentMerchant>, merchant: String, expectedCategory: String) {
    val editor = ManualDraftEditor(ManualExpenseSheetInitials().toDraft(CurrencyCode.CNY))
    editor.pickRecent(chips.first { it.merchant == merchant })
    assertEquals(merchant, editor.value.merchant)
    assertEquals(expectedCategory, editor.value.category)
    assertNull(editor.value.categoryChoice)
}

private class RealRoomStreamApi : ApiService by FakeApiService(events = mutableListOf(), confirmedFailuresRemaining = 0) {
    var streamDtos: List<ConfirmedExpenseStreamItemDto> = emptyList()
    var streamFailure: Throwable? = null

    override suspend fun confirmedExpenses(query: Map<String, String>): PaginatedExpensesDto {
        streamFailure?.let { throw it }
        return PaginatedExpensesDto(items = streamDtos, page = 1, pageSize = 200, total = streamDtos.size)
    }

    override suspend fun createManualExpense(request: ExpenseManualCreateRequestDto): ExpenseDto =
        throw IOException("offline manual create")
}

private class RealRoomOneOffHarness(db: AppDatabase) : ExpensePendingRepositoryOutboxTestBase() {
    private val activeLedger = "family"
    val api = RealRoomStreamApi()
    val outbox: OutboxRepository = testOutboxRepository(
        dao = db.pendingMutationDao(),
        bindingProvider = { testOutboxBinding(ledgerId = activeLedger) },
    )
    val repo: ExpenseRepository = ExpenseRepository(
        expenseDao = db.expenseDao(),
        binding = testServerSessionBinding(
            apiClient = TestApiServiceFactory(api),
            settingsStore = seededSettingsStore(),
            tokenStore = ledgerSessionFixture(activeLedger, "家庭账本"),
        ),
        deviceNameProvider = { "Android Real Room Test" },
        offlineMutations = testExpenseOfflineMutationWiring(outbox),
    )

    fun manualDraft(merchant: String, category: String, choice: String, expenseTime: String) =
        draft.copy(merchant = merchant, category = category, categoryChoice = choice, expenseTime = expenseTime)

    fun serverDto(
        id: Long,
        merchant: String,
        category: String,
        categoryOneOff: Boolean = false,
        rowVersion: Long = 1L,
    ): ExpenseDto {
        val timestamp = "2026-09-06T%02d:00:00Z".format((id - 294L).coerceIn(1L, 23L))
        return successExpenseDto().copy(
            id = id,
            publicId = "room-pub-$id",
            originalAmountMinor = 2500L,
            amountCents = 2500L,
            source = "手动记账",
            status = "confirmed",
            merchant = merchant,
            category = category,
            categoryOneOff = categoryOneOff,
            expenseTime = timestamp,
            createdAt = timestamp,
            updatedAt = timestamp,
            confirmedAt = timestamp,
            rowVersion = rowVersion,
        )
    }

    fun streamItem(root: ExpenseDto): ConfirmedExpenseStreamItemDto = ConfirmedExpenseStreamItemDto(
        entryKind = ConfirmedStreamEntryKindDto.Expense,
        streamDate = root.createdAt.take(10),
        streamSortTime = root.createdAt,
        streamSortId = root.id,
        streamAmountCents = root.amountCents ?: 0L,
        root = root,
        lineageStatus = ExpenseLineageStatusDto.Confirmed,
        lineageHomeNetCents = root.amountCents ?: 0L,
    )

    fun decodePaginatedWireJson(roots: List<ExpenseDto>, omitCategoryOneOff: Boolean): PaginatedExpensesDto {
        val moshi = Moshi.Builder().add(KotlinJsonAdapterFactory()).build()
        val adapter = moshi.adapter(PaginatedExpensesDto::class.java)
        val rawJson = JSONObject(
            adapter.toJson(PaginatedExpensesDto(items = roots.map(::streamItem), page = 1, pageSize = 200, total = roots.size)),
        )
        if (omitCategoryOneOff) {
            val arr = rawJson.getJSONArray("items")
            for (idx in 0 until arr.length()) arr.getJSONObject(idx).getJSONObject("root").remove("category_one_off")
            assertTrue(!rawJson.toString().contains("category_one_off"))
        }
        return requireNotNull(adapter.fromJson(rawJson.toString()))
    }

    fun assertSqlNullCategoryOneOff(db: AppDatabase, expectedServerIds: List<Long>) {
        val seen = mutableListOf<Long>()
        db.openHelper.readableDatabase.query(
            "SELECT serverId, categoryOneOff FROM expenses WHERE ledgerId = 'family' ORDER BY serverId ASC",
        ).use { cursor ->
            while (cursor.moveToNext()) {
                seen += cursor.getLong(0)
                assertTrue(cursor.isNull(1))
            }
        }
        assertEquals(expectedServerIds, seen)
    }

    suspend fun settleDualVersionConfirmReplay(id: Long, merchant: String, category: String): Long {
        val moshi = Moshi.Builder().add(KotlinJsonAdapterFactory()).build()
        val tokenAdapter = moshi.adapter(ExpenseStateTokenRequest::class.java)
        val payload = ExpenseStateTokenRequest(
            expectedRowVersion = 0L,
            changes = ExpenseUpdateRequest(
                merchant = merchant, category = category, categoryChoice = "manual",
                note = null, expenseTime = null, tags = null, valueScore = null, regretScore = null,
            ),
        )
        val confirmId = outbox.enqueue(
            type = PendingMutationType.ConfirmExpense,
            targetId = "expense:$id",
            payloadJson = tokenAdapter.toJson(payload),
            expectedRowVersion = 4L,
            idempotencyKey = "dual-ver-confirm-$id",
        )
        val cascadedAckId = outbox.enqueue(
            type = PendingMutationType.AcknowledgeItemsMismatch,
            targetId = "expense:$id",
            payloadJson = tokenAdapter.toJson(ExpenseStateTokenRequest(expectedRowVersion = 0L)),
            expectedRowVersion = 4L,
            idempotencyKey = "dual-ver-ack-$id",
        )
        val receiptV5 = ExpenseConfirmationReceiptDto(
            id = id, publicId = "room-pub-$id", rowVersion = 5L, factRevision = 1L, status = "confirmed",
            amountCents = 2500L, homeCurrency = "CNY", originalCurrencyCode = "CNY", originalAmountMinor = 2500L,
            exchangeRateToCny = null, exchangeRateDate = null, exchangeRateSource = null,
            merchant = merchant, category = category, confirmedAt = "2026-09-08T08:00:00Z",
        )
        val currentV9 = serverDto(id, merchant, category, categoryOneOff = true, rowVersion = 9L)
            .copy(confirmationReceipt = receiptV5)
        val replayApi = object : ApiService by api {
            override suspend fun confirmExpense(
                id: String, request: ExpenseStateTokenRequest, idempotencyKey: String?,
            ): ExpenseDto = currentV9
        }
        val dispatcher = ConfirmExpenseDispatcher({ replayApi }, tokenAdapter) { _, _ ->
            throw IOException("stream cache unavailable during confirm replay")
        }
        val summary = OutboxDrainEngine(outbox, listOf(dispatcher)).drainOnce()
        assertEquals(1, summary.done)
        val cascadedAck = outbox.observeActiveByTypes(setOf(PendingMutationType.AcknowledgeItemsMismatch))
            .first().single { it.id == cascadedAckId }
        assertEquals(5L, cascadedAck.expectedRowVersion)
        return confirmId
    }

    companion object {
        fun seedReleasedV33StreamDatabase(context: Application, name: String) {
            val schemaFile = sequenceOf(File("schemas"), File("app/schemas"))
                .map { File(it, "com.ticketbox.data.local.AppDatabase/33.json") }.first(File::isFile)
            val schema = JSONObject(schemaFile.readText()).getJSONObject("database")
            val helper = FrameworkSQLiteOpenHelperFactory().create(
                SupportSQLiteOpenHelper.Configuration.builder(context).name(name)
                    .callback(object : SupportSQLiteOpenHelper.Callback(33) {
                        override fun onCreate(db: SupportSQLiteDatabase) = createReleasedSchema(db, schema)
                        override fun onUpgrade(db: SupportSQLiteDatabase, oldVersion: Int, newVersion: Int) = error("unexpected")
                    }).build()
            )
            val insertSql = """INSERT INTO expenses (id,ledgerId,serverId,publicId,amountCents,homeCurrencyCode,
                originalCurrencyCode,originalAmountMinor,fxStatus,merchant,categoryRaw,category,source,duplicateStatus,
                status,expenseTime,createdAt,confirmedAt,updatedAt,rowVersion,streamDate,streamSortTime,streamSortId,
                streamAmountCents,lineageStatus,lineageHomeNetCents) VALUES (?,?,?,?,2500,'CNY','CNY',2500,'ready',?,?,?,
                '手动记账','none','confirmed',?,?,?,?,1,'2026-09-06',?,?,2500,'confirmed',2500)"""
            helper.writableDatabase.apply {
                execSQL(insertSql, arrayOf<Any>(1L, "family", 301L, "room-pub-301", "老茶社", "餐饮", "餐饮",
                    "2026-09-06T07:00:00Z", "2026-09-06T07:00:00Z", "2026-09-06T07:00:00Z", "2026-09-06T07:00:00Z", "2026-09-06T07:00:00Z", 301L))
                execSQL(insertSql, arrayOf<Any>(2L, "family", 302L, "room-pub-302", "独次会所", "商务招待", "商务招待",
                    "2026-09-06T08:00:00Z", "2026-09-06T08:00:00Z", "2026-09-06T08:00:00Z", "2026-09-06T08:00:00Z", "2026-09-06T08:00:00Z", 302L))
            }
            helper.close()
        }

        private fun createReleasedSchema(db: SupportSQLiteDatabase, schema: JSONObject) {
            val entities = schema.getJSONArray("entities")
            for (i in 0 until entities.length()) {
                val ent = entities.getJSONObject(i)
                val tbl = ent.getString("tableName")
                db.execSQL(ent.getString("createSql").replace("\${TABLE_NAME}", tbl))
                val indices = ent.optJSONArray("indices") ?: JSONArray()
                for (j in 0 until indices.length()) {
                    db.execSQL(indices.getJSONObject(j).getString("createSql").replace("\${TABLE_NAME}", tbl))
                }
            }
            val setup = schema.getJSONArray("setupQueries")
            for (i in 0 until setup.length()) db.execSQL(setup.getString(i))
        }
    }
}
