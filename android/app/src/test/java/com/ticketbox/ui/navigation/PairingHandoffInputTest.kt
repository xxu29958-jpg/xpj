package com.ticketbox.ui.navigation

import com.ticketbox.ui.screens.PairingEntryForm
import com.ticketbox.ui.screens.ServerUrlEntryConfig
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertFalse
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
            "$server https://other.example.test 12345678", "invalid-site 12345678",
            "订单号：20261130 $server", "日期 20261130\n$server").forEach {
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
            form.changeUrl("$server/")
            assertEquals(server, form.origin)
            assertEquals("12345678", form.pairingCode)
            assertTrue(form.complete)
            form.changeUrl("https://other.example.test:8443")
            assertNull(form.origin)
            assertEquals("", form.pairingCode)
            assertFalse(form.complete)
            form.changeCode("87654321")
            assertTrue(form.complete)
        }
        assertEditableFilledAddressRejectsCrossOriginCodePaste()
    }

    private fun assertEditableFilledAddressRejectsCrossOriginCodePaste() {
        val selectedA = "https://install-a.example.test:8443"
        val linkA = "$selectedA/web/auth/login#pairing=11223344"
        val linkB = "https://install-b.example.test:8443/web/auth/login#pairing=99887766"
        listOf<(PairingEntryForm, String) -> Unit>(
            { f, s -> f.changeUrl(s) },
            { f, s -> f.changeCode(s) },
            { f, s -> f.paste(s) },
            { f, s -> f.scan(s) },
        ).forEach { enterHandoff ->
            val form = PairingEntryForm(ServerUrlEntryConfig("", true))
            form.changeUrl(selectedA)
            enterHandoff(form, linkB)
            assertEquals(selectedA, form.serverUrl)
            assertEquals("", form.pairingCode)
            assertTrue(form.invalid)
            assertFalse(form.complete)
            enterHandoff(form, linkA)
            assertFalse(form.invalid)
            assertEquals(selectedA, form.serverUrl)
            assertEquals("11223344", form.pairingCode)
            assertTrue(form.complete)
            enterHandoff(form, linkB)
            assertEquals(selectedA, form.serverUrl)
            assertEquals("11223344", form.pairingCode)
            assertTrue(form.invalid)
            assertFalse(form.complete)
        }
    }

    @Test fun fixedAddressRejectsCrossOriginPasteAndAcceptsMatchingOrigin() {
        val form = PairingEntryForm(ServerUrlEntryConfig(server, false))
        form.changeCode("1234")
        assertFalse(form.invalid)
        assertFalse(form.complete)
        form.changeCode("87654321")
        assertTrue(form.complete)
        form.paste(link.replace("family.", "another."))
        assertTrue(form.invalid)
        assertFalse(form.complete)
        assertEquals("87654321", form.pairingCode)
        assertEquals(server, form.serverUrl)
        listOf("12345678 87654321", "invalid-site 12345678", "999999999").forEach { ambiguous ->
            val viaPaste = PairingEntryForm(ServerUrlEntryConfig(server, false)).also { it.paste(ambiguous) }
            val viaCode = PairingEntryForm(ServerUrlEntryConfig(server, false)).also { it.changeCode(ambiguous) }
            assertTrue(viaPaste.invalid && viaCode.invalid, ambiguous)
            assertFalse(viaPaste.complete || viaCode.complete, ambiguous)
        }
        form.paste(link)
        assertFalse(form.invalid)
        assertTrue(form.complete)
        assertEquals(expected, PairingQrLink(form.serverUrl, form.pairingCode))
    }
}
