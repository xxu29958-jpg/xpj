package com.ticketbox.ui.screens

import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.saveable.Saver
import androidx.compose.runtime.setValue
import com.squareup.moshi.JsonClass
import com.squareup.moshi.Moshi
import com.ticketbox.domain.model.CurrencyCode
import com.ticketbox.domain.model.Expense
import com.ticketbox.domain.model.ExpenseDraft
import java.util.UUID

@JsonClass(generateAdapter = true)
internal data class ManualEntrySnapshot(
    val binding: String,
    val basis: CurrencyCode? = null,
    val currency: CurrencyCode? = null,
    val draft: ManualExpenseSheetDraft? = null,
    val continueRequested: Boolean = false,
    val continued: Boolean = false,
    val submittedFingerprint: String? = null,
)

internal class LedgerManualEntrySession(private val binding: String) {
    private var basis: CurrencyCode? = null
    var currency by mutableStateOf<CurrencyCode?>(null)
        private set
    var editor by mutableStateOf<ManualDraftEditor?>(null)
        private set
    var continueRequested: Boolean = false
    var continued by mutableStateOf(false)
        private set
    var submittedFingerprint: String? = null
        private set
    private var restoredFingerprint: String? = null

    fun invalidateIfChanged(current: CurrencyCode?) {
        if (basis != current && currency != current) currency = null
        basis = current
    }

    fun prepared(value: CurrencyCode?) {
        currency = value
        if (value != null && editor == null) editor = ManualDraftEditor(ManualExpenseSheetInitials().toDraft(value))
    }

    fun discard() {
        editor = null
        continueRequested = false
        continued = false
        submittedFingerprint = null
        restoredFingerprint = null
        prepared(currency)
    }

    fun beginSubmit(draft: ExpenseDraft, continueEntry: Boolean): ExpenseDraft {
        val current = editor?.value
        val fp = current?.contentFingerprint()
        val priorFp = submittedFingerprint ?: restoredFingerprint
        val outgoing = if (priorFp != null && current != null && fp != priorFp) {
            val freshRef = UUID.randomUUID().toString()
            editor?.detachClientRef(freshRef)
            draft.copy(clientRef = freshRef)
        } else draft
        submittedFingerprint = editor?.value?.contentFingerprint() ?: fp
        restoredFingerprint = null
        continueRequested = continueEntry
        return outgoing
    }

    fun accepted(receipt: Expense, resolvedFunding: String = "[]"): Boolean {
        val original = editor ?: return false
        if (original.value.clientRef != receipt.clientRef) return false
        val priorFp = submittedFingerprint ?: restoredFingerprint
        val fpMatches = priorFp == null || original.value.contentFingerprint() == priorFp
        if (!fpMatches || !receipt.matchesSubmittedDraft(original.value)) {
            original.detachClientRef()
            submittedFingerprint = null
            restoredFingerprint = null
            continueRequested = false
            return false
        }
        submittedFingerprint = null
        restoredFingerprint = null
        val shouldContinue = continueRequested
        continueRequested = false
        continued = shouldContinue
        if (shouldContinue) original.startNext(resolvedFunding, currency ?: original.value.homeCurrency)
        else {
            editor = null
            if (currency != basis) currency = null
        }
        return true
    }

    fun snapshot() = ManualEntrySnapshot(binding, basis, currency, editor?.value, continueRequested, continued, submittedFingerprint)

    companion object {
        private val adapter = Moshi.Builder().build().adapter(ManualEntrySnapshot::class.java)
        fun restore(binding: String, saved: ManualEntrySnapshot) = LedgerManualEntrySession(binding).apply {
            if (binding == saved.binding) {
                basis = saved.basis
                currency = saved.currency
                editor = saved.draft?.let(::ManualDraftEditor)
                continueRequested = saved.continueRequested
                continued = saved.continued
                submittedFingerprint = saved.submittedFingerprint
                restoredFingerprint = saved.draft?.contentFingerprint()
            }
        }

        fun saver(binding: String) = Saver<LedgerManualEntrySession, String>(
            save = { adapter.toJson(it.snapshot()) }, restore = { restore(binding, requireNotNull(adapter.fromJson(it))) },
        )
    }
}
