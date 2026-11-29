package com.ticketbox.data.repository

import com.ticketbox.data.local.ExpenseDao
import com.ticketbox.domain.model.BackgroundTask
import com.ticketbox.domain.model.BatchApplyResult
import com.ticketbox.domain.model.BillSplitInbox
import com.ticketbox.domain.model.BillSplitSent
import com.ticketbox.domain.model.ConnectionDiagnostics
import com.ticketbox.domain.model.ConfirmedStreamItem
import com.ticketbox.domain.model.CsvExport
import com.ticketbox.domain.model.DataQualitySummary
import com.ticketbox.domain.model.Expense
import com.ticketbox.domain.model.ExpenseDraft
import com.ticketbox.domain.model.ExpenseCorrectionDraft
import com.ticketbox.domain.model.ExpenseFactBundle
import com.ticketbox.domain.model.ExpenseRevisionPage
import com.ticketbox.domain.model.ExpenseOffsetDraft
import com.ticketbox.domain.model.ExpenseOffsetFact
import com.ticketbox.domain.model.ExpenseOffsetMutationOutcome
import com.ticketbox.domain.model.ExpenseItemDraft
import com.ticketbox.domain.model.ExpenseItems
import com.ticketbox.domain.model.ExpenseSplitDraft
import com.ticketbox.domain.model.ExpenseSplits
import com.ticketbox.domain.model.FamilyMember
import com.ticketbox.domain.model.LifestyleStats
import com.ticketbox.domain.model.MonthlyStats
import com.ticketbox.domain.model.ProtectedImage
import com.ticketbox.domain.model.RepaymentDraft
import com.ticketbox.domain.model.ServerSettings
import kotlinx.coroutines.flow.flatMapLatest
import kotlinx.coroutines.flow.flowOf
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.filterNotNull

/**
 * Compatibility facade for the existing Android repository entrypoint.
 *
 * ViewModels already depend on narrow action interfaces; this facade keeps the
 * constructor and concrete methods stable while implementation bodies live in
 * protocol-focused collaborators below.
 */
class ExpenseRepository internal constructor(
    expenseDao: ExpenseDao,
    binding: ServerSessionBinding,
    sessionCoordinator: LocalLedgerSessionCoordinator = LocalLedgerSessionCoordinator(
        settingsStore = binding.settingsStore,
        sessionStore = binding.sessionStore,
        expenseDao = expenseDao,
    ),
    deviceNameProvider: () -> String = ::defaultAndroidDeviceName,
    offlineMutations: ExpenseOfflineMutationWiring,
) : ServerBindingRepository,
    PendingReviewActions,
    LedgerActions,
    GlobalSearchActions,
    StatsActions,
    ExpenseEditActions,
    ExpenseFactActions {
    private val core = ExpenseRepositoryCore(
        expenseDao = expenseDao,
        binding = binding,
        deviceNameProvider = deviceNameProvider,
        sessionCoordinator = sessionCoordinator,
        offlineMutations = offlineMutations,
    )
    internal val receiptPublication get() = core.receiptPublication
    internal val manualCreation = ExpenseManualCreation(core)
    internal val pendingEnrichmentTasks: PendingEnrichmentTaskReader =
        ExpensePendingEnrichmentRepository(core)
    /**
     * 见 [ExpenseRepositoryCore.onConfirmedCommitted]：确认态落本地缓存的单点回调
     * （轴 6 预算超支检测的触发接缝），AppContainer 构造后注入。
     */
    var onConfirmedCommitted: (ledgerId: String) -> Unit
        get() = core.onConfirmedCommitted
        set(value) {
            core.onConfirmedCommitted = value
        }

    /** See [ExpenseRepositoryCore.onFullConfirmedSyncSnapshot] — AppContainer
     *  wires it to the budget-advice freshness sink. */
    var onFullConfirmedSyncSnapshot: (stamp: String) -> Unit
        get() = core.onFullConfirmedSyncSnapshot
        set(value) {
            core.onFullConfirmedSyncSnapshot = value
        }

    private val bindingRepository = ExpenseBindingRepository(core)
    private val connectionRepository = ExpenseConnectionRepository(core)
    private val pendingRepository = ExpensePendingRepository(core)
    private val factInputs = pendingRepository.originalInputs
    override val originalInputs: ExpenseFactInputActions get() = factInputs
    private val ledgerRepository = ExpenseLedgerRepositoryActions(core, manualCreation)
    private val statsRepository = ExpenseStatsRepositoryActions(core, ledgerRepository)
    private val searchRepository = ExpenseSearchRepositoryActions(core, pendingRepository, binding.settingsStore)
    private val detailRepository = ExpenseDetailRepository(core)
    private val factQueryReader = ExpenseFactQueryReader(core)
    override val factReadAccessDenials: Flow<SnapshotAccessDenial> = core.sessionCoordinator.snapshotAccessDenials.filterNotNull()
    private val correctionRepository = ExpenseCorrectionRepository(core, factInputs, offlineMutations.outbox,
        offlineMutations.correctionAdapter, offlineMutations.legacyCorrectionAdapter)
    private val offsetRepository = ExpenseOffsetRepository(core, correctionRepository, factInputs)
    private val billSplitRepository = ExpenseBillSplitRepository(core)
    private val billSplitAcceptance = BillSplitAcceptanceRepository(core)
    private val backgroundTaskRepository = ExpenseBackgroundTaskRepository(core)

    override fun hasActiveSession(): Boolean = bindingRepository.hasActiveSession()

    override fun isBusinessSessionReady(): Boolean =
        bindingRepository.isBusinessSessionReady()

    override fun hasPendingBinding(): Boolean =
        bindingRepository.hasPendingBinding()

    fun currentLedgerRole(): String? = connectionRepository.currentLedgerRole()

    fun localBinding(): LocalBindingInfo? = core.localBinding()

    override fun canModifyLedger(): Boolean = pendingRepository.canModifyLedger()

    override fun currentTimezoneId(): String = core.currentTimezoneId()

    override fun observeActiveLedgerId(): Flow<String?> = pendingRepository.observeActiveLedgerId()

    override fun currentActiveLedgerId(): String? = pendingRepository.currentActiveLedgerId()


    override suspend fun bindServer(serverUrl: String, pairingCode: String): Result<BindServerResult> =
        bindingRepository.bindServer(serverUrl, pairingCode)

    override suspend fun resumePendingBinding(): Result<BindServerResult>? =
        bindingRepository.resumePendingBinding()

    override suspend fun abandonPendingBinding(): Boolean =
        bindingRepository.abandonPendingBinding()

    override suspend fun reconcileActiveSession(): Result<Unit>? =
        connectionRepository.reconcileActiveSession()

    suspend fun testConnection(): Result<Unit> = connectionRepository.testConnection()

    suspend fun runConnectionDiagnostics(binding: LogicalSessionBinding): Result<ConnectionDiagnostics> =
        connectionRepository.runConnectionDiagnostics(binding)

    override suspend fun fetchPending(): Result<List<Expense>> =
        pendingRepository.fetchPending()

    override suspend fun getCachedPending(): Result<List<Expense>> =
        pendingRepository.getCachedPending()

    override suspend fun syncPending(): Result<List<Expense>> =
        pendingRepository.syncPending()

    override suspend fun fetchExpenseFx(binding: LogicalSessionBinding, id: Long): Result<BackgroundTask?> =
        backgroundTaskRepository.fetchExpenseFx(binding, id)

    override suspend fun retryExpenseFx(binding: LogicalSessionBinding, expense: Expense): Result<BackgroundTask> =
        backgroundTaskRepository.retryExpenseFx(binding, expense)

    override suspend fun fetchExpenseForFxReview(binding: LogicalSessionBinding, id: Long): Result<Expense> =
        backgroundTaskRepository.fetchExpenseForFxReview(binding, id)

    override suspend fun fetchExpense(id: Long, expectedBinding: com.ticketbox.data.repository.LogicalSessionBinding?): Result<Expense> =
        detailRepository.fetchExpense(id, expectedBinding)

    override suspend fun fetchExpenseFromLocalCache(id: Long, expectedBinding: com.ticketbox.data.repository.LogicalSessionBinding?): Result<Expense> =
        detailRepository.fetchExpenseFromLocalCache(id, expectedBinding)

    override suspend fun fetchExpenseRevisions(
        id: Long,
        page: Int,
        pageSize: Int,
        snapshot: com.ticketbox.domain.model.ExpenseHistorySnapshot?,
        expectedBinding: LogicalSessionBinding?,
    ): Result<ReadSnapshot<ExpenseRevisionPage>> = factQueryReader.revisions(id, page, pageSize,
        snapshot, expectedBinding)

    override fun observeCorrections(): Flow<ExpenseCorrectionObservation> = correctionRepository.observe()

    override fun observeExpenseOutboxStatus(): Flow<OutboxStatus> = core.offlineMutations.outbox.observeStatus()

    internal suspend fun publishDeliveredCorrection(row: OutboxRow, expense: com.ticketbox.data.remote.dto.ExpenseDto) =
        correctionRepository.publishDelivered(row, expense)

    override suspend fun submitCorrection(expectedBinding: LogicalSessionBinding, expense: Expense,
        correction: ExpenseCorrectionDraft, originalInput: ExpenseFactOriginalInput?): Result<Long> =
        correctionRepository.submit(expectedBinding, expense, correction, originalInput)

    override suspend fun loadPendingReviewInputs(binding: LogicalSessionBinding) = factInputs.loadPendingReviewInputs(binding)
    override suspend fun loadFactInputs(binding: LogicalSessionBinding, id: Long) = factInputs.loadFactInputs(binding, id)
    override suspend fun saveFactInput(expected: ExpenseFactOriginalInput?, input: ExpenseFactOriginalInput) = factInputs.saveFactInput(expected, input)
    override suspend fun discardFactInput(binding: LogicalSessionBinding, input: ExpenseFactOriginalInput) = factInputs.discardFactInput(binding, input)

    override suspend fun recoverCorrection(expectedBinding: LogicalSessionBinding, rowId: Long, drop: Boolean): Result<Unit> =
        correctionRepository.recover(expectedBinding, rowId, drop)

    override suspend fun fetchExpenseFactBundle(id: Long, expectedBinding: LogicalSessionBinding?): Result<ReadSnapshot<ExpenseFactBundle>> =
        factQueryReader.bundle(id, expectedBinding)

    override suspend fun createExpenseOffsetAllowingOffline(
        expectedBinding: LogicalSessionBinding,
        expense: Expense,
        draft: ExpenseOffsetDraft,
        originalInput: ExpenseFactOriginalInput?,
    ): Result<ExpenseOffsetMutationOutcome> = offsetRepository.createAllowingOffline(expectedBinding, expense, draft, originalInput)

    internal fun canReplayExpenseOffset(row: OutboxRow): Boolean =
        row.lastError != "offset_create_requires_review" && core.offsetCreateAdapter?.readSupportedOffsetCreate(row) != null

    override suspend fun voidExpenseOffsetAllowingOffline(
        expectedBinding: LogicalSessionBinding,
        expense: Expense,
        offset: ExpenseOffsetFact,
        reason: String,
        originalInput: ExpenseFactOriginalInput?,
    ): Result<ExpenseOffsetMutationOutcome> = offsetRepository.voidAllowingOffline(expectedBinding, expense, offset, reason, originalInput)


    override fun observeExpenseCommands(): Flow<ExpenseCommandObservation> = pendingRepository.observeExpenseCommands()

    override suspend fun saveExpenseAllowingOffline(
        expectedBinding: LogicalSessionBinding, id: Long, draft: ExpenseDraft, baseline: Expense,
        originalInput: com.ticketbox.data.repository.ExpenseFactOriginalInput?,
    ): Result<ExpenseCommandAcceptance> = pendingRepository.saveExpenseAllowingOffline(expectedBinding, id, draft, baseline, originalInput)

    override suspend fun saveAndConfirmExpense(
        expectedBinding: LogicalSessionBinding, expense: Expense, draft: ExpenseDraft,
        originalInput: com.ticketbox.data.repository.ExpenseFactOriginalInput?,
    ): Result<ExpenseCommandAcceptance> = pendingRepository.saveAndConfirmExpense(expectedBinding, expense, draft, originalInput)

    override suspend fun confirmExpenses(
        expectedBinding: LogicalSessionBinding, expenses: List<Expense>,
    ): Result<List<ExpenseCommandAcceptance>> = pendingRepository.confirmExpenses(expectedBinding, expenses)

    override suspend fun fetchExpenseItems(id: Long): Result<ExpenseItems> =
        detailRepository.fetchExpenseItems(id)

    suspend fun replaceExpenseItems(
        id: Long,
        items: List<ExpenseItemDraft>,
        expectedRowVersion: Long,
    ): Result<ExpenseItems> =
        detailRepository.replaceExpenseItems(id, items, expectedRowVersion)

    suspend fun acknowledgeExpenseItemsMismatch(
        id: Long,
        expectedRowVersion: Long,
    ): Result<ExpenseItems> =
        detailRepository.acknowledgeExpenseItemsMismatch(id, expectedRowVersion)

    override suspend fun acknowledgeItemsMismatchAllowingOffline(
        expense: Expense,
        currentItems: ExpenseItems,
    ): Result<ItemsAckOutcome> =
        detailRepository.acknowledgeItemsMismatchAllowingOffline(expense, currentItems)

    override suspend fun replaceExpenseItemsAllowingOffline(
        expense: Expense,
        items: List<ExpenseItemDraft>,
        currentItems: ExpenseItems,
    ): Result<ReplaceItemsOutcome> =
        detailRepository.replaceExpenseItemsAllowingOffline(expense, items, currentItems)

    override suspend fun createBillSplitInvitation(
        expectedBinding: LogicalSessionBinding,
        expense: Expense,
        receiverAccountId: Long,
        receiverName: String,
        amountCents: Long,
    ): Result<Long> = billSplitRepository.createBillSplitInvitation(
        expectedBinding = expectedBinding,
        expense = expense,
        receiverAccountId = receiverAccountId,
        receiverName = receiverName,
        amountCents = amountCents,
    )

    override fun observeBillSplitCreations(): Flow<BillSplitCreationObservation> = billSplitRepository.observeCreations()
    fun describeBillSplitCreation(row: OutboxRow): PendingBillSplitCreation? = billSplitRepository.describeCreation(row)
    override suspend fun recoverBillSplitCreation(expectedBinding: LogicalSessionBinding, id: Long, drop: Boolean): Result<Unit> =
        billSplitRepository.recover(expectedBinding, id, drop)

    suspend fun fetchBillSplitInbox(binding: LogicalSessionBinding): Result<List<BillSplitInbox>> =
        billSplitRepository.fetchBillSplitInbox(binding)

    override suspend fun fetchBillSplitSent(binding: LogicalSessionBinding): Result<List<BillSplitSent>> =
        billSplitRepository.fetchBillSplitSent(binding)

    suspend fun acceptBillSplitInvitation(
        binding: LogicalSessionBinding,
        original: BillSplitAcceptPayload,
    ): Result<Long> = billSplitAcceptance.acceptBillSplitInvitation(binding, original)

    fun observeBillSplitAcceptances(): Flow<BillSplitAcceptanceObservation> = billSplitAcceptance.observeAcceptances()
    fun describeBillSplitAcceptance(row: OutboxRow): PendingBillSplitAcceptance? = billSplitAcceptance.describeAcceptance(row)
    suspend fun recoverBillSplitAcceptance(binding: LogicalSessionBinding, id: Long, drop: Boolean): Result<Unit> =
        billSplitAcceptance.recoverAcceptance(binding, id, drop)

    suspend fun rejectBillSplitInvitation(binding: LogicalSessionBinding, publicId: String): Result<BillSplitInbox> =
        billSplitRepository.rejectBillSplitInvitation(binding, publicId)

    override suspend fun cancelBillSplitInvitation(binding: LogicalSessionBinding, publicId: String): Result<BillSplitSent> =
        billSplitRepository.cancelBillSplitInvitation(binding, publicId)

    suspend fun fetchBackgroundTasks(binding: LogicalSessionBinding): Result<List<BackgroundTask>> =
        backgroundTaskRepository.fetchBackgroundTasks(binding)

    suspend fun cancelBackgroundTask(binding: LogicalSessionBinding, publicId: String): Result<BackgroundTask> =
        backgroundTaskRepository.cancelBackgroundTask(binding, publicId)

    override suspend fun fetchExpenseSplits(id: Long): Result<ExpenseSplits> =
        detailRepository.fetchExpenseSplits(id)

    suspend fun replaceExpenseSplits(
        id: Long,
        splits: List<ExpenseSplitDraft>,
        expectedRowVersion: Long,
    ): Result<ExpenseSplits> =
        detailRepository.replaceExpenseSplits(id, splits, expectedRowVersion)

    override suspend fun replaceExpenseSplitsAllowingOffline(
        expense: Expense,
        splits: List<ExpenseSplitDraft>,
        currentSplits: ExpenseSplits,
    ): Result<ReplaceSplitsOutcome> =
        detailRepository.replaceExpenseSplitsAllowingOffline(expense, splits, currentSplits)

    override suspend fun fetchSplitMembers(): Result<List<FamilyMember>> =
        detailRepository.fetchSplitMembers()

    override suspend fun createManualExpense(
        draft: ExpenseDraft,
        expectedBinding: LogicalSessionBinding?,
    ): Result<Expense> = ledgerRepository.createManualExpense(draft, expectedBinding)

    override suspend fun applyConfirmedBatch(
        expenses: List<Expense>,
        category: String?,
        tags: String?,
        reason: String,
    ): Result<BatchApplyResult> = ledgerRepository.applyConfirmedBatch(expenses, category, tags, reason)

    override fun captureDeferredLedgerBinding(): LogicalSessionBinding? =
        core.ledgerRequestGuard.captureLogicalBinding()

    @OptIn(kotlinx.coroutines.ExperimentalCoroutinesApi::class)
    internal fun observeNextPendingId(
        binding: LogicalSessionBinding,
        confirmedId: Long,
        scopedBatchIds: List<Long> = emptyList(),
    ): Flow<Long?> =
        observeLedgerAccess().flatMapLatest { access ->
            if (access?.binding == binding) {
                val filterByBatch = scopedBatchIds.isNotEmpty()
                core.expenseDao.observeNextPendingId(
                    binding.ledgerId,
                    confirmedId,
                    filterByBatch = filterByBatch,
                    batchIds = scopedBatchIds.ifEmpty { listOf(-1L) },
                )
            } else flowOf(null)
        }

    internal fun observeLedgerAccess(): Flow<LedgerAccessContext?> = core.apiProvider.observeActiveLedgerAccess()

    internal suspend fun describeManualCreation(row: OutboxRow): ManualExpenseCreationProjection? = core.describeManualCreation(row)

    internal suspend fun stopManualCreation(row: OutboxRow): Result<Unit> = core.stopManualCreation(row)

    override suspend fun createRepaymentDraftFromExpense(
        expectedBinding: LogicalSessionBinding,
        expense: Expense,
    ): Result<RepaymentDraft> = detailRepository.createRepaymentDraftFromExpense(expectedBinding, expense)

    override suspend fun confirmExpenseAllowingOffline(
        expectedBinding: LogicalSessionBinding, expense: Expense,
    ): Result<ExpenseCommandAcceptance> = pendingRepository.confirmExpenseAllowingOffline(expectedBinding, expense)

    override suspend fun rejectExpenseAllowingOffline(
        expectedBinding: LogicalSessionBinding, expense: Expense,
        originalInput: com.ticketbox.data.repository.ExpenseFactOriginalInput?,
    ): Result<ExpenseCommandAcceptance> = pendingRepository.rejectExpenseAllowingOffline(expectedBinding, expense, originalInput)

    override suspend fun undoRejectExpense(
        expectedBinding: LogicalSessionBinding, expense: Expense,
    ): Result<ExpenseCommandAcceptance> = pendingRepository.undoRejectExpense(expectedBinding, expense)

    override suspend fun markNotDuplicateAllowingOffline(
        expectedBinding: LogicalSessionBinding, expense: Expense,
        originalInput: com.ticketbox.data.repository.ExpenseFactOriginalInput?,
    ): Result<ExpenseCommandAcceptance> = pendingRepository.markNotDuplicateAllowingOffline(expectedBinding, expense, originalInput)

    override suspend fun retryOcrAllowingOffline(
        expectedBinding: LogicalSessionBinding, expense: Expense,
        region: com.ticketbox.domain.model.OcrRegionSelection?,
    ): Result<ExpenseCommandAcceptance> = pendingRepository.retryOcrAllowingOffline(expectedBinding, expense, region)

    override suspend fun recognizeTextAllowingOffline(
        expectedBinding: LogicalSessionBinding, expense: Expense, rawText: String,
    ): Result<ExpenseCommandAcceptance> = pendingRepository.recognizeTextAllowingOffline(expectedBinding, expense, rawText)

    suspend fun fetchDuplicates(): Result<List<Expense>> =
        detailRepository.fetchDuplicates()

    override suspend fun fetchThumbnail(id: Long): Result<ProtectedImage> =
        pendingRepository.fetchThumbnail(id)

    override suspend fun fetchImage(id: Long): Result<ProtectedImage> =
        detailRepository.fetchImage(id)

    override suspend fun syncConfirmed(
        month: String?,
        category: String?,
        tag: String?,
    ): Result<List<Expense>> = ledgerRepository.syncConfirmed(
        month = month,
        category = category,
        tag = tag,
    )

    override suspend fun syncConfirmed(
        month: String?,
        category: String?,
        tag: String?,
        missingAccountingDate: Boolean,
    ): Result<List<Expense>> = ledgerRepository.syncConfirmed(month, category, tag, missingAccountingDate)

    override suspend fun categories(): Result<List<String>> =
        pendingRepository.categories()

    override suspend fun tags(): Result<List<String>> =
        ledgerRepository.tags()

    override suspend fun months(): Result<List<String>> =
        ledgerRepository.months()

    override suspend fun exportConfirmedCsv(
        month: String?,
        category: String?,
        tag: String?,
    ): Result<CsvExport> = ledgerRepository.exportConfirmedCsv(
        month = month,
        category = category,
        tag = tag,
    )

    override fun observeConfirmed(): Flow<List<Expense>> =
        ledgerRepository.observeConfirmed()

    override fun observeConfirmedStream(): Flow<List<ConfirmedStreamItem>> =
        ledgerRepository.observeConfirmedStream()

    override fun recentSearches(): List<String> =
        searchRepository.recentSearches()

    override fun saveRecentSearches(queries: List<String>) =
        searchRepository.saveRecentSearches(queries)

    override val readAccessDenials: Flow<SnapshotAccessDenial> get() = statsRepository.readAccessDenials
    override fun observeStatsBinding(): Flow<LogicalSessionBinding?> = statsRepository.observeStatsBinding()

    override fun statsBinding(): LogicalSessionBinding? = statsRepository.statsBinding()

    override suspend fun monthlyStats(query: StatsQuery): Result<ReadSnapshot<MonthlyStats>> =
        statsRepository.monthlyStats(query)

    override suspend fun lifestyleStats(query: StatsQuery): Result<ReadSnapshot<LifestyleStats>> =
        statsRepository.lifestyleStats(query)

    override suspend fun dataQualitySummary(): Result<DataQualitySummary> =
        statsRepository.dataQualitySummary()

    suspend fun serverSettings(): Result<ServerSettings> =
        connectionRepository.serverSettings()

    override fun lastConfirmedSyncAt(): String? =
        connectionRepository.lastConfirmedSyncAt()

    override fun lastUploadAt(): String? =
        connectionRepository.lastUploadAt()

    suspend fun clearLocalCache() {
        connectionRepository.clearLocalCache()
    }

    override suspend fun clearBinding() {
        bindingRepository.clearBinding()
    }
}
