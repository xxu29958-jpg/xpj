package com.ticketbox.viewmodel

import com.ticketbox.R
import com.ticketbox.data.repository.DebtActions
import com.ticketbox.data.repository.DebtListPage
import com.ticketbox.data.repository.ReadSnapshot
import com.ticketbox.data.repository.LedgerActions
import com.ticketbox.domain.model.CurrencyCode
import com.ticketbox.domain.model.BatchApplyResult
import com.ticketbox.domain.model.ConfirmedStreamItem
import com.ticketbox.domain.model.CsvExport
import com.ticketbox.domain.model.DEFAULT_EXPENSE_CATEGORIES
import com.ticketbox.domain.model.Expense
import com.ticketbox.domain.model.ExpenseDraft
import com.ticketbox.domain.model.ExpenseAccountingTime
import com.ticketbox.domain.model.ExpenseLineageStatus
import com.ticketbox.domain.model.MessageTone
import com.ticketbox.domain.model.RecentMerchant
import com.ticketbox.domain.model.UiText
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.async
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.flowOf
import kotlinx.coroutines.flow.MutableStateFlow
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
import kotlin.test.assertNotNull
import kotlin.test.assertNull
import kotlin.test.assertTrue

@OptIn(ExperimentalCoroutinesApi::class)
private fun ledgerTest(block: suspend TestScope.() -> Unit) = runTest {
    val dispatcher = StandardTestDispatcher(testScheduler)
    Dispatchers.setMain(dispatcher)
    try {
        block()
    } finally {
        Dispatchers.resetMain()
    }
}

@OptIn(ExperimentalCoroutinesApi::class)
class LedgerExportViewModelTest {
    @Test
    fun exportRetainsDownloadedFileUntilDestinationReturns() = ledgerTest {
        val fake = FakeLedgerActions(
            expenses = listOf(expense(id = 1, amountCents = 1200, category = "餐饮", merchant = "早餐店")),
        )
        val vm = LedgerViewModel(fake, CapabilityDebtActions())
        advanceUntilIdle()
        vm.setMonthFilter(FIXTURE_MONTH)
        advanceUntilIdle()

        vm.exportCsv()
        advanceUntilIdle()
        val downloaded = assertNotNull(vm.uiState.value.exportFile)
        assertFalse(vm.uiState.value.exportDestinationPending)
        vm.exportLaunchHandled()

        // The recreated route must obtain the original bytes from its retained VM.
        assertEquals(downloaded, assertNotNull(vm.uiState.value.exportFile))
        assertTrue(vm.uiState.value.exportDestinationPending)
        vm.exportCsv()
        advanceUntilIdle()
        assertEquals(1, fake.exportCallCount, "An open save picker must not replace the file")
    }

    @Test
    fun exportSettlementReleasesFileAndReportsTheActualOutcome() = ledgerTest {
        val cases = listOf(
            Triple(LedgerExportOutcome.Saved, R.string.ledger_msg_export_succeeded, MessageTone.Success),
            Triple(LedgerExportOutcome.Cancelled, R.string.ledger_msg_export_cancelled, MessageTone.Info),
            Triple(LedgerExportOutcome.Failed, R.string.ledger_msg_export_failed, MessageTone.Danger),
        )
        for ((outcome, message, tone) in cases) {
            val fake = FakeLedgerActions(
                expenses = listOf(expense(id = 1, amountCents = 1200, category = "餐饮", merchant = "早餐店")),
            )
            val vm = LedgerViewModel(fake, CapabilityDebtActions())
            advanceUntilIdle()
            vm.setMonthFilter(FIXTURE_MONTH)
            advanceUntilIdle()
            vm.exportCsv()
            advanceUntilIdle()
            vm.exportLaunchHandled()

            vm.exportFinished(outcome)

            assertNull(vm.uiState.value.exportFile)
            assertFalse(vm.uiState.value.exportDestinationPending)
            assertEquals(UiText.res(message), vm.uiState.value.message)
            assertEquals(tone, vm.uiState.value.messageTone)
            vm.exportCsv()
            advanceUntilIdle()
            assertEquals(2, fake.exportCallCount, "Every settled outcome allows a fresh attempt")
        }
    }

}

@OptIn(ExperimentalCoroutinesApi::class)
class LedgerViewModelTest {
    @Test
    fun slowCalendarCannotReplaceAnExplicitLedgerDrillOrAllMonths() = ledgerTest {
        val binding = com.ticketbox.data.repository.LogicalSessionBinding("https://example.test", "owner", "owner", "session", "revision")
        val gate = kotlinx.coroutines.CompletableDeferred<Unit>()
        val calendars = com.ticketbox.data.repository.MonthCalendarFixture(binding).apply { this.gate = { gate.await() } }
        val vm = LedgerViewModel(FakeLedgerActions(expenses = emptyList()), CapabilityDebtActions(), calendars = calendars)
        runCurrent()
        vm.applyDrillFilter("2024-02", "餐饮")
        gate.complete(Unit)
        advanceUntilIdle()
        assertEquals("2024-02", vm.uiState.value.monthFilter)
        vm.clearFilters()
        vm.sync()
        advanceUntilIdle()
        assertEquals("", vm.uiState.value.monthFilter)
        assertEquals(1, calendars.refreshes)
    }

    @Test
    fun derivesSummaryFromFilteredItemsAndKeepsViewModeInState() = ledgerTest {
        val fake = FakeLedgerActions(
            expenses = listOf(
                expense(id = 1, amountCents = 1200, category = "餐饮", merchant = "早餐店"),
                expense(id = 2, amountCents = 3000, category = "交通", merchant = "地铁"),
            ),
        )
        val vm = LedgerViewModel(fake, CapabilityDebtActions())
        advanceUntilIdle()

        // LedgerViewModel.monthFilter defaults to YearMonth.now() — pin to the
        // fixture's month so this test is date-independent (otherwise it would
        // pass in May 2026 and start failing in June when "2026-06" doesn't
        // match the fixture's "2026-05" expenseTime).
        vm.setMonthFilter(FIXTURE_MONTH)
        vm.setViewMode(LedgerViewMode.Table)
        advanceUntilIdle()

        val state = vm.uiState.value
        assertEquals(LedgerViewMode.Table, state.viewMode)
        assertEquals(2, state.summary.itemCount)
        assertEquals(mapOf<String?, Long?>("CNY" to 4200L), state.summary.amountsByCurrency)
        assertTrue(state.filter.hasFilters)
    }

    @Test
    fun filtersItemsAndExposesFilterUi() = ledgerTest {
        val fake = FakeLedgerActions(
            expenses = listOf(
                expense(id = 1, amountCents = 1200, category = "餐饮", merchant = "早餐店"),
                expense(id = 2, amountCents = 3000, category = "交通", merchant = "地铁"),
            ),
        )
        val vm = LedgerViewModel(fake, CapabilityDebtActions())
        advanceUntilIdle()

        // Same date-rollover guard as above.
        vm.setMonthFilter(FIXTURE_MONTH)
        vm.setCategoryFilter("餐饮")
        vm.setQuery("早餐")
        advanceUntilIdle()

        val state = vm.uiState.value
        assertEquals(listOf(1L), state.items.map { it.root.id })
        assertEquals(mapOf<String?, Long?>("CNY" to 1200L), state.summary.amountsByCurrency)
        assertTrue(state.filter.hasFilters)
        assertEquals("餐饮", state.filter.categoryFilter)
        assertEquals("早餐", state.filter.query)
    }

    @Test
    fun applyDrillFilterSetsMonthAndCategoryAtomicallyAndClearsTagQuery() = ledgerTest {
        // §三报表钻取:一次性落位(月, 分类),同时清 tag/query——残留旧搜索词会让
        // 明细对不上统计数字。
        val fake = FakeLedgerActions(
            expenses = listOf(
                expense(id = 1, amountCents = 1200, category = "餐饮", merchant = "早餐店"),
                expense(id = 2, amountCents = 3000, category = "交通", merchant = "地铁"),
            ),
        )
        val vm = LedgerViewModel(fake, CapabilityDebtActions())
        advanceUntilIdle()
        vm.setTagFilter("旅行")
        vm.setQuery("地铁")
        advanceUntilIdle()

        vm.applyDrillFilter(month = FIXTURE_MONTH, category = "餐饮")
        advanceUntilIdle()

        val state = vm.uiState.value
        assertEquals(FIXTURE_MONTH, state.filter.monthFilter)
        assertEquals("餐饮", state.filter.categoryFilter)
        assertEquals("", state.filter.tagFilter)
        assertEquals("", state.filter.query)
        assertEquals(listOf(1L), state.items.map { it.root.id })
    }

    @Test
    fun taggedCategoryDrillReplacesStaleFiltersAndKeepsOnlyTheReportFacts() = ledgerTest {
        val fake = FakeLedgerActions(expenses = listOf(
            expense(id = 1, amountCents = 1200, category = "餐饮", merchant = "旅行餐饮", tags = "旅行"),
            expense(id = 2, amountCents = 800, category = "餐饮", merchant = "日常餐饮", tags = "日常"),
            expense(id = 3, amountCents = 400, category = "交通", merchant = "旅行交通", tags = "旅行"),
        ))
        val vm = LedgerViewModel(fake, CapabilityDebtActions())
        advanceUntilIdle()
        vm.applyDataQualityFilter(LedgerDataQualityFilter.ConfirmedWithoutImage)
        vm.setTagFilter("日常")
        vm.setQuery("旧搜索")

        vm.applyDrillFilter(month = FIXTURE_MONTH, category = "餐饮", tag = "旅行")
        advanceUntilIdle()

        val state = vm.uiState.value
        assertEquals(listOf(1L), state.items.map { it.root.id })
        assertEquals(mapOf<String?, Long?>("CNY" to 1200L), state.summary.amountsByCurrency)
        assertEquals("旅行", state.filter.tagFilter)
        assertEquals("", state.filter.query)
        assertNull(state.filter.dataQualityFilter)
    }

    @Test
    fun exposesRecentMerchantsFromFullConfirmedCacheNewestFirst() = ledgerTest {
        val fake = FakeLedgerActions(
            expenses = listOf(
                expense(id = 1, amountCents = 1200, category = "餐饮", merchant = "早餐店")
                    .copy(expenseTime = "2026-05-01T08:00:00Z"),
                expense(id = 2, amountCents = 3000, category = "交通", merchant = "地铁")
                    .copy(expenseTime = "2026-05-09T08:00:00Z"),
                // Same merchant as #1 but newer + different category: the newest
                // occurrence supplies the slot and its category.
                expense(id = 3, amountCents = 1500, category = "夜宵", merchant = "早餐店")
                    .copy(expenseTime = "2026-05-10T08:00:00Z"),
            ),
        )
        val vm = LedgerViewModel(fake, CapabilityDebtActions())
        advanceUntilIdle()

        // Recent merchants come from the WHOLE confirmed cache, independent of
        // the active month filter — narrowing the list mustn't drop suggestions.
        vm.setMonthFilter("2026-01")
        advanceUntilIdle()

        assertEquals(
            listOf(
                RecentMerchant(merchant = "早餐店", category = "夜宵"),
                RecentMerchant(merchant = "地铁", category = "交通"),
            ),
            vm.uiState.value.recentMerchants,
        )
    }

    // ADR-0042 Slice C — multi-select + batch edit -------------------------

    @Test
    fun selectionModeTracksToggleAndSelectAll() = ledgerTest {
        val fake = FakeLedgerActions(
            expenses = listOf(
                expense(id = 1, amountCents = 1200, category = "餐饮", merchant = "早餐店"),
                expense(id = 2, amountCents = 3000, category = "交通", merchant = "地铁"),
            ),
        )
        val vm = LedgerViewModel(fake, CapabilityDebtActions())
        advanceUntilIdle()
        vm.setMonthFilter(FIXTURE_MONTH)
        advanceUntilIdle()

        vm.enterSelection(1)
        assertTrue(vm.uiState.value.selectionMode)
        assertEquals(setOf(1L), vm.uiState.value.selectedIds)

        vm.toggleSelected(2)
        assertEquals(setOf(1L, 2L), vm.uiState.value.selectedIds)
        vm.toggleSelected(1)
        assertEquals(setOf(2L), vm.uiState.value.selectedIds)

        vm.selectAllVisible()
        assertEquals(setOf(1L, 2L), vm.uiState.value.selectedIds)

        vm.exitSelection()
        assertTrue(!vm.uiState.value.selectionMode)
        assertEquals(emptySet(), vm.uiState.value.selectedIds)
    }

    @Test
    fun manualCreateSuccessFlipsDoneForTheSheetToClose() = ledgerTest {
        val binding = com.ticketbox.data.repository.LogicalSessionBinding("https://example.test", "owner", "owner", "session", "revision")
        for (response in listOf(Result.failure(java.io.IOException("offline")), Result.success(null))) {
            val calendars = com.ticketbox.data.repository.MonthCalendarFixture(binding).apply { this.response = response }
            val fake = FakeLedgerActions(
                expenses = listOf(expense(id = 1, amountCents = 1200, category = "餐饮", merchant = "A")),
            )
            val vm = LedgerViewModel(fake, CapabilityDebtActions(), calendars = calendars)
            advanceUntilIdle()
            assertFalse(vm.uiState.value.monthReady)
            assertEquals(0, fake.syncCallCount)

            vm.createManualExpense(manualDraft())
            advanceUntilIdle()

            val state = vm.uiState.value
            val created = assertNotNull(state.manualCreateResult)
            assertNull(state.manualCreateError)
            assertEquals(UiText.res(R.string.ledger_msg_manual_saved), state.message)
            assertEquals(MessageTone.Success, state.messageTone)
            assertTrue(state.monthReady)
            assertEquals(FIXTURE_MONTH, state.monthFilter)
            assertTrue(state.items.any { it.root.id == created.id })
            assertFalse(state.syncing)

            vm.manualCreateSettled()
            assertNull(vm.uiState.value.manualCreateResult)
            val syncGate = CompletableDeferred<Unit>()
            fake.syncGate = syncGate
            vm.sync()
            runCurrent()
            assertTrue(vm.uiState.value.syncing)
            assertEquals(1, fake.syncCallCount)
            vm.createManualExpense(manualDraft())
            runCurrent()
            assertTrue(vm.uiState.value.syncing, "Saving a row must not finish the independent stream sync")
            assertTrue(vm.uiState.value.items.any { it.root.id == vm.uiState.value.manualCreateResult?.id })
            syncGate.complete(Unit)
            advanceUntilIdle()
            assertTrue(vm.uiState.value.syncedInCurrentSession)
            assertEquals(1, calendars.refreshes)
        }
    }

    @Test
    fun manualCreateOfflineSuccessShowsQueuedTruth() = ledgerTest {
        val binding = com.ticketbox.data.repository.LogicalSessionBinding("https://example.test", "owner", "owner", "session", "revision")
        val calendarGate = CompletableDeferred<Unit>()
        val calendars = com.ticketbox.data.repository.MonthCalendarFixture(binding).apply {
            gate = { calendarGate.await() }
            response = Result.success(com.ticketbox.data.repository.calendar(binding))
        }
        val fake = FakeLedgerActions(
            expenses = listOf(expense(id = 1, amountCents = 1200, category = "餐饮", merchant = "A")),
            manualCreate = ManualCreateBehavior(pendingSync = true),
        )
        val vm = LedgerViewModel(fake, CapabilityDebtActions(), calendars = calendars)
        runCurrent()
        assertFalse(vm.uiState.value.monthReady)
        assertTrue(vm.uiState.value.syncing)

        vm.createManualExpense(manualDraft())
        runCurrent()

        val state = vm.uiState.value
        val created = assertNotNull(state.manualCreateResult)
        assertEquals(UiText.res(R.string.ledger_msg_manual_saved_offline), state.message)
        assertEquals(MessageTone.Info, state.messageTone)
        assertTrue(created.pendingSync)
        assertTrue(created.id < 0)
        assertTrue(state.monthReady)
        assertEquals(FIXTURE_MONTH, state.monthFilter)
        assertTrue(state.items.any { it.root.id == created.id && it.root.pendingSync })
        assertFalse(state.syncing)
        vm.sync()
        runCurrent()
        assertEquals(1, fake.syncCallCount)
        assertTrue(vm.uiState.value.syncedInCurrentSession)
        calendarGate.complete(Unit)
        advanceUntilIdle()
        assertEquals(FIXTURE_MONTH, vm.uiState.value.monthFilter)
        assertTrue(vm.uiState.value.items.any { it.root.id == created.id })
        assertEquals(1, calendars.refreshes)
        assertEquals(1, fake.syncCallCount)
    }

    @Test
    fun ledgerCurrencyResolvesFromEnvelopeCapability() = ledgerTest {
        // R13-6：手记初始币种取列表信封 capability（R6 同源）—— JPY 账本解析为 JPY，
        // 不再恒落 CNY 默认（JPY 安装速记 FX 静默放大的根因）。
        val debts = CapabilityDebtActions(
            page = DebtListPage(debts = emptyList(), ledgerHomeCurrencyCode = "JPY"),
        )
        val vm = LedgerViewModel(FakeLedgerActions(expenses = emptyList()), debts)
        advanceUntilIdle()

        assertEquals(CurrencyCode.JPY, vm.uiState.value.ledgerCurrency)
    }

    @Test
    fun manualCreateBlockedWhenCapabilityUnresolved() = ledgerTest {
        // R13-6：capability 未知（支持集外）→ 手记禁提交 + sheet 内联明示，repository 不可达。
        val debts = CapabilityDebtActions(
            page = DebtListPage(debts = emptyList(), ledgerHomeCurrencyCode = "ZZZ"),
        )
        val fake = FakeLedgerActions(expenses = emptyList())
        val vm = LedgerViewModel(fake, debts)
        advanceUntilIdle()

        vm.createManualExpense(manualDraft())
        advanceUntilIdle()

        assertEquals(0, fake.manualCreateCallCount)
        assertEquals(
            UiText.res(R.string.currency_unconfirmed_write_blocked),
            vm.uiState.value.manualCreateError,
        )
        assertTrue(vm.uiState.value.manualCreateResult == null)
    }

    @Test
    fun manualCreateFailureKeepsSheetOpenWithInlineError() = ledgerTest {
        val fake = FakeLedgerActions(
            expenses = listOf(expense(id = 1, amountCents = 1200, category = "餐饮", merchant = "A")),
            // No exception message → toUiText falls through to the
            // screen-specific fallback resource asserted below.
            manualCreate = ManualCreateBehavior(failure = RuntimeException()),
        )
        val vm = LedgerViewModel(fake, CapabilityDebtActions())
        advanceUntilIdle()

        vm.createManualExpense(manualDraft())
        advanceUntilIdle()

        val state = vm.uiState.value
        // done must NOT flip (the sheet stays open, preserving the typed
        // form); the failure surfaces through the sheet-inline channel.
        assertTrue(state.manualCreateResult == null)
        assertEquals(UiText.res(R.string.ledger_msg_manual_save_failed), state.manualCreateError)
        assertTrue(!state.creatingManual)

        vm.manualCreateSettled()
        assertEquals(null, vm.uiState.value.manualCreateError)
    }

    // 8.4 — first-sync skeleton signal (pure LedgerUiState derivation) ------

    @Test
    fun isFirstSyncOnlyWhenEmptyAndSyncingAndNeverSyncedBefore() {
        // Fresh install: no cache, sync in flight, no prior sync timestamp.
        assertTrue(
            LedgerUiState(items = emptyList(), syncing = true, lastSyncAt = null).isFirstSync,
        )
    }

    @Test
    fun isFirstSyncFalseOncePreviouslySynced() {
        // Returning user (lastSyncAt set) refreshing an empty month: this is a
        // genuine empty state / pull-to-refresh, NOT the first-sync skeleton.
        assertFalse(
            LedgerUiState(
                items = emptyList(),
                syncing = true,
                lastSyncAt = "2026-05-17T10:00:00Z",
            ).isFirstSync,
        )
        assertFalse(
            LedgerUiState(
                items = emptyList(),
                syncing = true,
                syncedInCurrentSession = true,
            ).isFirstSync,
        )
    }

    @Test
    fun isFirstSyncFalseWhenItemsPresentOrNotSyncing() {
        // Has cached items while first sync runs → show the cache, not a skeleton.
        assertFalse(
            LedgerUiState(
                items = listOf(expense(id = 1, amountCents = 1200, category = "餐饮", merchant = "A").toStreamRow()),
                syncing = true,
                lastSyncAt = null,
            ).isFirstSync,
        )
        // Idle + empty + never synced (e.g. first sync failed) → empty state, not skeleton.
        assertFalse(
            LedgerUiState(items = emptyList(), syncing = false, lastSyncAt = null).isFirstSync,
        )
    }

    @Test
    fun pageRefreshOnlyCoversUnreadLedger() {
        assertTrue(LedgerUiState(items = emptyList(), syncing = true).showPageRefresh)
        assertFalse(
            LedgerUiState(
                items = listOf(expense(id = 1, amountCents = 1200, category = "餐饮", merchant = "A").toStreamRow()),
                syncing = true,
            ).showPageRefresh,
        )
        assertFalse(
            LedgerUiState(
                items = emptyList(),
                syncing = true,
                lastSyncAt = "2026-05-17T10:00:00Z",
            ).showPageRefresh,
        )
        assertFalse(
            LedgerUiState(
                items = emptyList(),
                syncing = true,
                syncedInCurrentSession = true,
            ).showPageRefresh,
        )
    }

    @Test
    fun duplicateSyncForSameFiltersIsCoalescedWhileInFlight() = ledgerTest {
        val fake = FakeLedgerActions(expenses = emptyList())
        val syncGate = CompletableDeferred<Unit>()
        fake.syncGate = syncGate

        val vm = LedgerViewModel(fake, CapabilityDebtActions())
        vm.setMonthFilter(FIXTURE_MONTH)
        runCurrent()
        assertEquals(1, fake.syncCallCount)

        vm.sync()
        runCurrent()
        assertEquals(1, fake.syncCallCount)

        syncGate.complete(Unit)
        advanceUntilIdle()
        vm.sync()
        advanceUntilIdle()
        assertEquals(2, fake.syncCallCount)
    }

    @Test
    fun monthsLoadStateSeparatesLoadingAndLoaded() = ledgerTest {
        val monthGate = CompletableDeferred<Unit>()
        val fake = FakeLedgerActions(expenses = emptyList()).apply {
            this.monthGate = monthGate
            monthResult = Result.success(listOf("2026-07", "2026-06"))
        }

        val vm = LedgerViewModel(fake, CapabilityDebtActions())
        runCurrent()

        assertEquals(LedgerMonthsLoadState.Loading, vm.uiState.value.monthsLoadState)
        assertEquals(emptyList(), vm.uiState.value.months)

        monthGate.complete(Unit)
        advanceUntilIdle()

        assertEquals(LedgerMonthsLoadState.Loaded, vm.uiState.value.monthsLoadState)
        assertEquals(listOf("2026-07", "2026-06"), vm.uiState.value.months)
    }

    @Test
    fun monthsInitialFailureDoesNotLookLoadedEmpty() = ledgerTest {
        val fake = FakeLedgerActions(expenses = emptyList()).apply {
            monthResult = Result.failure(RuntimeException("months offline"))
        }

        val vm = LedgerViewModel(fake, CapabilityDebtActions())
        advanceUntilIdle()

        assertEquals(LedgerMonthsLoadState.Failed, vm.uiState.value.monthsLoadState)
        assertEquals(emptyList(), vm.uiState.value.months)
    }

    @Test
    fun monthsRefreshFailureKeepsReadableMonths() = ledgerTest {
        val fake = FakeLedgerActions(
            expenses = listOf(expense(id = 1, amountCents = 1200, category = "餐饮", merchant = "A")),
        ).apply {
            monthResult = Result.success(listOf("2026-05"))
        }
        val vm = LedgerViewModel(fake, CapabilityDebtActions())
        advanceUntilIdle()
        assertEquals(LedgerMonthsLoadState.Loaded, vm.uiState.value.monthsLoadState)

        fake.monthResult = Result.failure(RuntimeException("months offline"))
        vm.createManualExpense(manualDraft())
        advanceUntilIdle()

        assertEquals(LedgerMonthsLoadState.Failed, vm.uiState.value.monthsLoadState)
        assertEquals(listOf("2026-05"), vm.uiState.value.months)
    }

    @Test
    fun exportCsvRefusesWhileDataQualityFilterActive() = ledgerTest {
        // The export endpoint only scopes by month/category/tag — under the
        // client-side data-quality filter an export would silently dump the
        // unfiltered scope, so the VM refuses with an explanation instead.
        val fake = FakeLedgerActions(
            expenses = listOf(expense(id = 1, amountCents = 1200, category = "未分类", merchant = "A")),
        )
        val vm = LedgerViewModel(fake, CapabilityDebtActions())
        advanceUntilIdle()

        vm.applyDataQualityFilter(LedgerDataQualityFilter.MissingCategory)
        advanceUntilIdle()
        vm.exportCsv()
        advanceUntilIdle()

        val state = vm.uiState.value
        assertEquals(0, fake.exportCallCount)
        assertFalse(state.exporting)
        assertEquals(
            UiText.res(R.string.ledger_msg_export_data_quality_filter_active),
            state.message,
        )
        assertEquals(MessageTone.Info, state.messageTone)
    }

    @Test
    fun confirmedWithoutImageFilterReadsCacheImagePresence() = ledgerTest {
        // The Room cache drops image_path; the filter must read the stored
        // presence column, exactly like the backend's
        // image_path IS NULL OR image_deleted_at IS NOT NULL.
        val fake = FakeLedgerActions(
            expenses = listOf(
                expense(id = 1, amountCents = 1200, category = "餐饮", merchant = "A").copy(hasImage = true),
                expense(id = 2, amountCents = 1300, category = "餐饮", merchant = "B"),
                expense(id = 3, amountCents = 1400, category = "餐饮", merchant = "C")
                    .copy(hasImage = true, imageDeletedAt = "2026-05-01T00:00:00Z"),
            ),
        )
        val vm = LedgerViewModel(fake, CapabilityDebtActions())
        advanceUntilIdle()

        vm.applyDataQualityFilter(LedgerDataQualityFilter.ConfirmedWithoutImage)
        advanceUntilIdle()

        assertEquals(listOf(2L, 3L), vm.uiState.value.items.map { it.root.id })
    }

    @Test
    fun missingCategoryFilterSeesRawServerCategoryThroughNormalization() = ledgerTest {
        // Display-normalized 「其他」 must not hide a server-side blank category,
        // and a raw categorized value must not be misflagged either.
        val fake = FakeLedgerActions(
            expenses = listOf(
                expense(id = 1, amountCents = 1200, category = "其他", merchant = "A").copy(serverCategory = ""),
                expense(id = 2, amountCents = 1300, category = "其他", merchant = "B").copy(serverCategory = "餐饮"),
                expense(id = 3, amountCents = 1400, category = "未分类", merchant = "C"),
            ),
        )
        val vm = LedgerViewModel(fake, CapabilityDebtActions())
        advanceUntilIdle()

        vm.applyDataQualityFilter(LedgerDataQualityFilter.MissingCategory)
        advanceUntilIdle()

        assertEquals(listOf(1L, 3L), vm.uiState.value.items.map { it.root.id })
    }
}

/** Bulk command boundaries, original selection and downstream advice invalidation. */
@OptIn(ExperimentalCoroutinesApi::class)
class LedgerBatchActionsTest {
    @Test
    fun applyBatchCategoryAppliesToSelectedExpenses() = ledgerTest {
        val fake = FakeLedgerActions(
            expenses = listOf(
                expense(id = 1, amountCents = 1200, category = "餐饮", merchant = "早餐店"),
                expense(id = 2, amountCents = 3000, category = "交通", merchant = "地铁"),
            ),
        )
        val vm = LedgerViewModel(fake, CapabilityDebtActions())
        advanceUntilIdle()
        vm.setMonthFilter(FIXTURE_MONTH)
        advanceUntilIdle()

        vm.enterSelection(1)
        vm.toggleSelected(2)
        vm.applyBatchCategory("购物", "统一整理")
        advanceUntilIdle()

        assertEquals(1, fake.batchCallCount)
        assertEquals(setOf(1L, 2L), fake.lastBatchExpenses.map { it.id }.toSet())
        assertEquals("购物", fake.lastBatchCategory)
        assertEquals(null, fake.lastBatchTags)
        // selection clears on success; honest count message (per-clause
        // resourced via Compound now that the ledger surface renders it).
        assertTrue(!vm.uiState.value.selectionMode)
        assertEquals(emptySet(), vm.uiState.value.selectedIds)
        assertEquals(
            UiText.compound(listOf(UiText.res(R.string.ledger_msg_batch_part_updated, 2)), "；"),
            vm.uiState.value.message,
        )
    }

    @Test
    fun applyBatchTagsSendsTagsNotCategory() = ledgerTest {
        val fake = FakeLedgerActions(
            expenses = listOf(expense(id = 1, amountCents = 1200, category = "餐饮", merchant = "早餐店")),
        )
        val vm = LedgerViewModel(fake, CapabilityDebtActions())
        advanceUntilIdle()
        vm.setMonthFilter(FIXTURE_MONTH)
        advanceUntilIdle()

        vm.enterSelection(1)
        vm.applyBatchTags("出差", "统一整理")
        advanceUntilIdle()

        // The category column must NOT be touched by a tags-only batch.
        assertEquals("出差", fake.lastBatchTags)
        assertEquals(null, fake.lastBatchCategory)
    }

    @Test
    fun applyBatchReportsPartialSuccessHonestly() = ledgerTest {
        val fake = FakeLedgerActions(
            expenses = listOf(
                expense(id = 1, amountCents = 1200, category = "餐饮", merchant = "A"),
                expense(id = 2, amountCents = 1200, category = "餐饮", merchant = "B"),
                expense(id = 3, amountCents = 1200, category = "餐饮", merchant = "C"),
            ),
            batchResult = BatchApplyResult(requested = 3, updated = 1, skippedNotFound = 1, skippedNotConfirmed = 1),
        )
        val vm = LedgerViewModel(fake, CapabilityDebtActions())
        advanceUntilIdle()
        vm.setMonthFilter(FIXTURE_MONTH)
        advanceUntilIdle()

        vm.selectAllVisible()
        vm.applyBatchCategory("购物", "统一整理")
        advanceUntilIdle()

        // Per-clause resourced parts joined by Compound (ADR-0044): the
        // ledger surface now renders state.message, so the clauses must be
        // UiText.Res, not a pre-resolved Raw string.
        assertEquals(
            UiText.compound(
                listOf(
                    UiText.res(R.string.ledger_msg_batch_part_updated, 1),
                    UiText.res(R.string.ledger_msg_batch_part_skipped_not_found, 1),
                    UiText.res(R.string.ledger_msg_batch_part_skipped_not_confirmed, 1),
                ),
                "；",
            ),
            vm.uiState.value.message,
        )
    }

    @Test
    fun applyBatchSetsBatchDoneOnSuccessThenSettleClears() = ledgerTest {
        // batchDone is the one-shot signal the screen uses to close the sheet AFTER
        // the batch resolves (not eagerly) — set on success, cleared by batchSettled.
        val fake = FakeLedgerActions(
            expenses = listOf(expense(id = 1, amountCents = 1200, category = "餐饮", merchant = "A")),
        )
        val vm = LedgerViewModel(fake, CapabilityDebtActions())
        advanceUntilIdle()
        vm.setMonthFilter(FIXTURE_MONTH)
        advanceUntilIdle()

        vm.enterSelection(1)
        vm.applyBatchCategory("购物", "统一整理")
        advanceUntilIdle()

        assertTrue(vm.uiState.value.batchDone)
        vm.batchSettled()
        assertTrue(!vm.uiState.value.batchDone)
    }

    @Test
    fun applyBatchFailureKeepsTheOriginalFormAndSelection() = ledgerTest {
        // The error is visible inside the original form, so failure must not dismiss its inputs.
        val fake = FakeLedgerActions(
            expenses = listOf(expense(id = 1, amountCents = 1200, category = "餐饮", merchant = "A")),
            batchFailure = RuntimeException("offline"),
        )
        val vm = LedgerViewModel(fake, CapabilityDebtActions())
        advanceUntilIdle()
        vm.setMonthFilter(FIXTURE_MONTH)
        advanceUntilIdle()

        vm.enterSelection(1)
        vm.applyBatchCategory("购物", "统一整理")
        advanceUntilIdle()

        assertTrue(!vm.uiState.value.batchDone)
        assertTrue(vm.uiState.value.selectionMode)
        assertEquals(setOf(1L), vm.uiState.value.selectedIds)
        assertEquals(listOf(1L), vm.uiState.value.selectedExpenses.map { it.id })
        // Pin the specific failure copy (toUiText carries the throwable message), not just non-null,
        // so a wrong/stale message resource on the failure arm is caught.
        assertEquals(UiText.raw("offline"), vm.uiState.value.message)
    }

    @Test
    fun applyBatchIgnoresReentryWhileInFlight() = ledgerTest {
        // Double-launch guard: a second apply while the first batch is in-flight must be ignored
        // (otherwise the second fan-out captures the same rowVersions and reports spurious OCC
        // failures). applyingBatch is set synchronously before the launch so the guard is effective.
        val gate = CompletableDeferred<Unit>()
        val fake = FakeLedgerActions(
            expenses = listOf(expense(id = 1, amountCents = 1200, category = "餐饮", merchant = "A")),
            batchGate = gate,
        )
        val vm = LedgerViewModel(fake, CapabilityDebtActions())
        advanceUntilIdle()
        vm.setMonthFilter(FIXTURE_MONTH)
        advanceUntilIdle()

        vm.enterSelection(1)
        vm.applyBatchCategory("购物", "统一整理") // launches; applyingBatch=true synchronously, awaits the gate
        runCurrent()
        assertTrue(vm.uiState.value.applyingBatch)

        vm.applyBatchCategory("购物", "统一整理") // re-entry while in-flight → guard returns, no second launch
        runCurrent()

        gate.complete(Unit)
        advanceUntilIdle()
        // Exactly one batch ran despite the second tap.
        assertEquals(1, fake.batchCallCount)
    }

    @Test
    fun applyBatchBlockedWhenReadOnly() = ledgerTest {
        val fake = FakeLedgerActions(
            expenses = listOf(expense(id = 1, amountCents = 1200, category = "餐饮", merchant = "A")),
            canModify = false,
        )
        val vm = LedgerViewModel(fake, CapabilityDebtActions())
        advanceUntilIdle()
        vm.setMonthFilter(FIXTURE_MONTH)
        advanceUntilIdle()

        vm.enterSelection(1)
        vm.applyBatchCategory("购物", "统一整理")
        advanceUntilIdle()

        assertEquals(0, fake.batchCallCount)
        assertEquals(UiText.res(R.string.common_readonly_ledger), vm.uiState.value.message)
    }

    @Test
    fun applyBatchWithoutSelectionPrompts() = ledgerTest {
        val fake = FakeLedgerActions(
            expenses = listOf(expense(id = 1, amountCents = 1200, category = "餐饮", merchant = "A")),
        )
        val vm = LedgerViewModel(fake, CapabilityDebtActions())
        advanceUntilIdle()
        vm.setMonthFilter(FIXTURE_MONTH)
        advanceUntilIdle()

        vm.applyBatchCategory("购物", "统一整理")
        advanceUntilIdle()

        assertEquals(0, fake.batchCallCount)
        assertEquals(UiText.res(R.string.ledger_msg_batch_no_selection), vm.uiState.value.message)
        assertFalse(vm.uiState.value.batchDone)

        // One selected record is no longer in the cache. Never change only the remaining record.
        vm.enterSelection(1)
        vm.toggleSelected(2)
        vm.applyBatchCategory("购物", "统一整理")
        advanceUntilIdle()
        assertEquals(0, fake.batchCallCount)
        assertEquals(setOf(1L, 2L), vm.uiState.value.selectedIds)
        assertEquals(UiText.res(R.string.ledger_bulk_selection_unavailable), vm.uiState.value.message)
        assertFalse(vm.uiState.value.batchDone)
    }

    @Test
    fun selectAllVisibleRespectsActiveFilter() = ledgerTest {
        val fake = FakeLedgerActions(
            expenses = listOf(
                expense(id = 1, amountCents = 1200, category = "餐饮", merchant = "早餐店"),
                expense(id = 2, amountCents = 3000, category = "交通", merchant = "地铁"),
            ),
        )
        val vm = LedgerViewModel(fake, CapabilityDebtActions())
        advanceUntilIdle()
        vm.setMonthFilter(FIXTURE_MONTH)
        vm.setCategoryFilter("餐饮")
        advanceUntilIdle()

        vm.selectAllVisible()
        // Only the visible (filtered) row is selected — not the whole dataset.
        assertEquals(setOf(1L), vm.uiState.value.selectedIds)
    }

    @Test
    fun selectedHaveTagsTracksFullSelectionNotFilteredView() = ledgerTest {
        val fake = FakeLedgerActions(
            expenses = listOf(
                expense(id = 1, amountCents = 1200, category = "餐饮", merchant = "早餐店", tags = "出差"),
                expense(id = 2, amountCents = 3000, category = "交通", merchant = "地铁"),
            ),
        )
        val vm = LedgerViewModel(fake, CapabilityDebtActions())
        advanceUntilIdle()
        vm.setMonthFilter(FIXTURE_MONTH)
        advanceUntilIdle()

        vm.enterSelection(1)
        assertTrue(vm.uiState.value.selectedHaveTags)

        // Narrow the filter so the tagged row leaves the visible list — the
        // replace-gate flag must stay true (keyed off allConfirmed, not the
        // filtered view), so the destructive-replace confirm can't be bypassed.
        vm.setCategoryFilter("交通")
        advanceUntilIdle()
        assertTrue(vm.uiState.value.selectedHaveTags)
        assertEquals(listOf(1L), vm.uiState.value.selectedExpenses.map { it.id })
        assertEquals(listOf(2L), vm.uiState.value.items.map { it.root.id })
    }

    @Test
    fun tagOnlyBatchDoesNotFireAdviceInvalidation() = ledgerTest {
        val fake = FakeLedgerActions(
            expenses = listOf(expense(id = 1, amountCents = 1200, category = "餐饮", merchant = "早餐店")),
        )
        val vm = LedgerViewModel(fake, CapabilityDebtActions())
        var invalidations = 0
        vm.onAdviceInputsChanged = { invalidations += 1 }
        advanceUntilIdle()
        vm.setMonthFilter(FIXTURE_MONTH)
        advanceUntilIdle()

        vm.enterSelection(1)
        vm.applyBatchTags("出差", "统一整理")
        advanceUntilIdle()

        assertEquals(1, fake.batchCallCount)
        assertEquals(0, invalidations)
    }

    @Test
    fun categoryBatchFiresAdviceInvalidation() = ledgerTest {
        val fake = FakeLedgerActions(
            expenses = listOf(expense(id = 1, amountCents = 1200, category = "餐饮", merchant = "早餐店")),
        )
        val vm = LedgerViewModel(fake, CapabilityDebtActions())
        var invalidations = 0
        vm.onAdviceInputsChanged = { invalidations += 1 }
        advanceUntilIdle()
        vm.setMonthFilter(FIXTURE_MONTH)
        advanceUntilIdle()

        vm.enterSelection(1)
        vm.applyBatchCategory("购物", "统一整理")
        advanceUntilIdle()

        assertEquals(1, fake.batchCallCount)
        assertEquals(1, invalidations)
    }
}

// Fixture expenses sit in 2026-05; tests pin monthFilter here so they stay
// passing as the wall-clock moves past that month.
private const val FIXTURE_MONTH = "2026-05"

internal data class ManualCreateBehavior(
    val failure: Throwable? = null,
    val pendingSync: Boolean = false,
    val accountingTime: ExpenseAccountingTime? = null,
)

@OptIn(ExperimentalCoroutinesApi::class)
class LedgerMonthResolutionTest {
    @Test fun unknownDefaultDoesNotPretendToBeAllMonthsAndExplicitAllMonthsStillWorks() = ledgerTest {
        val binding = com.ticketbox.data.repository.LogicalSessionBinding("https://example.test", "owner", "owner", "session", "revision")
        val calendars = com.ticketbox.data.repository.MonthCalendarFixture(binding).apply {
            response = Result.failure(java.io.IOException("offline"))
        }
        val repository = FakeLedgerActions(
            listOf(expense(id = 1, amountCents = 1200, category = "餐饮", merchant = "早餐店")),
            manualCreate = ManualCreateBehavior(accountingTime = ExpenseAccountingTime(precision = "unknown")),
        )
        val vm = LedgerViewModel(repository, CapabilityDebtActions(), calendars = calendars)
        advanceUntilIdle()
        assertFalse(vm.uiState.value.monthReady)
        assertTrue(vm.uiState.value.items.isEmpty())
        assertEquals(0, repository.syncCallCount)
        vm.createManualExpense(manualDraft())
        advanceUntilIdle()
        assertNull(assertNotNull(vm.uiState.value.manualCreateResult).accountingTime?.accountingDate)
        assertFalse(vm.uiState.value.monthReady)
        assertEquals("", vm.uiState.value.monthFilter)
        calendars.response = Result.success(null)
        vm.sync(); advanceUntilIdle()
        assertFalse(vm.uiState.value.monthReady)
        assertFalse(vm.uiState.value.syncing)
        assertNotNull(vm.uiState.value.message)

        val calendarGate = CompletableDeferred<Unit>()
        calendars.gate = { calendarGate.await() }
        calendars.response = Result.success(com.ticketbox.data.repository.calendar(binding))
        vm.sync(); runCurrent()
        vm.createManualExpense(manualDraft()); runCurrent()
        assertFalse(vm.uiState.value.monthReady)
        assertEquals("", vm.uiState.value.monthFilter)
        assertTrue(vm.uiState.value.syncing, "An undated result must leave the pending calendar read in charge")
        calendarGate.complete(Unit)
        advanceUntilIdle()
        assertTrue(vm.uiState.value.monthReady)
        assertTrue(vm.uiState.value.monthFilter.isNotBlank())
        assertTrue(vm.uiState.value.syncedInCurrentSession)
        vm.setMonthFilter("2024-02")
        vm.createManualExpense(manualDraft()); advanceUntilIdle()
        assertEquals("2024-02", vm.uiState.value.monthFilter)
        assertTrue(vm.uiState.value.monthReady)
        vm.setMonthFilter(""); advanceUntilIdle()
        assertTrue(vm.uiState.value.monthReady)
        assertEquals(4, vm.uiState.value.items.size)
        assertEquals(mapOf<String?, Int>("CNY" to 3), vm.uiState.value.undatedExpenseCountsByCurrency)
        assertEquals(1, repository.syncCallCount)
        assertEquals(3, calendars.refreshes)
    }
}

internal class FakeLedgerActions(
    expenses: List<Expense>,
    private val canModify: Boolean = true,
    private val batchResult: BatchApplyResult? = null,
    private val batchFailure: Throwable? = null,
    /** When set, applyConfirmedBatch stalls until completed — used to interleave a re-tap. */
    private val batchGate: CompletableDeferred<Unit>? = null,
    private val manualCreate: ManualCreateBehavior = ManualCreateBehavior(),
) : LedgerActions {
    private var confirmed = expenses
    private val confirmedStream = MutableStateFlow(expenses.map { it.toStreamRow() })

    var batchCallCount = 0
        private set
    var lastBatchExpenses: List<Expense> = emptyList()
        private set
    var lastBatchCategory: String? = null
        private set
    var lastBatchTags: String? = null
    var lastBatchReason: String? = null
        private set
    var syncCallCount = 0
        private set
    var exportCallCount = 0
        private set
    var manualCreateCallCount = 0
        private set
    var lastManualDraft: ExpenseDraft? = null
        private set
    var syncGate: CompletableDeferred<Unit>? = null
    var monthResult: Result<List<String>> = Result.success(listOf("2026-05"))
    var monthGate: CompletableDeferred<Unit>? = null

    override fun canModifyLedger(): Boolean = canModify

    override fun lastConfirmedSyncAt(): String? = "2026-05-17T10:00:00Z"

    override fun observeConfirmed(): Flow<List<Expense>> = flowOf(confirmed)

    override fun observeConfirmedStream(): Flow<List<ConfirmedStreamItem>> =
        confirmedStream

    override suspend fun categories(): Result<List<String>> =
        Result.success(DEFAULT_EXPENSE_CATEGORIES)

    override suspend fun tags(): Result<List<String>> = Result.success(emptyList())

    override suspend fun months(): Result<List<String>> {
        monthGate?.await()
        return monthResult
    }

    override suspend fun syncConfirmed(
        month: String?,
        category: String?,
        tag: String?,
        missingAccountingDate: Boolean,
    ): Result<List<Expense>> {
        syncCallCount++
        syncGate?.await()
        return Result.success(confirmed)
    }

    override suspend fun exportConfirmedCsv(
        month: String?,
        category: String?,
        tag: String?,
    ): Result<CsvExport> {
        exportCallCount++
        return Result.success(CsvExport("ledger.csv", ByteArray(0)))
    }

    override suspend fun createManualExpense(
        draft: ExpenseDraft,
        expectedBinding: com.ticketbox.data.repository.LogicalSessionBinding?,
    ): Result<Expense> {
        manualCreateCallCount += 1
        lastManualDraft = draft
        manualCreate.failure?.let { return Result.failure(it) }
        val created = expense(
            id = if (manualCreate.pendingSync) {
                -((confirmed.maxOfOrNull { it.id } ?: 0L) + 1L)
            } else {
                (confirmed.maxOfOrNull { it.id } ?: 0L) + 1L
            },
            amountCents = draft.amountCents ?: draft.originalAmountMinor ?: 0L,
            category = draft.category ?: "其他",
            merchant = draft.merchant ?: "手动",
        ).copy(
            originalAmountMinor = draft.originalAmountMinor,
            originalCurrencyCode = draft.originalCurrencyCode ?: CurrencyCode.CNY,
            note = draft.note,
            clientRef = draft.clientRef,
            pendingSync = manualCreate.pendingSync,
            accountingTime = manualCreate.accountingTime,
        )
        confirmed = confirmed + created
        confirmedStream.value = confirmed.map { it.toStreamRow() }
        return Result.success(created)
    }

    override suspend fun applyConfirmedBatch(
        expenses: List<Expense>,
        category: String?,
        tags: String?,
        reason: String,
    ): Result<BatchApplyResult> {
        batchCallCount++
        lastBatchExpenses = expenses
        lastBatchCategory = category
        lastBatchTags = tags
        lastBatchReason = reason
        batchGate?.await()
        batchFailure?.let { return Result.failure(it) }
        return Result.success(
            batchResult ?: BatchApplyResult(
                requested = expenses.size,
                updated = expenses.size,
                skippedNotFound = 0,
                skippedNotConfirmed = 0,
            ),
        )
    }
}

private fun manualDraft(): ExpenseDraft = ExpenseDraft(
    amountCents = 990L,
    merchant = "手动店",
    category = "餐饮",
    note = null,
    expenseTime = "2026-05-17T09:00:00Z",
    tags = null,
    valueScore = null,
    regretScore = null,
)

/** Wrap a fixture expense as its confirmed-stream root row — the fake publishes
 *  the same caliber the server would (streamDate = the bill's day, contribution
 *  = gross amount, ordinary confirmed lineage, no offsets). */
internal fun Expense.toStreamRow(): ConfirmedStreamItem.ExpenseRow = ConfirmedStreamItem.ExpenseRow(
    streamDate = if (accountingTime != null) accountingTime.accountingDate else (expenseTime ?: createdAt).take(10),
    streamAmountCents = amountCents ?: 0L,
    root = this,
    lineageStatus = ExpenseLineageStatus.Confirmed,
    lineageHomeNetCents = amountCents ?: 0L,
)

private fun expense(
    id: Long,
    amountCents: Long,
    category: String,
    merchant: String,
    tags: String? = null,
): Expense = Expense(
    id = id,
    publicId = "exp-$id",
    amountCents = amountCents,
    merchant = merchant,
    category = category,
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
    tags = tags,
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

/**
 * PR#255 R15a-2：LedgerViewModel 币种一次性门闩解除 + 代际守卫的钉（同文件新类 ——
 * 复用文件级 FakeLedgerActions/manualDraft；LedgerViewModelTest 已贴 detekt 门类门）。
 */
@OptIn(ExperimentalCoroutinesApi::class)
class LedgerViewModelCurrencyRelatchTest {
    @Test
    fun readOnlyLedgerResolvesTemplateCurrencyButCannotCreateAnExpense() = relatchTest {
        val fake = FakeLedgerActions(expenses = emptyList(), canModify = false)
        val debts = RecoverableLedgerDebtActions(online = true)
        val vm = LedgerViewModel(fake, debts)
        advanceUntilIdle()
        debts.currency = "JPY"
        assertEquals(CurrencyCode.JPY, vm.resolveLedgerCurrency())
        assertNull(vm.prepareManualEntry())
        vm.createManualExpense(manualDraft().copy(ledgerHomeCurrency = CurrencyCode.JPY))
        advanceUntilIdle()
        assertEquals(0, fake.manualCreateCallCount)
        assertTrue(vm.uiState.value.readOnly)
    }

    private fun relatchTest(block: suspend TestScope.() -> Unit) = runTest {
        val dispatcher = StandardTestDispatcher(testScheduler)
        Dispatchers.setMain(dispatcher)
        try {
            block()
        } finally {
            Dispatchers.resetMain()
        }
    }

    @Test
    fun sharedDenialWithdrawsCurrencyAndLateReadUntilFreshRecovery() = relatchTest {
        val binding = adjustmentBinding()
        val calendars = object : com.ticketbox.data.repository.LedgerCalendarReader {
            override fun currentBinding() = binding
            override fun cached(binding: com.ticketbox.data.repository.LogicalSessionBinding, revision: Long?) =
                null
            override suspend fun refresh(binding: com.ticketbox.data.repository.LogicalSessionBinding, revision: Long?) =
                Result.success<com.ticketbox.domain.model.LedgerCalendar?>(null)
        }
        val debts = DeferredLedgerDebtActions()
        val vm = LedgerViewModel(FakeLedgerActions(expenses = emptyList()), debts, calendars = calendars)
        runCurrent()
        debts.calls[0].complete(Result.success(DebtListPage(emptyList(), "JPY")))
        advanceUntilIdle()
        assertEquals(CurrencyCode.JPY, vm.uiState.value.ledgerCurrency)

        val pending = async { vm.prepareManualEntry() }
        runCurrent()
        val failure = com.ticketbox.data.repository.RepositoryException("无权读取", httpStatusCode = 403)
        debts.denials.emit(com.ticketbox.data.repository.SnapshotAccessDenial(
            binding.copy(ledgerId = "other-ledger"), failure, 1))
        advanceUntilIdle()
        assertEquals(CurrencyCode.JPY, vm.uiState.value.ledgerCurrency)
        debts.denials.emit(com.ticketbox.data.repository.SnapshotAccessDenial(binding, failure, 2))
        advanceUntilIdle()
        assertNull(vm.uiState.value.ledgerCurrency)
        debts.calls[1].complete(Result.success(DebtListPage(emptyList(), "CNY")))
        advanceUntilIdle()
        assertNull(pending.await(), "A late read cannot restore withdrawn manual-entry currency")

        val recovered = async { vm.prepareManualEntry() }
        runCurrent()
        debts.calls[2].complete(Result.success(DebtListPage(emptyList(), "JPY")))
        advanceUntilIdle()
        assertEquals(CurrencyCode.JPY, recovered.await())
    }

    @Test
    fun nextManualTaskReadsTheNewDefaultWithoutRewritingAnExistingDraft() = relatchTest {
        val debts = RecoverableLedgerDebtActions(online = true)
        val fake = FakeLedgerActions(expenses = emptyList())
        val vm = LedgerViewModel(fake, debts)
        advanceUntilIdle()
        assertEquals(CurrencyCode.CNY, vm.uiState.value.ledgerCurrency)
        val original = manualDraft().copy(originalCurrencyCode = CurrencyCode.CNY, ledgerHomeCurrency = CurrencyCode.CNY)
        debts.currency = "JPY"
        assertEquals(CurrencyCode.JPY, vm.prepareManualEntry())
        vm.createManualExpense(original)
        advanceUntilIdle()
        assertEquals(CurrencyCode.CNY, fake.lastManualDraft?.ledgerHomeCurrency)
        assertEquals(CurrencyCode.CNY, fake.lastManualDraft?.originalCurrencyCode)
        assertEquals(original.amountCents, fake.lastManualDraft?.amountCents)
        debts.online = false
        assertEquals(CurrencyCode.JPY, vm.prepareManualEntry())
    }

    @Test
    fun manualCreateReresolvesCurrencyAfterRecovery() = relatchTest {
        // R15a-2：离线冷启动（init 解析失败 → 门闩 null）→ 网络恢复 → 写尝试自带重解析，
        // 同一 attempt 放行手记（不再会话级锁死，也不再误报币种未确认）。
        val debts = RecoverableLedgerDebtActions(online = false)
        val fake = FakeLedgerActions(expenses = emptyList())
        val vm = LedgerViewModel(fake, debts)
        advanceUntilIdle()
        assertEquals(null, vm.uiState.value.ledgerCurrency)

        debts.online = true
        vm.createManualExpense(manualDraft())
        advanceUntilIdle()

        assertEquals(1, fake.manualCreateCallCount)
        assertTrue(vm.uiState.value.manualCreateResult != null)
    }

    @Test
    fun staleResolutionDoesNotOverwriteNewerResult() = relatchTest {
        // R15a-2 代际守卫 last-writer-wins：init 解析挂起中写尝试触发第二次解析，
        // 新结果（JPY）先落定后，旧结果（CNY）不得覆盖。
        val debts = DeferredLedgerDebtActions()
        val fake = FakeLedgerActions(expenses = emptyList())
        val vm = LedgerViewModel(fake, debts)
        advanceUntilIdle()

        vm.createManualExpense(manualDraft())
        runCurrent()
        assertEquals(2, debts.calls.size)

        debts.calls[1].complete(
            Result.success(DebtListPage(debts = emptyList(), ledgerHomeCurrencyCode = "JPY")),
        )
        advanceUntilIdle()
        assertEquals(CurrencyCode.JPY, vm.uiState.value.ledgerCurrency)
        assertEquals(1, fake.manualCreateCallCount)

        debts.calls[0].complete(
            Result.success(DebtListPage(debts = emptyList(), ledgerHomeCurrencyCode = "CNY")),
        )
        advanceUntilIdle()
        assertEquals(CurrencyCode.JPY, vm.uiState.value.ledgerCurrency)
    }
}

/** 可切换在线态的账本币种 fake（R15a-2 钉）：offline 时 listDebts 失败，online 时返回 CNY 页。 */
private class RecoverableLedgerDebtActions(
    var online: Boolean,
) : DebtActions by unsupportedLedgerDebtActions() {
    var currency = "CNY"
    override fun canModifyLedger(): Boolean = true

    override suspend fun listDebts(lens: com.ticketbox.domain.model.DebtListLens, expectedBinding: com.ticketbox.data.repository.LogicalSessionBinding?): Result<ReadSnapshot<DebtListPage>> =
        if (online) {
            Result.success(debtReadSnapshot(DebtListPage(debts = emptyList(), ledgerHomeCurrencyCode = currency)))
        } else {
            Result.failure(IllegalStateException("offline"))
        }
}

/** 逐调用挂起闸门的账本币种 fake（代际乱序钉）：每次 listDebts 给一个待完成的 deferred。 */
private class DeferredLedgerDebtActions : DebtActions by unsupportedLedgerDebtActions() {
    val calls = mutableListOf<CompletableDeferred<Result<DebtListPage>>>()
    val denials = kotlinx.coroutines.flow.MutableSharedFlow<com.ticketbox.data.repository.SnapshotAccessDenial>()
    override fun observeReadAccessDenials() = denials

    override fun canModifyLedger(): Boolean = true

    override suspend fun listDebts(lens: com.ticketbox.domain.model.DebtListLens, expectedBinding: com.ticketbox.data.repository.LogicalSessionBinding?): Result<ReadSnapshot<DebtListPage>> {
        val gate = CompletableDeferred<Result<DebtListPage>>()
        calls += gate
        return gate.await().map { debtReadSnapshot(it) }
    }
}

@Suppress("UNCHECKED_CAST")
private fun unsupportedLedgerDebtActions(): DebtActions = Proxy.newProxyInstance(
    DebtActions::class.java.classLoader,
    arrayOf(DebtActions::class.java),
) { _, method, _ ->
    when (method.name) {
        "toString" -> "UnsupportedLedgerDebtActions"
        "observeReadAccessDenials" -> kotlinx.coroutines.flow.emptyFlow<com.ticketbox.data.repository.SnapshotAccessDenial>()
        "observeResourceDenials" -> kotlinx.coroutines.flow.emptyFlow<com.ticketbox.data.repository.DebtReadResourceDenial>()
        else -> throw UnsupportedOperationException(method.name)
    }
} as DebtActions
