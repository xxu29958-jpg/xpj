package com.ticketbox.data.repository

import com.ticketbox.data.local.ExpenseEntity
import com.ticketbox.data.local.ExpenseOffsetStreamEntity
import com.ticketbox.data.local.PendingMutationStatus
import com.ticketbox.data.local.PendingMutationType
import com.ticketbox.data.remote.dto.ConfirmedExpenseStreamItemDto
import com.ticketbox.data.remote.dto.ConfirmedStreamEntryKindDto
import com.ticketbox.data.remote.dto.ExpenseLineageStatusDto
import com.ticketbox.data.remote.dto.ExpenseOffsetKindDto
import com.ticketbox.domain.model.ConfirmedStreamItem
import com.ticketbox.domain.model.Expense
import com.ticketbox.domain.model.ManualExpenseSubmission
import com.ticketbox.domain.model.StreamOffset
import com.ticketbox.domain.model.normalizeExpenseCategory
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.map
import java.time.Instant
import java.time.LocalDate
import java.time.OffsetDateTime
import java.time.format.DateTimeParseException

internal data class ConfirmedStreamCacheItem(
    val root: ExpenseEntity,
    val offset: ExpenseOffsetStreamEntity?,
)

internal fun ConfirmedExpenseStreamItemDto.toConfirmedStreamCacheItem(
    ledgerId: String,
): ConfirmedStreamCacheItem {
    val isOffset = when (entryKind) {
        ConfirmedStreamEntryKindDto.Expense -> false
        ConfirmedStreamEntryKindDto.Offset -> true
    }
    if (isOffset != (offset != null)) {
        throw streamContractError("流水类型与退款事实不匹配")
    }
    if (root.status != "confirmed") {
        throw streamContractError("流水原账单不是已确认事实")
    }
    streamDate?.let(::requireConfirmedStreamDate)
    if (isOffset && streamDate == null) throw streamContractError("退款事实缺少入账日期")
    confirmedStreamSortInstant(streamSortTime)

    val rootEntity = root.toEntity(ledgerId).copy(
        streamDate = if (isOffset) null else streamDate,
        streamSortTime = if (isOffset) null else streamSortTime,
        streamSortId = if (isOffset) null else streamSortId,
        streamAmountCents = if (isOffset) null else streamAmountCents,
        lineageStatus = lineageStatus.wireValue,
        lineageHomeNetCents = lineageHomeNetCents,
    )
    val offsetEntity = offset?.let { projection ->
        ExpenseOffsetStreamEntity(
            ledgerId = ledgerId,
            publicId = projection.publicId,
            rootServerId = root.id,
            kind = projection.kind.wireValue,
            streamDate = requireNotNull(streamDate),
            streamSortTime = streamSortTime,
            streamSortId = streamSortId,
            streamAmountCents = streamAmountCents,
            amountCents = projection.amountCents,
            originalAmountMinor = projection.originalAmountMinor,
            originalCurrencyCode = projection.originalCurrencyCode,
            homeCurrencyCode = projection.homeCurrencyCode,
            category = projection.category,
        )
    }
    return ConfirmedStreamCacheItem(root = rootEntity, offset = offsetEntity)
}

internal val CATEGORY_INTENT_MUTATION_TYPES = setOf(
    PendingMutationType.CreateExpense,
    PendingMutationType.PatchExpense,
    PendingMutationType.ConfirmExpense,
    PendingMutationType.CorrectExpense,
)

internal data class RecordedCategoryIntent(
    val choice: String,
    val category: String?,
    val merchant: String? = null,
    val baseRowVersion: Long = 0L,
    val resultingRowVersion: Long = 0L,
)

internal class LocalExpenseIntentOverlay(
    private val submissionsByRef: Map<String, ManualExpenseSubmission> = emptyMap(),
    private val submissionsByServerId: Map<Long, ManualExpenseSubmission> = emptyMap(),
    private val intentsByRef: Map<String, RecordedCategoryIntent> = emptyMap(),
    private val intentsByServerId: Map<Long, List<RecordedCategoryIntent>> = emptyMap(),
    private val refreshVersionsByServerId: Map<Long, Long> = emptyMap(),
) {
    fun decorate(entity: ExpenseEntity, domain: Expense = entity.toDomain()): Expense {
        val submission = entity.clientRef?.let(submissionsByRef::get)
            ?: entity.serverId?.let(submissionsByServerId::get)
            ?: domain.originalSubmission
        val serverId = entity.serverId
        val oneOff = if (serverId != null) {
            resolveServerOneOff(entity, domain, serverId)
        } else {
            applyMatchingIntent(domain, domain.categoryOneOff, entity.clientRef?.let(intentsByRef::get))
        }
        return if (submission == domain.originalSubmission && oneOff == domain.categoryOneOff) {
            domain
        } else {
            domain.copy(originalSubmission = submission, categoryOneOff = oneOff)
        }
    }

    private fun resolveServerOneOff(entity: ExpenseEntity, domain: Expense, serverId: Long): Boolean {
        val rowVersion = entity.rowVersion
        val intents = intentsByServerId[serverId].orEmpty()
        val atRow = intents.lastOrNull { it.resultingRowVersion == rowVersion }
        val baseOneOff = entity.categoryOneOff ?: applyMatchingIntent(domain, domain.categoryOneOff, atRow)
        val requiredRefresh = maxOf(
            refreshVersionsByServerId[serverId] ?: 0L,
            intents.maxOfOrNull { it.resultingRowVersion } ?: 0L,
        )
        if (requiredRefresh <= rowVersion) return baseOneOff
        val singleStep = intents.lastOrNull {
            it.resultingRowVersion == requiredRefresh && it.baseRowVersion == rowVersion
        }
        return if (singleStep != null && intentMatchesDomain(domain, singleStep)) {
            singleStep.choice == "one_off"
        } else {
            true
        }
    }

    private fun applyMatchingIntent(domain: Expense, fallback: Boolean, intent: RecordedCategoryIntent?): Boolean =
        if (intent != null && intentMatchesDomain(domain, intent)) intent.choice == "one_off" else fallback

    private fun intentMatchesDomain(domain: Expense, intent: RecordedCategoryIntent): Boolean {
        val catOk = intent.category == null || normalizeExpenseCategory(intent.category) == domain.category
        val merOk = intent.merchant == null || intent.merchant.trim() == domain.merchant?.trim().orEmpty()
        return catOk && merOk
    }
}

private fun decodeCategoryIntent(
    wiring: ExpenseOfflineMutationWiring,
    row: OutboxRow,
): Pair<ManualExpenseSubmission?, RecordedCategoryIntent?> = when (row.type) {
    PendingMutationType.CreateExpense -> {
        val dto = decodeManualCreateRequest(wiring.manualCreateAdapter, wiring.recurringPaymentCreateAdapter, row.payloadJson)
        dto?.toDomain() to dto?.categoryChoice?.let { RecordedCategoryIntent(it, dto.category, dto.merchant) }
    }
    PendingMutationType.PatchExpense -> {
        val dto = runCatching { wiring.patchExpenseAdapter.fromJson(row.payloadJson) }.getOrNull()
        null to dto?.categoryChoice?.let { RecordedCategoryIntent(it, dto.category, dto.merchant) }
    }
    PendingMutationType.ConfirmExpense -> {
        val dto = runCatching { wiring.expenseStateTokenAdapter.fromJson(row.payloadJson)?.changes }.getOrNull()
        null to dto?.categoryChoice?.let { RecordedCategoryIntent(it, dto.category, dto.merchant) }
    }
    PendingMutationType.CorrectExpense -> {
        val req = runCatching { wiring.correctionAdapter.fromJson(row.payloadJson)?.request }.getOrNull()
            ?: runCatching { wiring.legacyCorrectionAdapter.fromJson(row.payloadJson) }.getOrNull()
        null to req?.categoryChoice?.let { RecordedCategoryIntent(it, req.category, req.merchant) }
    }
    else -> null to null
}

private fun targetClientRef(row: OutboxRow, sub: ManualExpenseSubmission?): String? =
    sub?.clientRef?.takeIf { it.isNotBlank() }
        ?: parseExpenseTargetRef(row.targetId)
            ?.takeIf { it.startsWith("local:") }
            ?.removePrefix("local:")
            ?.takeIf { it.isNotBlank() }

private class OverlayAccumulator {
    val submissionsByRef = mutableMapOf<String, ManualExpenseSubmission>()
    val submissionsByServerId = mutableMapOf<Long, ManualExpenseSubmission>()
    val intentsByRef = mutableMapOf<String, RecordedCategoryIntent>()
    val intentsByServerId = mutableMapOf<Long, MutableList<RecordedCategoryIntent>>()
    val refreshVersionsByServerId = mutableMapOf<Long, Long>()

    fun accept(wiring: ExpenseOfflineMutationWiring, row: OutboxRow) {
        val (sub, rawIntent) = decodeCategoryIntent(wiring, row)
        val ref = targetClientRef(row, sub)
        val acceptedServerId = acceptedServerIdFor(row)
        recordSubmission(sub, ref, acceptedServerId)
        recordRefreshVersion(row, acceptedServerId)
        if (rawIntent != null) recordIntent(row, rawIntent, ref, acceptedServerId)
    }

    private fun acceptedServerIdFor(row: OutboxRow): Long? =
        if (row.status == PendingMutationStatus.Done) expenseRefreshTargetId(row.targetId, row.receiptJson) else null

    private fun acceptedResultingRowVersion(row: OutboxRow): Long = when (row.type) {
        PendingMutationType.CreateExpense -> 1L
        PendingMutationType.ConfirmExpense ->
            expenseConfirmationReceiptSnapshot(row)?.rowVersion?.takeIf { it > 0L }
                ?: maxOf(0L, row.expectedRowVersion) + 1L
        else -> maxOf(0L, row.expectedRowVersion) + 1L
    }

    private fun recordRefreshVersion(row: OutboxRow, acceptedServerId: Long?) {
        if (row.status != PendingMutationStatus.Done || acceptedServerId == null) return
        val refreshVer = expenseRefreshVersion(row.lastError) ?: return
        refreshVersionsByServerId[acceptedServerId] = maxOf(refreshVersionsByServerId[acceptedServerId] ?: 0L, refreshVer)
    }

    private fun recordSubmission(sub: ManualExpenseSubmission?, ref: String?, acceptedServerId: Long?) {
        if (sub == null) return
        if (ref != null) submissionsByRef[ref] = sub
        if (acceptedServerId != null) submissionsByServerId[acceptedServerId] = sub
    }

    private fun recordIntent(row: OutboxRow, rawIntent: RecordedCategoryIntent, ref: String?, acceptedServerId: Long?) {
        if (row.status == PendingMutationStatus.Done) {
            val accepted = rawIntent.copy(
                baseRowVersion = row.expectedRowVersion,
                resultingRowVersion = acceptedResultingRowVersion(row),
            )
            if (ref != null) intentsByRef[ref] = accepted
            if (acceptedServerId != null) intentsByServerId.getOrPut(acceptedServerId) { mutableListOf() }.add(accepted)
        } else if (row.type == PendingMutationType.CreateExpense && ref != null) {
            intentsByRef[ref] = rawIntent
        }
    }

    fun build(): LocalExpenseIntentOverlay = LocalExpenseIntentOverlay(
        submissionsByRef, submissionsByServerId, intentsByRef, intentsByServerId, refreshVersionsByServerId,
    )
}

internal fun buildLocalExpenseIntentOverlay(
    wiring: ExpenseOfflineMutationWiring,
    rows: List<OutboxRow>,
): LocalExpenseIntentOverlay {
    if (rows.isEmpty()) return LocalExpenseIntentOverlay()
    val acc = OverlayAccumulator()
    rows.sortedBy { it.id }.forEach { row -> acc.accept(wiring, row) }
    return acc.build()
}

internal fun ExpenseOfflineMutationWiring.observeIntentOverlay(): Flow<LocalExpenseIntentOverlay> =
    outbox.observeActiveByTypes(CATEGORY_INTENT_MUTATION_TYPES, includeCompleted = true)
        .map { rows -> buildLocalExpenseIntentOverlay(this, rows) }

internal fun confirmedStreamFromCache(
    roots: List<ExpenseEntity>,
    offsets: List<ExpenseOffsetStreamEntity>,
    overlay: LocalExpenseIntentOverlay = LocalExpenseIntentOverlay(),
): List<ConfirmedStreamItem> {
    val rootsByServerId = roots.mapNotNull { root -> root.serverId?.let { it to root } }.toMap()
    val rootRows = roots.mapNotNull { root ->
        val date = root.streamDate
        val sortTime = root.streamSortTime ?: return@mapNotNull null
        val sortId = root.streamSortId ?: return@mapNotNull null
        val amount = root.streamAmountCents ?: return@mapNotNull null
        val lineage = root.lineage()
        val net = root.lineageHomeNetCents ?: throw streamContractError("原账单缺少净额")
        CachedConfirmedStreamRow(
            item = ConfirmedStreamItem.ExpenseRow(date, amount, overlay.decorate(root), lineage, net),
            sortTime = confirmedStreamSortInstant(sortTime),
            sortId = sortId,
            entryKind = ConfirmedStreamEntryKindDto.Expense,
        )
    }
    val offsetRows = offsets.map { offset ->
        val root = rootsByServerId[offset.rootServerId]
            ?: throw streamContractError("退款事实找不到原账单")
        val kind = ExpenseOffsetKindDto.fromWire(offset.kind)?.toDomain()
            ?: throw streamContractError("无法识别的退款事实类型")
        CachedConfirmedStreamRow(
            item = ConfirmedStreamItem.OffsetRow(
                streamDate = offset.streamDate,
                streamAmountCents = offset.streamAmountCents,
                root = overlay.decorate(root),
                lineageStatus = root.lineage(),
                lineageHomeNetCents = root.lineageHomeNetCents
                    ?: throw streamContractError("原账单缺少净额"),
                offset = StreamOffset(
                    publicId = offset.publicId,
                    kind = kind,
                    amountCents = offset.amountCents,
                    originalAmountMinor = offset.originalAmountMinor,
                    originalCurrencyCode = offset.originalCurrencyCode,
                    homeCurrencyCode = offset.homeCurrencyCode,
                    category = offset.category,
                ),
            ),
            sortTime = confirmedStreamSortInstant(offset.streamSortTime),
            sortId = offset.streamSortId,
            entryKind = ConfirmedStreamEntryKindDto.Offset,
        )
    }
    return (rootRows + offsetRows).sortedWith(
        compareByDescending<CachedConfirmedStreamRow> { it.item.streamDate }
            .thenByDescending { it.sortTime }
            .thenByDescending { it.sortId }
            .thenByDescending { it.entryKind.wireValue },
    ).map { it.item }
}

private data class CachedConfirmedStreamRow(
    val item: ConfirmedStreamItem,
    val sortTime: Instant,
    val sortId: Long,
    val entryKind: ConfirmedStreamEntryKindDto,
)

internal fun requireConfirmedStreamDate(value: String): String = try {
    LocalDate.parse(value)
    value
} catch (_: DateTimeParseException) {
    throw streamContractError("流水入账日期无效")
}

internal fun confirmedStreamSortInstant(value: String): Instant = try {
    OffsetDateTime.parse(value).toInstant()
} catch (_: DateTimeParseException) {
    throw streamContractError("流水排序时间无效")
}

private fun ExpenseEntity.lineage() = ExpenseLineageStatusDto.fromWire(lineageStatus)?.toDomain()
    ?: throw streamContractError("无法识别的账单净额状态")

private fun streamContractError(message: String) = RepositoryException(
    message = "账本流水暂时无法读取：$message，请升级应用或稍后重试。",
    errorCode = "confirmed_stream_contract_mismatch",
)
