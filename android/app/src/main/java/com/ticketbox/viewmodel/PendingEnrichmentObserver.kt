package com.ticketbox.viewmodel

import com.ticketbox.domain.model.PendingEnrichmentOutcome
import com.ticketbox.domain.model.PendingEnrichmentTask
import com.ticketbox.domain.model.PendingUploadReceipt
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.CoroutineStart
import kotlinx.coroutines.Job
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch

data class PendingEnrichmentUiState(
    val activeCount: Int = 0,
    val feedback: PendingEnrichmentFeedback? = null,
)

data class PendingEnrichmentFeedback(
    val expenseId: Long,
    val kind: PendingEnrichmentFeedbackKind,
)

enum class PendingEnrichmentFeedbackKind {
    Updated,
    NoResult,
    AutoOcrDisabled,
    EnhancementFailed,
    ProviderConflict,
    Conflict,
    Failed,
    Cancelled,
    NotPending,
    Unavailable,
}

/**
 * Observes server-owned tasks from durable upload receipts. A reopened consumer
 * probes only receipts still present in its authoritative Pending list. Successful
 * history stays quiet; unfinished outcomes stay visible and active tasks resume polling.
 */
internal class PendingEnrichmentObserver(
    private val scope: CoroutineScope,
    private val fetchTask: suspend (String) -> Result<PendingEnrichmentTask>,
    private val canObserve: () -> Boolean,
    private val onStateChanged: (PendingEnrichmentUiState) -> Unit,
    private val onTerminal: () -> Unit,
    private val pollIntervalMs: Long = DEFAULT_POLL_INTERVAL_MS,
) {
    private val active = linkedMapOf<String, TrackedTask>()
    private val paused = linkedMapOf<String, PendingUploadReceipt>()
    private val observed = mutableSetOf<String>()
    private var latestFeedback: PendingEnrichmentFeedback? = null

    fun track(receipt: PendingUploadReceipt) {
        start(receipt, restoring = false)
    }

    val pausedTaskIds: Set<String> get() = paused.keys.toSet()

    fun restore(receipts: List<PendingUploadReceipt>, resumeIds: Set<String> = emptySet()) {
        val pendingIds = receipts.map { it.expenseId }.toSet()
        // A new upload can finish before it appears in the list; keep its active observation.
        val trackedIds = paused.values.map { it.expenseId } + listOfNotNull(latestFeedback?.expenseId)
        trackedIds.filterNot { it in pendingIds }.distinct().forEach { clear(it) }
        if (resumeIds.isNotEmpty() && canObserve()) retryPaused(resumeIds)
        receipts.forEach { start(it, restoring = true) }
    }

    private fun start(receipt: PendingUploadReceipt, restoring: Boolean) {
        if (!canObserve() || !observed.add(receipt.enrichmentTaskPublicId)) return
        latestFeedback = null

        val job = scope.launch(start = CoroutineStart.LAZY) {
            observe(receipt, restoring)
        }
        active[receipt.enrichmentTaskPublicId] = TrackedTask(receipt, job)
        emitState()
        job.start()
    }

    fun retryPaused(ids: Set<String> = pausedTaskIds) {
        if (!canObserve()) {
            clear()
            return
        }
        val receipts = ids.mapNotNull(paused::remove)
        receipts.forEach {
            observed.remove(it.enrichmentTaskPublicId)
            track(it)
        }
    }

    fun dismissFeedback() {
        latestFeedback = null
        emitState()
    }

    fun clear(expenseId: Long? = null) {
        val tasks = active.filterValues { expenseId == null || it.receipt.expenseId == expenseId }
        val pausedIds = paused.filterValues { expenseId == null || it.expenseId == expenseId }.keys
        (tasks.keys + pausedIds).forEach {
            active.remove(it)
            paused.remove(it)
            observed.remove(it)
        }
        if (expenseId == null) observed.clear()
        if (expenseId == null || latestFeedback?.expenseId == expenseId) latestFeedback = null
        tasks.values.forEach { it.job.cancel() }
        emitState()
    }

    private suspend fun observe(receipt: PendingUploadReceipt, restoring: Boolean) {
        var notifyTerminal = !restoring
        while (canObserve()) {
            val result = fetchTask(receipt.enrichmentTaskPublicId)
            if (!canObserve()) break
            val task = result.getOrElse {
                pause(receipt)
                return
            }
            if (task.status in POLLING_STATUSES) {
                notifyTerminal = true
                delay(pollIntervalMs)
                continue
            }
            val kind = task.toPendingEnrichmentFeedbackKind()
            val quietOnRestore = kind in setOf(PendingEnrichmentFeedbackKind.Updated, PendingEnrichmentFeedbackKind.NoResult,
                PendingEnrichmentFeedbackKind.AutoOcrDisabled)
            if (notifyTerminal || !quietOnRestore) {
                finish(receipt, kind)
            } else {
                discard(receipt.enrichmentTaskPublicId)
                // The Pending GET may have preceded this task's commit. Read once after that
                // known update, without replaying historical success feedback or the upload.
                if (task.status == "completed" && task.outcome == PendingEnrichmentOutcome.Updated) onTerminal()
            }
            return
        }
        discard(receipt.enrichmentTaskPublicId)
    }

    private fun pause(receipt: PendingUploadReceipt) {
        active.remove(receipt.enrichmentTaskPublicId)
        paused[receipt.enrichmentTaskPublicId] = receipt
        latestFeedback = receipt.feedback(PendingEnrichmentFeedbackKind.Unavailable)
        emitState()
    }

    private fun finish(receipt: PendingUploadReceipt, kind: PendingEnrichmentFeedbackKind) {
        active.remove(receipt.enrichmentTaskPublicId)
        paused.remove(receipt.enrichmentTaskPublicId)
        latestFeedback = receipt.feedback(kind)
        emitState()
        onTerminal()
    }

    private fun discard(publicId: String) {
        active.remove(publicId)
        paused.remove(publicId)
        emitState()
    }

    private fun emitState() {
        onStateChanged(
            PendingEnrichmentUiState(
                activeCount = active.size,
                feedback = latestFeedback ?: paused.values.firstOrNull()?.feedback(PendingEnrichmentFeedbackKind.Unavailable),
            ),
        )
    }

    private data class TrackedTask(
        val receipt: PendingUploadReceipt,
        val job: Job,
    )

    private companion object {
        const val DEFAULT_POLL_INTERVAL_MS = 1_000L
        val POLLING_STATUSES = setOf("queued", "running")
    }
}

private fun PendingUploadReceipt.feedback(kind: PendingEnrichmentFeedbackKind) = PendingEnrichmentFeedback(
    expenseId = expenseId,
    kind = kind,
)

internal fun PendingEnrichmentTask.toPendingEnrichmentFeedbackKind(): PendingEnrichmentFeedbackKind = when (status) {
    "completed" -> when (outcome) {
        PendingEnrichmentOutcome.Updated -> PendingEnrichmentFeedbackKind.Updated
        PendingEnrichmentOutcome.NoResult -> PendingEnrichmentFeedbackKind.NoResult
        PendingEnrichmentOutcome.AutoOcrDisabled -> PendingEnrichmentFeedbackKind.AutoOcrDisabled
        PendingEnrichmentOutcome.EnhancementFailed -> PendingEnrichmentFeedbackKind.EnhancementFailed
        PendingEnrichmentOutcome.ProviderConflict -> PendingEnrichmentFeedbackKind.ProviderConflict
        PendingEnrichmentOutcome.Conflict -> PendingEnrichmentFeedbackKind.Conflict
        PendingEnrichmentOutcome.NotPending -> PendingEnrichmentFeedbackKind.NotPending
        null -> PendingEnrichmentFeedbackKind.Failed
    }
    "cancelled" -> PendingEnrichmentFeedbackKind.Cancelled
    else -> PendingEnrichmentFeedbackKind.Failed
}
