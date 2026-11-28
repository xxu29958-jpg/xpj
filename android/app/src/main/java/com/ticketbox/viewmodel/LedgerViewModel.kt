package com.ticketbox.viewmodel

import androidx.lifecycle.ViewModel
import com.ticketbox.data.repository.LedgerCalendarReader
import com.ticketbox.data.repository.newTaskMonth
import androidx.lifecycle.viewModelScope
import com.ticketbox.R
import com.ticketbox.data.repository.DebtActions
import com.ticketbox.data.repository.LedgerActions
import com.ticketbox.data.repository.LogicalSessionBinding
import com.ticketbox.domain.model.BatchApplyResult
import com.ticketbox.domain.model.ConfirmedStreamItem
import com.ticketbox.domain.model.CsvExport
import com.ticketbox.domain.model.CurrencyCode
import com.ticketbox.domain.model.DEFAULT_EXPENSE_CATEGORIES
import com.ticketbox.domain.model.Expense
import com.ticketbox.domain.model.ExpenseDraft
import com.ticketbox.domain.model.ExpenseFilterCriteria
import com.ticketbox.domain.model.MessageTone
import com.ticketbox.domain.model.RecentMerchant
import com.ticketbox.domain.model.UiText
import com.ticketbox.domain.model.asExpenseRoot
import com.ticketbox.domain.model.confirmedStreamAmountsByCurrency
import com.ticketbox.domain.model.confirmedStreamRecordsSeveralCurrencies
import com.ticketbox.domain.model.expenseLedgerMonth
import com.ticketbox.domain.model.filterConfirmedStreamItems
import com.ticketbox.domain.model.isUncategorizedExpenseCategory
import com.ticketbox.domain.model.recentLedgerMerchants
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch
import java.time.YearMonth

enum class LedgerViewMode {
    Card,
    List,
    Table,
}

enum class LedgerDataQualityFilter {
    MissingAccountingDate,
    MissingCategory,
    ConfirmedWithoutImage,
}

enum class LedgerMonthsLoadState {
    Unknown,
    Loading,
    Loaded,
    Failed,
}

enum class LedgerExportOutcome {
    Saved,
    Cancelled,
    Failed,
}

data class LedgerSummaryUi(
    val amountsByCurrency: Map<String?, Long?> = emptyMap(),
    val itemCount: Int = 0,
    val monthFilter: String = "",
    val syncing: Boolean = false,
    val lastSyncAt: String? = null,
    val readOnly: Boolean = false,
)

data class LedgerFilterUi(
    val monthFilter: String = "",
    val categoryFilter: String = "",
    val tagFilter: String = "",
    val query: String = "",
    val dataQualityFilter: LedgerDataQualityFilter? = null,
    val hasFilters: Boolean = false,
)

private data class LedgerSyncKey(val missingAccountingDate: Boolean)

data class LedgerUiState(
    // Typed confirmed stream (Refund/Chargeback/Reversal 纵向片): expense root
    // rows + offset event rows. Sums/grouping read ONLY the server-owned
    // streamDate/streamAmountCents; batch selection resolves via asExpenseRoot().
    val items: List<ConfirmedStreamItem> = emptyList(),
    val categories: List<String> = DEFAULT_EXPENSE_CATEGORIES,
    val tags: List<String> = emptyList(),
    val months: List<String> = emptyList(),
    val monthsLoadState: LedgerMonthsLoadState = LedgerMonthsLoadState.Unknown,
    val readOnly: Boolean = false,
    val exportFile: CsvExport? = null,
    val exportDestinationPending: Boolean = false,
    val monthFilter: String = "",
    val monthReady: Boolean = true,
    val categoryFilter: String = "",
    val tagFilter: String = "",
    val query: String = "",
    val dataQualityFilter: LedgerDataQualityFilter? = null,
    val viewMode: LedgerViewMode = LedgerViewMode.List,
    val lastSyncAt: String? = null,
    val syncing: Boolean = false,
    val syncedInCurrentSession: Boolean = false,
    val exporting: Boolean = false,
    val creatingManual: Boolean = false,
    // ADR-0042 Slice C: multi-select + batch-edit state. selectionMode toggles
    // the contextual action bar + per-row checkboxes; selectedIds is the set of
    // expense ids the bulk edit fans out over; applyingBatch gates the sheet
    // while the fan-out runs.
    val selectionMode: Boolean = false,
    val selectedIds: Set<Long> = emptySet(),
    // Preview the same root objects as the batch command, including selections outside the current filter.
    val selectedExpenses: List<Expense> = emptyList(),
    // Whether ANY selected expense already has tags — drives the destructive
    // replace-tags confirm dialog. Computed in the VM from the full synced list
    // (the same source the fan-out resolves targets from), NOT the filtered view,
    // so a filter change can't slip a tagged row past the confirm gate.
    val selectedHaveTags: Boolean = false,
    val applyingBatch: Boolean = false,
    // A receipt closes the sheet. Failure stays in the same form with its reason and inputs intact.
    val batchDone: Boolean = false,
    val message: UiText? = null,
    val messageTone: MessageTone = MessageTone.Neutral,
    // Manual-create sheet outcome channel: the sheet stays open on failure
    // (so the typed form survives), shows [manualCreateError] inline, and only
    // closes once [manualCreateResult] contains the saved original — the screen acks both via
    // manualCreateSettled() (mirrors ExpenseEditUiState.done).
    val manualCreateResult: Expense? = null,
    val manualCreateError: UiText? = null,
    // Most-recently-used merchants (with their last category) derived from the
    // FULL confirmed cache (not the filtered view) — quick-fill chips on the
    // manual-entry sheet. A tap is a manual fill, so the "AI only fills blanks"
    // rule doesn't apply.
    val recentMerchants: List<RecentMerchant> = emptyList(),
    /** 账本币种（R13-6）：VM 由列表信封 capability 注入；null=未确认 → 手记禁提交
     *  （JPY 安装下速记不再按 CNY 默认币种落 FX 放大）。 */
    val ledgerCurrency: CurrencyCode? = null,
    val sessionBindingKey: String = "",
    val undatedExpenseCountsByCurrency: Map<String?, Int> = emptyMap(),
    /** Display only, from the whole synced stream (not the filtered view): totals then name their ISO code. */
    val multiCurrencyLedger: Boolean = false,
) {
    val undatedExpenseCount: Int get() = undatedExpenseCountsByCurrency.values.sum()
    val selectedCount: Int get() = selectedIds.size

    /**
     * 8.4: true only during the very first sync ever — no cached items, a sync
     * in flight, and no prior sync timestamp (fresh install). LedgerScreen shows
     * a skeleton list instead of the empty-state card in this window. A returning
     * user always has a non-null [lastSyncAt], so this never masks the genuine
     * "no expenses yet" empty state. Pure derivation, unit-testable.
     */
    val isFirstSync: Boolean
        get() = syncing && !hasReadableData

    val showPageRefresh: Boolean
        get() = syncing && !hasReadableData

    private val hasReadableData: Boolean
        get() = items.isNotEmpty() || lastSyncAt != null || syncedInCurrentSession

    val summary: LedgerSummaryUi
        get() = LedgerSummaryUi(
            // Page header totals = signed contributions grouped by recorded currency
            // (refund/chargeback negative, reversal & reversed root zero). Never
            // gross amountCents, never lineage net.
            amountsByCurrency = confirmedStreamAmountsByCurrency(items).let { amounts ->
                if (monthFilter.isBlank()) amounts
                else amounts + undatedExpenseCountsByCurrency.keys.associateWith { null }
            },
            itemCount = items.size,
            monthFilter = monthFilter,
            syncing = syncing,
            lastSyncAt = lastSyncAt,
            readOnly = readOnly,
        )

    val filter: LedgerFilterUi
        get() = LedgerFilterUi(
            monthFilter = monthFilter,
            categoryFilter = categoryFilter,
            tagFilter = tagFilter,
            query = query,
            dataQualityFilter = dataQualityFilter,
            hasFilters = monthFilter.isNotBlank() ||
                categoryFilter.isNotBlank() ||
                tagFilter.isNotBlank() ||
                query.isNotBlank() ||
                dataQualityFilter != null,
        )
}

class LedgerViewModel(
    private val repository: LedgerActions,
    private val debts: DebtActions,
    private val onDataChanged: () -> Unit = {},
    private val calendars: LedgerCalendarReader? = null,
    initialDataQualityFilter: LedgerDataQualityFilter? = null,
) : ViewModel() {
    /** Fired only when a ledger write changes the budget advisor's
     *  confirmed-expense inputs: manual create, and batch applies that move
     *  CATEGORY (never tag-only batches — tags are not in the advisor
     *  payload). var per the repository seam idiom — wired in LedgerRoute. */
    internal var onAdviceInputsChanged: () -> Unit = {}
    private val _uiState = MutableStateFlow(
        LedgerUiState(
            readOnly = !repository.canModifyLedger(),
            lastSyncAt = repository.lastConfirmedSyncAt(),
            monthReady = initialDataQualityFilter != null,
            dataQualityFilter = initialDataQualityFilter,
        ),
    )
    val uiState: StateFlow<LedgerUiState> = _uiState.asStateFlow()
    private var monthSelected = initialDataQualityFilter != null
    private var resolvingMonth = false
    private var allConfirmed: List<ConfirmedStreamItem> = emptyList()
    private var inFlightSyncKey: LedgerSyncKey? = null

    init {
        viewModelScope.launch {
            debts.observeReadAccessDenials().collect { denial ->
                if (denial.binding != calendars?.currentBinding()) return@collect
                currencyResolutionGeneration++
                _uiState.update { it.copy(ledgerCurrency = null) }
            }
        }
        loadCategories()
        loadTags()
        loadMonths()
        // R13-6 + R15a-2：解析账本币种（信封 capability 严格解析，未知 → 手记禁提交）；
        // 代际守卫 last-writer-wins，写尝试时可重解析（一次性门闩解除）。
        viewModelScope.launch { refreshLedgerCurrency() }
        viewModelScope.launch {
            repository.observeConfirmedStream().collect { streamItems ->
                allConfirmed = streamItems
                _uiState.update { state ->
                    state.copy(
                        // Keep the replace-gate flag honest if the synced data
                        // changes while a selection is open. Selection ids are
                        // root ids; offset rows carry the same root, so `any`
                        // over the stream is equivalent to roots-only.
                        selectedHaveTags = state.selectionMode &&
                            streamItems.any { it.root.id in state.selectedIds && !it.root.tags.isNullOrBlank() },
                        // MRU quick-fill is a root-bill vocabulary: dedupe the
                        // root carried by every entry so a much-refunded bill
                        // can't dominate the chips.
                        recentMerchants = recentLedgerMerchants(streamItems.map { it.root }.distinctBy { it.id }),
                        multiCurrencyLedger = confirmedStreamRecordsSeveralCurrencies(streamItems),
                    ).withFilteredItems(streamItems)
                }
            }
        }
        sync()
    }

    private fun resolveMonth() {
        resolvingMonth = true
        _uiState.update { it.copy(syncing = true, message = null) }
        viewModelScope.launch {
            val binding = calendars?.currentBinding()
            val result = calendars.newTaskMonth(binding)
            if (binding != calendars?.currentBinding() || monthSelected) return@launch
            resolvingMonth = false
            val month = result.getOrNull()
            _uiState.update { it.copy(monthFilter = month.orEmpty(), monthReady = month != null, syncing = false,
                message = result.monthReadMessage(), messageTone = if (result.isFailure) MessageTone.Danger else MessageTone.Info)
                .withFilteredItems(allConfirmed) }
            if (month != null) sync()
        }
    }

    private fun loadCategories() {
        viewModelScope.launch {
            repository.categories()
                .onSuccess { categories -> _uiState.update { it.copy(categories = categories) } }
                .onFailure { _uiState.update { it.copy(categories = DEFAULT_EXPENSE_CATEGORIES) } }
        }
    }

    private fun loadMonths() {
        viewModelScope.launch {
            _uiState.update { it.copy(monthsLoadState = LedgerMonthsLoadState.Loading) }
            repository.months()
                .onSuccess { months ->
                    _uiState.update {
                        it.copy(
                            months = months,
                            monthsLoadState = LedgerMonthsLoadState.Loaded,
                        )
                    }
                }
                .onFailure {
                    _uiState.update { it.copy(monthsLoadState = LedgerMonthsLoadState.Failed) }
                }
        }
    }

    private fun loadTags() {
        viewModelScope.launch {
            repository.tags()
                .onSuccess { tags -> _uiState.update { it.copy(tags = tags) } }
        }
    }

    fun refreshVocabulary() {
        loadCategories()
        loadTags()
    }

    private fun LedgerUiState.withFilteredItems(streamItems: List<ConfirmedStreamItem>): LedgerUiState {
        if (!monthReady) return copy(items = emptyList(), undatedExpenseCountsByCurrency = emptyMap())
        val undated = filterItems(streamItems, copy(monthFilter = "", dataQualityFilter = LedgerDataQualityFilter.MissingAccountingDate))
        return copy(
            items = filterItems(streamItems, this),
            selectedExpenses = streamItems.mapNotNull { it.asExpenseRoot() }.filter { it.id in selectedIds },
            undatedExpenseCountsByCurrency = undated.groupingBy { it.root.homeCurrencyCode }.eachCount(),
        )
    }

    private fun filterItems(
        streamItems: List<ConfirmedStreamItem>,
        state: LedgerUiState,
    ): List<ConfirmedStreamItem> {
        val normallyFiltered = filterConfirmedStreamItems(
            items = streamItems,
            criteria = ExpenseFilterCriteria(
                month = state.monthFilter,
                category = state.categoryFilter,
                tag = state.tagFilter,
                query = state.query,
            ),
        )
        // Data-quality calibers are root-bill predicates (uncategorized /
        // missing image): offset event rows never match them.
        return when (state.dataQualityFilter) {
            LedgerDataQualityFilter.MissingAccountingDate ->
                normallyFiltered.filter { it is ConfirmedStreamItem.ExpenseRow && it.streamDate == null }
            LedgerDataQualityFilter.MissingCategory ->
                // Same serverCategory-first caliber as the inbox (pendingNeedsCategory).
                normallyFiltered.filter { item ->
                    item.asExpenseRoot()?.let { isUncategorizedExpenseCategory(it.serverCategory ?: it.category) } == true
                }
            LedgerDataQualityFilter.ConfirmedWithoutImage ->
                // Mirrors the backend predicate: image_path IS NULL OR image_deleted_at IS NOT NULL.
                normallyFiltered.filter { item ->
                    item.asExpenseRoot()?.let { !it.hasImage || it.imageDeletedAt != null } == true
                }
            null -> normallyFiltered
        }
    }

    fun setMonthFilter(value: String) {
        if (value.isNotBlank() && runCatching { YearMonth.parse(value) }.isFailure) return
        val wasReady = _uiState.value.monthReady
        monthSelected = true
        resolvingMonth = false
        _uiState.update { state ->
            state.copy(monthFilter = value, monthReady = true, syncing = false, message = null).withFilteredItems(allConfirmed)
        }
        if (!wasReady) sync()
    }

    fun setCategoryFilter(value: String) {
        _uiState.update { state ->
            val next = state.copy(categoryFilter = value, dataQualityFilter = null)
            next.withFilteredItems(allConfirmed)
        }
    }

    /**
     * 一次落位统计页的月份、分类和标签，清除流水页原搜索及体检条件。
     * 无标签的报告也必须替换先前标签，保证明细与来源报告使用同一范围。
     */
    fun applyDrillFilter(month: String, category: String, tag: String = "") {
        monthSelected = true
        resolvingMonth = false
        _uiState.update { state ->
            val next = state.copy(
                monthFilter = month,
                monthReady = true,
                categoryFilter = category,
                tagFilter = tag,
                query = "",
                dataQualityFilter = null,
            )
            next.withFilteredItems(allConfirmed)
        }
        // The source report may have read another client's newer facts.
        sync()
    }

    /**
     * Data Quality enters Transactions with an explicit filter instead of a bare tab switch.
     * Clear ordinary filters so the issue context starts ledger-wide, then sync that scope.
     */
    fun applyDataQualityFilter(filter: LedgerDataQualityFilter) {
        monthSelected = true
        resolvingMonth = false
        _uiState.update { state ->
            val next = state.copy(
                monthFilter = "",
                monthReady = true,
                categoryFilter = "",
                tagFilter = "",
                query = "",
                dataQualityFilter = filter,
            )
            next.withFilteredItems(allConfirmed)
        }
        sync()
    }

    fun setTagFilter(value: String) {
        _uiState.update { state ->
            state.copy(tagFilter = value).withFilteredItems(allConfirmed)
        }
    }

    fun setQuery(value: String) {
        _uiState.update { state ->
            state.copy(query = value).withFilteredItems(allConfirmed)
        }
    }

    fun setViewMode(value: LedgerViewMode) {
        _uiState.update { state -> state.copy(viewMode = value) }
    }

    fun clearFilters() {
        val wasReady = _uiState.value.monthReady
        monthSelected = true
        resolvingMonth = false
        _uiState.update { state ->
            val next = state.copy(
                monthFilter = "",
                monthReady = true,
                categoryFilter = "",
                tagFilter = "",
                query = "",
                dataQualityFilter = null,
            )
            next.withFilteredItems(allConfirmed)
        }
        if (!wasReady) sync()
    }

    fun sync() {
        if (resolvingMonth) return
        if (!_uiState.value.monthReady) { resolveMonth(); return }
        val key = _uiState.value.toSyncKey()
        if (inFlightSyncKey == key) return
        inFlightSyncKey = key
        viewModelScope.launch {
            try {
                _uiState.update {
                    it.copy(
                        readOnly = !repository.canModifyLedger(),
                        syncing = true,
                        syncedInCurrentSession = false,
                        message = null,
                        messageTone = MessageTone.Neutral,
                    )
                }
                repository.syncConfirmed(missingAccountingDate = key.missingAccountingDate)
                    .onSuccess {
                        _uiState.update {
                            it.copy(
                                syncing = false,
                                syncedInCurrentSession = true,
                                lastSyncAt = repository.lastConfirmedSyncAt(),
                                message = UiText.res(R.string.ledger_msg_sync_done),
                                messageTone = MessageTone.Success,
                            )
                        }
                    }
                    .onFailure { error ->
                        _uiState.update {
                            it.copy(
                                syncing = false,
                                syncedInCurrentSession = false,
                                message = error.toUiText(R.string.ledger_msg_sync_failed),
                                messageTone = MessageTone.Danger,
                            )
                        }
                    }
            } finally {
                finishSync(key)
            }
        }
    }

    private fun LedgerUiState.toSyncKey(): LedgerSyncKey =
        LedgerSyncKey(
            missingAccountingDate = dataQualityFilter == LedgerDataQualityFilter.MissingAccountingDate,
        )

    private fun finishSync(key: LedgerSyncKey) {
        if (inFlightSyncKey == key) {
            inFlightSyncKey = null
        }
    }

    fun exportCsv() {
        viewModelScope.launch {
            val filters = _uiState.value
            if (filters.exporting || filters.exportFile != null) return@launch
            if (filters.dataQualityFilter != null) {
                // The export endpoint only scopes by month/category/tag; the
                // data-quality filter is client-side. Refuse rather than
                // silently exporting the wider unfiltered scope.
                _uiState.update {
                    it.copy(
                        message = UiText.res(R.string.ledger_msg_export_data_quality_filter_active),
                        messageTone = MessageTone.Info,
                    )
                }
                return@launch
            }
            if (filters.items.isEmpty()) {
                _uiState.update {
                    it.copy(
                        message = UiText.res(R.string.ledger_msg_export_empty),
                        messageTone = MessageTone.Info,
                    )
                }
                return@launch
            }
            _uiState.update { it.copy(exporting = true, message = null, messageTone = MessageTone.Neutral) }
            repository.exportConfirmedCsv(
                month = filters.monthFilter,
                category = filters.categoryFilter,
                tag = filters.tagFilter,
            )
                .onSuccess { exportFile ->
                    _uiState.update {
                        it.copy(
                            exportFile = exportFile,
                            exporting = false,
                            message = UiText.res(R.string.ledger_msg_export_pick_location),
                            messageTone = MessageTone.Info,
                        )
                    }
                }
                .onFailure { error ->
                    _uiState.update {
                        it.copy(
                            exporting = false,
                            message = error.toUiText(R.string.ledger_msg_export_failed),
                            messageTone = MessageTone.Danger,
                        )
                    }
                }
        }
    }

    fun createManualExpense(draft: ExpenseDraft, expectedBinding: LogicalSessionBinding? = null) {
        if (_uiState.value.creatingManual) return
        viewModelScope.launch {
            if (blockManualCreateIfUnwritable(draft)) return@launch
            if (draft.amountCents == null && draft.originalAmountMinor == null) {
                _uiState.update {
                    it.copy(
                        message = UiText.res(R.string.error_amount_required),
                        messageTone = MessageTone.Danger,
                    )
                }
                return@launch
            }
            _uiState.update {
                it.copy(
                    creatingManual = true,
                    message = null,
                    messageTone = MessageTone.Neutral,
                    manualCreateError = null,
                )
            }
            // R15b-1：离线乐观行按 VM 确认的账本币种落 home（门已保证非 null）——
            // JPY 安装手记乐观行与同步后权威行同口径。
            repository.createManualExpense(draft.copy(ledgerHomeCurrency = draft.ledgerHomeCurrency ?: _uiState.value.ledgerCurrency), expectedBinding)
                .onSuccess { expense ->
                    val createdMonth = expenseLedgerMonth(expense)
                    val resolvedDefaultMonth = createdMonth != null && resolvingMonth
                    if (createdMonth != null) {
                        monthSelected = true
                        resolvingMonth = false
                    }
                    loadCategories()
                    loadTags()
                    loadMonths()
                    _uiState.update { state ->
                        val next = state.copy(
                            creatingManual = false,
                            manualCreateResult = expense,
                            monthFilter = createdMonth ?: state.monthFilter,
                            monthReady = state.monthReady || createdMonth != null,
                            syncing = if (resolvedDefaultMonth) false else state.syncing,
                            categoryFilter = "",
                            tagFilter = "",
                            message = if (expense.pendingSync) {
                                UiText.res(R.string.ledger_msg_manual_saved_offline)
                            } else {
                                UiText.res(R.string.ledger_msg_manual_saved)
                            },
                            messageTone = if (expense.pendingSync) MessageTone.Info else MessageTone.Success,
                        )
                        next.withFilteredItems(allConfirmed)
                    }
                    // A fresh confirmed expense is always an advisor input.
                    onDataChanged().also { onAdviceInputsChanged() }
                }
                .onFailure { error ->
                    // Surfaced INSIDE the still-open sheet (not page-level
                    // message): the sheet covers the page, and closing it on
                    // failure would destroy the typed form.
                    _uiState.update {
                        it.copy(creatingManual = false, manualCreateError = error.toUiText(R.string.ledger_msg_manual_save_failed))
                    }
                }
        }
    }

    /** Screen ack after the manual-create sheet closed (success) or was
     *  dismissed (gives up a failed attempt) — clears the outcome channel. */
    fun manualCreateSettled() {
        _uiState.update { it.copy(manualCreateResult = null, manualCreateError = null) }
    }

    /** 手记可写性门（R13-6）：只读账本或账本币种未确认时亮错并返回 true。 */
    private suspend fun blockManualCreateIfUnwritable(draft: ExpenseDraft): Boolean {
        if (!repository.canModifyLedger()) {
            _uiState.update {
                it.copy(
                    readOnly = true,
                    creatingManual = false,
                    message = readOnlyMessage(),
                    messageTone = MessageTone.Danger,
                )
            }
            return true
        }
        if (draft.ledgerHomeCurrency != null) return false
        // R13-6 + R15a-2：账本币种未确认时先重解析再裁决 —— 离线冷启动的一次性门闩解除
        // （init 解析失败后网络恢复，写尝试自带重解析，不再会话级锁死）；仍 null 才拦截
        // （不落 CNY 默认币种落 FX 放大；sheet 的初始币种已由 ledgerCurrency 引导，
        // 此为用户变更选择器后仍未知来源的兜底防线）。
        if (_uiState.value.ledgerCurrency == null) refreshLedgerCurrency()
        if (_uiState.value.ledgerCurrency == null) {
            _uiState.update {
                it.copy(
                    creatingManual = false,
                    manualCreateError = UiText.res(R.string.currency_unconfirmed_write_blocked),
                )
            }
            return true
        }
        return false
    }

    private var currencyResolutionGeneration = 0L

    suspend fun prepareManualEntry(): CurrencyCode? {
        if (!repository.canModifyLedger()) return null
        return resolveLedgerCurrency()
    }

    suspend fun resolveLedgerCurrency(): CurrencyCode? {
        refreshLedgerCurrency()
        return _uiState.value.ledgerCurrency
    }

    /** （重新）解析账本币种（R15a-2）：代际守卫 last-writer-wins —— 并发解析旧结果不得
     *  后于新结果落定（快速切账本/恢复重试乱序安全）。 */
    private suspend fun refreshLedgerCurrency() {
        val generation = ++currencyResolutionGeneration
        val resolved = debts.listDebts().fold(
            onSuccess = { CurrencyCode.fromStorageKeyOrNull(it.value.ledgerHomeCurrencyCode) },
            onFailure = { _uiState.value.ledgerCurrency },
        )
        _uiState.update {
            if (generation != currencyResolutionGeneration) return@update it
            it.copy(ledgerCurrency = resolved)
        }
    }

    // ADR-0042 Slice C — multi-select + batch edit -------------------------

    fun enterSelection(initialId: Long? = null) {
        _uiState.update {
            it.withSelection(
                if (initialId != null) it.selectedIds + initialId else it.selectedIds,
                allConfirmed,
            )
        }
    }

    fun exitSelection() {
        _uiState.update { it.copy(selectionMode = false, selectedIds = emptySet(), selectedExpenses = emptyList(), selectedHaveTags = false) }
    }

    fun toggleSelected(id: Long) {
        _uiState.update { state ->
            val next = if (id in state.selectedIds) state.selectedIds - id else state.selectedIds + id
            // Leaving selection mode entirely is an explicit action (exitSelection);
            // unticking the last row keeps the bar open so the user can re-pick.
            state.withSelection(next, allConfirmed)
        }
    }

    /** Select every expense root currently visible under the active filters.
     *  Offset event rows are never batch-command targets (no checkbox), so they
     *  contribute nothing here either. */
    fun selectAllVisible() {
        _uiState.update { state ->
            state.withSelection(state.items.mapNotNull { it.asExpenseRoot()?.id }.toSet(), allConfirmed)
        }
    }

    fun applyBatchCategory(category: String, reason: String) = applyBatch(category = category, tags = null, reason = reason)

    fun applyBatchTags(tags: String, reason: String) = applyBatch(category = null, tags = tags, reason = reason)

    private fun prepareBatchTargets(reason: String): List<Expense>? {
        // Synchronous re-entry guard: applyingBatch is flipped synchronously below (BEFORE the
        // launch), so a double-tap during the dispatch+recomposition window can't fire a second
        // fan-out — the second would capture the same rowVersions, hit OCC conflicts on the
        // just-bumped rows, and report spurious failures. The `!applying` button disable lags
        // a frame; this guard closes the window deterministically.
        if (_uiState.value.applyingBatch) return null
        // A1: 批量更正必须有自然语言 reason（backend batch contract 必填）。
        // 本地拦截并保持 sheet 打开（不置 batchDone），让用户补一句话而不是重来。
        if (reason.isBlank()) {
            _uiState.update {
                it.copy(
                    applyingBatch = false,
                    message = UiText.res(R.string.ledger_msg_batch_reason_required),
                    messageTone = MessageTone.Danger,
                )
            }
            return null
        }
        if (!repository.canModifyLedger()) {
            _uiState.update {
                it.copy(
                    readOnly = true,
                    applyingBatch = false,
                    message = readOnlyMessage(),
                    messageTone = MessageTone.Danger,
                )
            }
            return null
        }
        val selected = _uiState.value.selectedIds
        // Resolve to the full Expense objects (each carries its own rowVersion
        // token) from the synced confirmed cache, not the filtered view. Only
        // expense root rows are batch targets.
        val targets = allConfirmed.mapNotNull { it.asExpenseRoot() }.filter { it.id in selected }
        if (targets.isEmpty() || targets.size != selected.size) {
            // Do not silently narrow the command if a selected record disappeared after preview.
            _uiState.update {
                it.copy(
                    batchDone = false,
                    message = UiText.res(if (selected.isEmpty()) R.string.ledger_msg_batch_no_selection
                        else R.string.ledger_bulk_selection_unavailable),
                    messageTone = MessageTone.Danger,
                )
            }
            return null
        }
        _uiState.update { it.copy(applyingBatch = true, message = null, messageTone = MessageTone.Neutral) }
        return targets
    }

    private fun applyBatch(category: String?, tags: String?, reason: String) {
        val targets = prepareBatchTargets(reason) ?: return
        viewModelScope.launch {
            repository.applyConfirmedBatch(targets, category = category, tags = tags, reason = reason.trim())
                .onSuccess { result ->
                    // A freshly-applied category / tag may be new — refresh the
                    // filter chips so it shows up immediately.
                    loadCategories()
                    loadTags()
                    _uiState.update {
                        it.copy(
                            applyingBatch = false,
                            batchDone = true,
                            selectionMode = false,
                            selectedIds = emptySet(),
                            selectedExpenses = emptyList(),
                            selectedHaveTags = false,
                            message = batchResultMessage(result),
                            messageTone = batchResultTone(result),
                        )
                    }
                    if (result.updated > 0) {
                        onDataChanged()
                        // Category moves the advisor's aggregates; tags-only does not.
                        if (category != null) onAdviceInputsChanged()
                    }
                }
                .onFailure { error ->
                    // Keep the original form for a retry; the sheet renders the same error inline.
                    _uiState.update {
                        it.copy(
                            applyingBatch = false,
                            batchDone = false,
                            message = error.toUiText(R.string.ledger_msg_batch_failed),
                            messageTone = MessageTone.Danger,
                        )
                    }
                }
        }
    }

    /** Screen ack after the batch-edit sheet closed (success or failure) —
     *  clears the one-shot outcome channel so it can't re-close the next sheet. */
    fun batchSettled() {
        _uiState.update { it.copy(batchDone = false) }
    }

    /**
     * Honest partial-success copy: the fan-out is non-atomic, so synced /
     * queued / failed are reported separately rather than a single "done".
     *
     * ADR-0044: a dynamic multi-segment sentence (0–3 count clauses, zero
     * clauses omitted) that a single format resource cannot express — each
     * clause is its own resourced [UiText.Res] and [UiText.Compound] joins
     * them at the presentation layer, where [LedgerScreen] now renders
     * `state.message`.
     */
    /** A1: 原子批量更正的诚实结果文案（与 Web `_confirmed_batch_result_message` 同义）：
     *  已更新 / 跳过（不属于当前账本）/ 跳过（不是已入账），不再出现 queued/partial。 */
    private fun batchResultMessage(result: BatchApplyResult): UiText {
        val parts = buildList {
            if (result.updated > 0) add(UiText.res(R.string.ledger_msg_batch_part_updated, result.updated))
            if (result.skippedNotFound > 0) {
                add(UiText.res(R.string.ledger_msg_batch_part_skipped_not_found, result.skippedNotFound))
            }
            if (result.skippedNotConfirmed > 0) {
                add(UiText.res(R.string.ledger_msg_batch_part_skipped_not_confirmed, result.skippedNotConfirmed))
            }
            if (result.refreshPending) add(UiText.res(R.string.ledger_msg_batch_refresh_pending))
        }
        if (parts.isEmpty()) return UiText.res(R.string.ledger_msg_batch_none)
        return UiText.compound(parts, "；")
    }

    fun exportLaunchHandled() {
        // Activity Result retains the picker, not our downloaded bytes. Keep
        // them in this owner across recreation until its result is settled.
        _uiState.update { it.copy(exportDestinationPending = true) }
    }

    fun exportFinished(outcome: LedgerExportOutcome) {
        val (message, tone) = when (outcome) {
            LedgerExportOutcome.Saved -> R.string.ledger_msg_export_succeeded to MessageTone.Success
            LedgerExportOutcome.Cancelled -> R.string.ledger_msg_export_cancelled to MessageTone.Info
            LedgerExportOutcome.Failed -> R.string.ledger_msg_export_failed to MessageTone.Danger
        }
        _uiState.update {
            it.copy(
                exportFile = null,
                exportDestinationPending = false,
                message = UiText.res(message),
                messageTone = tone,
            )
        }
    }
}

private fun LedgerUiState.withSelection(
    ids: Set<Long>,
    allConfirmed: List<ConfirmedStreamItem>,
): LedgerUiState = copy(
    selectionMode = true,
    selectedIds = ids,
    selectedExpenses = allConfirmed.mapNotNull { it.asExpenseRoot() }.filter { it.id in ids },
    // From allConfirmed (the fan-out's target source), not the filtered view.
    // Ids are root ids; an offset row's root answers the same predicate.
    selectedHaveTags = allConfirmed.any { it.root.id in ids && !it.root.tags.isNullOrBlank() },
)

private fun batchResultTone(result: BatchApplyResult): MessageTone = when {
    result.refreshPending -> MessageTone.Info
    result.updated > 0 -> MessageTone.Success
    else -> MessageTone.Info
}
