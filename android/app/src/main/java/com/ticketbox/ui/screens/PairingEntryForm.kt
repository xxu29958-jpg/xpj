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
    val complete get() = serverUrl.isNotBlank() && pairingCode.length == 8

    fun scan(raw: String) = apply(parsePairingQrLink(raw))

    fun paste(raw: String) {
        val parsed = parsePairingHandoffInput(raw, serverUrl)
        val current = runCatching { validateServerUrlInput(serverUrl) }.getOrNull()
        apply(parsed?.takeIf { config.showInput || it.serverUrl == current })
    }

    fun changeUrl(raw: String) {
        if (parsePairingQrLink(raw) != null) paste(raw) else {
            serverUrl = raw
            origin = null
            invalid = false
        }
    }

    fun changeCode(raw: String) {
        if ("://" in raw) paste(raw) else {
            pairingCode = raw.filter(Char::isDigit).take(8)
            origin = null
            invalid = false
        }
    }

    private fun apply(link: PairingQrLink?) {
        invalid = link == null
        origin = link?.serverUrl
        if (link != null) {
            serverUrl = link.serverUrl
            pairingCode = link.pairingCode
        }
    }

    companion object {
        fun saver(config: ServerUrlEntryConfig) = listSaver<PairingEntryForm, String>(
            save = { listOf(it.serverUrl, it.pairingCode, it.origin.orEmpty()) },
            restore = { PairingEntryForm(config).apply {
                serverUrl = it[0]
                pairingCode = it[1]
                origin = it[2].ifEmpty { null }
            } },
        )
    }
}
