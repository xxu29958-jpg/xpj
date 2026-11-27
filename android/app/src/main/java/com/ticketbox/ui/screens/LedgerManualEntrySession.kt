package com.ticketbox.ui.screens

import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.runtime.saveable.Saver
import com.squareup.moshi.JsonClass
import com.squareup.moshi.Moshi
import com.ticketbox.domain.model.CurrencyCode

@JsonClass(generateAdapter = true)
internal data class ManualEntrySnapshot(
    val binding: String, val basis: CurrencyCode? = null, val currency: CurrencyCode? = null,
    val draft: ManualExpenseSheetDraft? = null, val nextFunding: String? = null, val continued: Boolean = false,
)

internal class LedgerManualEntrySession(private val binding: String) {
    private var basis: CurrencyCode? = null
    var currency by mutableStateOf<CurrencyCode?>(null)
        private set
    var editor by mutableStateOf<ManualDraftEditor?>(null)
        private set
    var nextFunding: String? = null
    var continued by mutableStateOf(false)
        private set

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
        nextFunding = null
        continued = false
        prepared(currency)
    }

    fun accepted(ref: String?): Boolean {
        val original = editor ?: return false
        if (original.value.clientRef != ref) return false
        val funding = nextFunding
        nextFunding = null
        continued = funding != null
        if (funding != null) original.startNext(funding, currency ?: original.value.homeCurrency)
        else {
            editor = null
            if (currency != basis) currency = null
        }
        return true
    }

    fun snapshot() = ManualEntrySnapshot(binding, basis, currency, editor?.value, nextFunding, continued)

    companion object {
        private val adapter = Moshi.Builder().build().adapter(ManualEntrySnapshot::class.java)
        fun restore(binding: String, saved: ManualEntrySnapshot) = LedgerManualEntrySession(binding).apply {
            if (binding == saved.binding) {
                basis = saved.basis
                currency = saved.currency
                editor = saved.draft?.let(::ManualDraftEditor)
                nextFunding = saved.nextFunding
                continued = saved.continued
            }
        }

        fun saver(binding: String) = Saver<LedgerManualEntrySession, String>(
            save = { adapter.toJson(it.snapshot()) }, restore = { restore(binding, requireNotNull(adapter.fromJson(it))) },
        )
    }
}
