package com.ticketbox.ui.navigation

import com.ticketbox.ui.screens.PairingEntryForm
import com.ticketbox.ui.screens.ServerUrlEntryConfig
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertNull
import kotlin.test.assertTrue

class PairingHandoffInputTest {
    private val server = "https://family.example.test:8443"
    private val link = "$server/web/auth/login#pairing=12345678"
    private val expected = PairingQrLink(server, "12345678")

    @Test fun resolvesStrictLinksAndExplicitTextHandoffs() {
        assertEquals(expected, parsePairingHandoffInput(link))
        assertEquals(expected, parsePairingHandoffInput("地址：$server\n连接码：1234 5678"))
        assertEquals(expected, parsePairingHandoffInput("连接码：12345678", server))
        assertEquals(expected, parsePairingHandoffInput("1234 5678", server))
        assertNull(parsePairingQrLink("地址：$server 12345678"))
        assertNull(parsePairingHandoffInput("1234 5678"))
    }

    @Test fun rejectsInsecureCredentialedOrAmbiguousOriginsAndCodesEvenWithFallback() {
        listOf("http://family.example.test 12345678", "https://user:pass@family.example.test 12345678",
            "$server/path 12345678", "$server 123456789", "$server 12345678 87654321",
            "$server https://other.example.test 12345678", "invalid-site 12345678").forEach {
            assertNull(parsePairingHandoffInput(it, server), it)
        }
    }

    @Test fun fullLinkPastedIntoEitherEditableFieldFillsBoth() {
        listOf<(PairingEntryForm) -> Unit>({ it.changeUrl(link) }, { it.changeCode(link) }).forEach { paste ->
            val form = PairingEntryForm(ServerUrlEntryConfig("", true))
            paste(form)
            assertEquals(expected, PairingQrLink(form.serverUrl, form.pairingCode))
            assertEquals(server, form.origin)
            assertTrue(form.complete)
        }
    }

    @Test fun fixedAddressRejectsCrossOriginPasteAndAcceptsMatchingOrigin() {
        val form = PairingEntryForm(ServerUrlEntryConfig(server, false))
        form.changeCode("87654321")
        form.paste(link.replace("family.", "another."))
        assertTrue(form.invalid)
        assertEquals("87654321", form.pairingCode)
        assertEquals(server, form.serverUrl)
        form.paste(link)
        assertEquals(expected, PairingQrLink(form.serverUrl, form.pairingCode))
    }
}
