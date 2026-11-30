package com.ticketbox.ui.navigation

import com.ticketbox.data.repository.validateServerUrlInput
import okhttp3.HttpUrl.Companion.toHttpUrlOrNull

data class PairingQrLink(val serverUrl: String, val pairingCode: String)

/** A scan is editable input for the existing enrollment command, never a session. */
fun parsePairingQrLink(raw: String): PairingQrLink? {
    if (raw.length > 2048) return null
    val url = raw.trim().toHttpUrlOrNull() ?: return null
    if (url.scheme != "https" || url.username.isNotEmpty() || url.password.isNotEmpty() ||
        url.encodedPath != "/web/auth/login" || url.query != null) return null
    val fragment = url.fragment ?: return null
    if (!Regex("pairing=[0-9]{8}").matches(fragment)) return null
    val origin = url.newBuilder().encodedPath("/").fragment(null).build().toString()
    val server = runCatching { validateServerUrlInput(origin) }.getOrNull() ?: return null
    return PairingQrLink(server, fragment.removePrefix("pairing="))
}

private val handoffUrl = Regex("""(?i)[a-z][a-z0-9+.-]*://[^\s，；]+""")
private val handoffCode = Regex("""(?<![0-9])(?:[0-9]{8}|[0-9]{4}[ \t-]+[0-9]{4})(?![0-9])""")
private val handoffLabel = Regex("""(?:[\s，；:：-]|地址|服务地址|设备|连接码|绑定码)*""")
private val codeOnly = Regex("""(?:(?:设备)?(?:连接码|绑定码)\s*[:：]?\s*)?([0-9]{8}|[0-9]{4}[ \t-]+[0-9]{4})""")

fun parsePairingHandoffInput(raw: String, fallbackServerUrl: String = ""): PairingQrLink? {
    if (raw.length > 2048) return null
    parsePairingQrLink(raw)?.let { return it }
    val input = raw.trim()
    val urls = handoffUrl.findAll(input).toList()
    val server = when (urls.size) {
        0 -> fallbackServerUrl.takeIf { codeOnly.matches(input) }
        1 -> urls.single().value
        else -> null
    } ?: return null
    val origin = runCatching { validateServerUrlInput(server) }.getOrNull()?.takeIf { it.startsWith("https://") } ?: return null
    val rest = handoffUrl.replace(input, " ")
    val code = handoffCode.findAll(rest).singleOrNull() ?: return null
    if (!handoffLabel.matches(rest.replaceFirst(code.value, " "))) return null
    return PairingQrLink(origin, code.value.filter(Char::isDigit))
}
