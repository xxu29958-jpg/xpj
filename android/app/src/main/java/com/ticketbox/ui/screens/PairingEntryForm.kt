package com.ticketbox.ui.screens

import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.saveable.listSaver
import androidx.compose.runtime.setValue
import com.ticketbox.data.repository.validateServerUrlInput
import com.ticketbox.ui.navigation.PairingQrLink
import com.ticketbox.ui.navigation.parsePairingHandoffInput
import com.ticketbox.ui.navigation.parsePairingQrLink

internal class PairingEntryForm(private val config: ServerUrlEntryConfig) {
    var serverUrl by mutableStateOf(config.defaultUrl)
        private set
    var pairingCode by mutableStateOf("")
        private set
    var origin by mutableStateOf<String?>(null)
        private set
    var invalid by mutableStateOf(false)
        private set
    val complete get() = !invalid && serverUrl.isNotBlank() && pairingCode.length == 8

    private fun accept(parsed: PairingQrLink?) {
        val allowAnyOrigin = config.showInput && serverUrl.isBlank()
        val current = runCatching { validateServerUrlInput(serverUrl) }.getOrNull()
        apply(parsed?.takeIf { allowAnyOrigin || (current != null && it.serverUrl == current) })
    }

    fun scan(raw: String) = accept(parsePairingQrLink(raw))

    fun paste(raw: String) = accept(parsePairingHandoffInput(raw, serverUrl))

    fun changeUrl(raw: String) {
        if (parsePairingQrLink(raw) != null || '\n' in raw || ' ' in raw.trim()) {
            paste(raw)
        } else {
            val normalized = runCatching { validateServerUrlInput(raw) }.getOrNull()
            val boundOrigin = origin
            serverUrl = raw
            if (boundOrigin != null && normalized != boundOrigin) {
                pairingCode = ""
                origin = null
            }
            invalid = false
        }
    }

    fun changeCode(raw: String) {
        if (pairingCode.length == 8 && raw.length == 9 && raw.startsWith(pairingCode) && raw.last().isDigit()) return
        if (MANUAL_DIGITS.matches(raw)) {
            pairingCode = raw.filter(Char::isDigit)
            origin = null
            invalid = false
        } else {
            paste(raw)
        }
    }

    private fun apply(link: PairingQrLink?) {
        invalid = link == null
        if (link != null) {
            origin = link.serverUrl
            serverUrl = link.serverUrl
            pairingCode = link.pairingCode
        }
    }

    companion object {
        private val MANUAL_DIGITS = Regex("""[0-9]{0,8}|[0-9]{4}[ \t][0-9]{1,4}""")

        fun saver(config: ServerUrlEntryConfig) = listSaver<PairingEntryForm, String>(
            save = { listOf(it.serverUrl, it.pairingCode, it.origin.orEmpty(), it.invalid.toString()) },
            restore = { PairingEntryForm(config).apply {
                serverUrl = it[0]
                pairingCode = it[1]
                origin = it[2].ifEmpty { null }
                invalid = it.getOrNull(3)?.toBooleanStrictOrNull() == true
            } },
        )
    }
}
