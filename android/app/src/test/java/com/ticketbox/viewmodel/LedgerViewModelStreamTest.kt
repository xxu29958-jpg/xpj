package com.ticketbox.viewmodel

import com.ticketbox.data.repository.DebtActions
import com.ticketbox.data.repository.DebtListPage
import com.ticketbox.data.repository.ReadSnapshot
import com.ticketbox.data.repository.LedgerActions
import com.ticketbox.data.repository.LogicalSessionBinding
import com.ticketbox.data.repository.MonthCalendarFixture
import com.ticketbox.data.repository.calendar
import com.ticketbox.domain.model.BatchApplyResult
import com.ticketbox.domain.model.ConfirmedStreamItem
import com.ticketbox.domain.model.CsvExport
import com.ticketbox.domain.model.DEFAULT_EXPENSE_CATEGORIES
import com.ticketbox.domain.model.Expense
import com.ticketbox.domain.model.ExpenseDraft
import com.ticketbox.domain.model.ExpenseLineageStatus
import com.ticketbox.domain.model.StreamOffset
import com.ticketbox.domain.model.StreamOffsetKind
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.flowOf
import kotlinx.coroutines.test.StandardTestDispatcher
import kotlinx.coroutines.test.TestScope
import kotlinx.coroutines.test.advanceUntilIdle
import kotlinx.coroutines.test.resetMain
import kotlinx.coroutines.test.runCurrent
import kotlinx.coroutines.test.runTest
import kotlinx.coroutines.test.setMain
import java.lang.reflect.Proxy
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertFalse
import kotlin.test.assertTrue

/**
 * Refund/Chargeback/Reversal 纵向片：LedgerViewModel 消费 typed confirmed
 * stream 的行为钉。金额只加 server-owned streamAmountCents（lineage net 永不
 * 进聚合）；选择/批量只达 expense root；月筛选读行自己的 streamDate
 * （offset 按自己的 accounting date 独立入流）。
 */
@OptIn(ExperimentalCoroutinesApi::class)
class LedgerViewModelStreamTest {
    private fun streamTest(block: suspend TestScope.() -> Unit) = runTest {
        val dispatcher = StandardTestDispatcher(testScheduler)
        Dispatchers.setMain(dispatcher)
        try {
            block()
        } finally {
            Dispatchers.resetMain()
        }
    }

    @Test
    fun firstMonthReadSyncsAllRootsAndLocalFiltersQualifyOnlyAffectedPeriodTotals() = streamTest {
        val unknown = rootRow(streamExpense(1, 12000, "超市").copy(tags = "待核对")).copy(streamDate = null)
        val known = rootRow(streamExpense(2, 3000, "地铁").copy(category = "交通"))
        val fake = StreamLedgerActions(listOf(unknown, known))
        val vm = LedgerViewModel(fake, StreamDebtActions())
        vm.setMonthFilter(FIXTURE_STREAM_MONTH)
        advanceUntilIdle()
        assertEquals(listOf(null, null, null), fake.lastSyncFilters)
        assertEquals(1, vm.uiState.value.undatedExpenseCount)
        assertEquals(mapOf<String?, Long?>("CNY" to null), vm.uiState.value.summary.amountsByCurrency)
        vm.setCategoryFilter("交通")
        assertEquals(0, vm.uiState.value.undatedExpenseCount)
        assertEquals(mapOf<String?, Long?>("CNY" to 3000L), vm.uiState.value.summary.amountsByCurrency)
        vm.setCategoryFilter("")
        vm.setTagFilter("different-tag")
        assertEquals(0, vm.uiState.value.undatedExpenseCount)
        vm.setTagFilter("")
        vm.setQuery("地铁")
        assertEquals(0, vm.uiState.value.undatedExpenseCount)
        assertEquals(1, fake.syncReads)
        vm.clearFilters()
        assertEquals(mapOf<String?, Long?>("CNY" to 15000L), vm.uiState.value.summary.amountsByCurrency)
    }

    @Test
    fun missingDateDrillSurvivesLateCalendarAndKeepsTheRootAvailableForFactCorrection() = streamTest {
        val root = streamExpense(id = 1, amountCents = 12000, merchant = "超市")
        val fake = StreamLedgerActions(listOf(rootRow(root).copy(streamDate = null),
            refundRow(publicId = "off-1", root = root, streamDate = "2026-06-02", amountCents = 3000)))
        val binding = LogicalSessionBinding("https://example.test", "owner", "owner", "session", "revision")
        val gate = CompletableDeferred<Unit>()
        val calendars = MonthCalendarFixture(binding).apply {
            this.gate = { gate.await() }
            response = Result.success(calendar(binding))
        }
        val vm = LedgerViewModel(fake, StreamDebtActions(), calendars = calendars)
        runCurrent()
        vm.applyDataQualityFilter(LedgerDataQualityFilter.MissingAccountingDate)
        assertEquals(0, fake.syncReads)
        assertEquals(1, vm.uiState.value.undatedExpenseCount)
        gate.complete(Unit)
        advanceUntilIdle()
        assertEquals("", vm.uiState.value.monthFilter)
        assertEquals(LedgerDataQualityFilter.MissingAccountingDate, vm.uiState.value.dataQualityFilter)
        assertEquals(1, vm.uiState.value.undatedExpenseCount)
        assertEquals(1, fake.undatedReads)
        assertEquals(listOf("expense-1"), vm.uiState.value.items.map { it.rowKey })
        assertEquals(root.id, vm.uiState.value.items.single().root.id)
        assertEquals(mapOf<String?, Long?>("CNY" to 12000L), vm.uiState.value.summary.amountsByCurrency)
        vm.clearFilters()
        advanceUntilIdle()
        assertEquals(2, vm.uiState.value.items.size)
    }

    @Test
    fun summarySumsOnlyServerOwnedStreamContributions() = streamTest {
        val root = streamExpense(id = 1, amountCents = 12000, merchant = "超市")
        val reversedRoot = streamExpense(id = 2, amountCents = 8000, merchant = "误录")
        val fake = StreamLedgerActions(
            listOf(
                rootRow(root),
                refundRow(publicId = "off-1", root = root, streamDate = "2026-05-18", amountCents = 3000),
                rootRow(
                    reversedRoot,
                    streamAmountCents = 0L,
                    lineage = ExpenseLineageStatus.Reversed,
                ),
                reversalRow(publicId = "off-2", root = reversedRoot, streamDate = "2026-05-19"),
            ),
        )
        val vm = LedgerViewModel(fake, StreamDebtActions())
        advanceUntilIdle()
        vm.setMonthFilter(FIXTURE_STREAM_MONTH)
        advanceUntilIdle()

        val state = vm.uiState.value
        assertEquals(4, state.summary.itemCount)
        // 12000 - 3000 + 0 + 0：reversed root 的 gross 8000 与 reversal 事件都
        // 不再贡献；lineageHomeNetCents 绝不进页头聚合。
        assertEquals(mapOf<String?, Long?>("CNY" to 9000L), state.summary.amountsByCurrency)
    }

    @Test
    fun currencyCodeFollowsTheWholeLedgerNotTheVisibleFilter() = streamTest {
        val yuan = streamExpense(id = 1, amountCents = 12000, merchant = "超市")
        val single = LedgerViewModel(
            StreamLedgerActions(listOf(rootRow(yuan), refundRow("off-1", yuan, "2026-05-18", 3000))),
            StreamDebtActions(),
        )
        advanceUntilIdle()
        assertFalse(single.uiState.value.multiCurrencyLedger)

        // A June bill paid in USD: May's list holds only CNY, but the ledger records two currencies.
        val dollars = streamExpense(id = 2, amountCents = 7250, merchant = "订阅").copy(originalCurrencyCodeRaw = "USD")
        val mixed = LedgerViewModel(
            StreamLedgerActions(listOf(rootRow(yuan), rootRow(dollars, streamDate = "2026-06-02"))),
            StreamDebtActions(),
        )
        advanceUntilIdle()
        mixed.setMonthFilter(FIXTURE_STREAM_MONTH)
        advanceUntilIdle()
        assertEquals(mapOf<String?, Long?>("CNY" to 12000L), mixed.uiState.value.summary.amountsByCurrency)
        assertTrue(mixed.uiState.value.multiCurrencyLedger)
    }

    @Test
    fun selectAllAndBatchReachExpenseRootsOnly() = streamTest {
        val root = streamExpense(id = 1, amountCents = 12000, merchant = "超市")
        val other = streamExpense(id = 2, amountCents = 5000, merchant = "地铁")
        val fake = StreamLedgerActions(
            listOf(
                rootRow(root),
                refundRow(publicId = "off-1", root = root, streamDate = "2026-05-18", amountCents = 3000),
                rootRow(other),
            ),
        )
        val vm = LedgerViewModel(fake, StreamDebtActions())
        advanceUntilIdle()
        vm.setMonthFilter(FIXTURE_STREAM_MONTH)
        advanceUntilIdle()

        vm.selectAllVisible()
        // The offset event row contributes no checkbox and no batch target.
        assertEquals(setOf(1L, 2L), vm.uiState.value.selectedIds)

        vm.applyBatchCategory("购物", "统一整理")
        advanceUntilIdle()
        assertEquals(listOf(1L, 2L), fake.lastBatchExpenses.map { it.id })
    }

    @Test
    fun offsetRowFollowsItsOwnStreamDateNotRootMonth() = streamTest {
        val root = streamExpense(id = 1, amountCents = 12000, merchant = "超市")
        val fake = StreamLedgerActions(
            listOf(
                rootRow(root, streamDate = "2026-05-31"),
                refundRow(publicId = "off-1", root = root, streamDate = "2026-06-02", amountCents = 3000),
            ),
        )
        val vm = LedgerViewModel(fake, StreamDebtActions())
        advanceUntilIdle()

        vm.setMonthFilter("2026-06")
        advanceUntilIdle()
        assertEquals(listOf("offset-off-1"), vm.uiState.value.items.map { it.rowKey })

        vm.setMonthFilter(FIXTURE_STREAM_MONTH)
        advanceUntilIdle()
        assertEquals(listOf("expense-1"), vm.uiState.value.items.map { it.rowKey })
    }

    @Test
    fun dataQualityFiltersNeverMatchOffsetRows() = streamTest {
        // Root without an image matches the caliber; its refund event row must not.
        val root = streamExpense(id = 1, amountCents = 12000, merchant = "超市")
        val fake = StreamLedgerActions(
            listOf(
                rootRow(root),
                refundRow(publicId = "off-1", root = root, streamDate = "2026-05-18", amountCents = 3000),
            ),
        )
        val vm = LedgerViewModel(fake, StreamDebtActions())
        advanceUntilIdle()
        vm.setMonthFilter(FIXTURE_STREAM_MONTH)
        advanceUntilIdle()

        vm.applyDataQualityFilter(LedgerDataQualityFilter.ConfirmedWithoutImage)
        advanceUntilIdle()
        assertEquals(listOf("expense-1"), vm.uiState.value.items.map { it.rowKey })
    }
}

private const val FIXTURE_STREAM_MONTH = "2026-05"

private class StreamLedgerActions(
    private val stream: List<ConfirmedStreamItem>,
) : LedgerActions {
    var syncReads = 0
    var lastSyncFilters: List<String?>? = null
    var undatedReads = 0
    var lastBatchExpenses: List<Expense> = emptyList()
        private set

    override fun canModifyLedger(): Boolean = true

    override fun lastConfirmedSyncAt(): String? = "2026-05-17T10:00:00Z"

    override fun observeConfirmed(): Flow<List<Expense>> = flowOf(stream.map { it.root }.distinctBy { it.id })

    override fun observeConfirmedStream(): Flow<List<ConfirmedStreamItem>> = flowOf(stream)

    override suspend fun categories(): Result<List<String>> = Result.success(DEFAULT_EXPENSE_CATEGORIES)

    override suspend fun tags(): Result<List<String>> = Result.success(emptyList())

    override suspend fun months(): Result<List<String>> = Result.success(listOf("2026-05", "2026-06"))

    override suspend fun syncConfirmed(month: String?, category: String?, tag: String?, missingAccountingDate: Boolean): Result<List<Expense>> {
        if (missingAccountingDate) undatedReads += 1
        syncReads += 1
        lastSyncFilters = listOf(month, category, tag)
        return Result.success(stream.map { it.root }.distinctBy { it.id })
    }

    override suspend fun exportConfirmedCsv(month: String?, category: String?, tag: String?): Result<CsvExport> =
        Result.success(CsvExport("ledger.csv", ByteArray(0)))

    override suspend fun createManualExpense(
        draft: ExpenseDraft,
        expectedBinding: com.ticketbox.data.repository.LogicalSessionBinding?,
    ): Result<Expense> =
        Result.failure(UnsupportedOperationException("manual create not used in stream tests"))

    override suspend fun applyConfirmedBatch(
        expenses: List<Expense>,
        category: String?,
        tags: String?,
        reason: String,
    ): Result<BatchApplyResult> {
        lastBatchExpenses = expenses
        return Result.success(
            BatchApplyResult(
                requested = expenses.size,
                updated = expenses.size,
                skippedNotFound = 0,
                skippedNotConfirmed = 0,
            ),
        )
    }
}

private class StreamDebtActions : DebtActions by unsupportedStreamDebtActions() {
    override fun canModifyLedger(): Boolean = true

    override suspend fun listDebts(lens: com.ticketbox.domain.model.DebtListLens, expectedBinding: com.ticketbox.data.repository.LogicalSessionBinding?): Result<ReadSnapshot<DebtListPage>> =
        Result.success(debtReadSnapshot(DebtListPage(debts = emptyList(), ledgerHomeCurrencyCode = "CNY")))
}

@Suppress("UNCHECKED_CAST")
private fun unsupportedStreamDebtActions(): DebtActions = Proxy.newProxyInstance(
    DebtActions::class.java.classLoader,
    arrayOf(DebtActions::class.java),
) { _, method, _ ->
    when (method.name) {
        "toString" -> "UnsupportedStreamDebtActions"
        "observeReadAccessDenials" -> kotlinx.coroutines.flow.emptyFlow<com.ticketbox.data.repository.SnapshotAccessDenial>()
        "observeResourceDenials" -> kotlinx.coroutines.flow.emptyFlow<com.ticketbox.data.repository.DebtReadResourceDenial>()
        else -> throw UnsupportedOperationException(method.name)
    }
} as DebtActions

private fun streamExpense(id: Long, amountCents: Long, merchant: String): Expense = Expense(
    id = id,
    publicId = "exp-$id",
    amountCents = amountCents,
    merchant = merchant,
    category = "餐饮",
    note = null,
    source = "manual",
    imagePath = null,
    thumbnailPath = null,
    imageHash = null,
    rawText = null,
    confidence = null,
    duplicateStatus = "none",
    duplicateOfId = null,
    duplicateReason = null,
    tags = null,
    valueScore = null,
    regretScore = null,
    status = "confirmed",
    expenseTime = "2026-05-17T08:00:00Z",
    createdAt = "2026-05-17T08:00:00Z",
    updatedAt = "2026-05-17T08:00:00Z",
    rowVersion = 1L,
    confirmedAt = "2026-05-17T08:01:00Z",
    rejectedAt = null,
    homeCurrencyCode = "CNY",
)

private fun rootRow(
    root: Expense,
    streamDate: String = "2026-05-17",
    streamAmountCents: Long = root.amountCents ?: 0L,
    lineage: ExpenseLineageStatus = ExpenseLineageStatus.Confirmed,
) = ConfirmedStreamItem.ExpenseRow(
    streamDate = streamDate,
    streamAmountCents = streamAmountCents,
    root = root,
    lineageStatus = lineage,
    lineageHomeNetCents = streamAmountCents,
)

private fun refundRow(
    publicId: String,
    root: Expense,
    streamDate: String,
    amountCents: Long,
) = offsetRow(
    root = root,
    streamDate = streamDate,
    streamAmountCents = -amountCents,
    lineage = ExpenseLineageStatus.PartiallyRefunded,
    offset = streamOffset(publicId, StreamOffsetKind.Refund, amountCents),
)

private fun reversalRow(
    publicId: String,
    root: Expense,
    streamDate: String,
) = offsetRow(
    root = root,
    streamDate = streamDate,
    streamAmountCents = 0L,
    lineage = ExpenseLineageStatus.Reversed,
    offset = streamOffset(publicId, StreamOffsetKind.Reversal, amountCents = 0L),
)

private fun offsetRow(
    root: Expense,
    streamDate: String,
    streamAmountCents: Long,
    lineage: ExpenseLineageStatus,
    offset: StreamOffset,
) = ConfirmedStreamItem.OffsetRow(
    streamDate = streamDate,
    streamAmountCents = streamAmountCents,
    root = root,
    lineageStatus = lineage,
    lineageHomeNetCents = 0L,
    offset = offset,
)

private fun streamOffset(
    publicId: String,
    kind: StreamOffsetKind,
    amountCents: Long,
): StreamOffset = StreamOffset(
    publicId = publicId,
    kind = kind,
    amountCents = amountCents,
    originalAmountMinor = amountCents,
    originalCurrencyCode = "CNY",
    homeCurrencyCode = "CNY",
    category = "餐饮",
)
