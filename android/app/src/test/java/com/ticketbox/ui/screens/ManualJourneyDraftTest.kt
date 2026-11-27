package com.ticketbox.ui.screens

import com.ticketbox.data.repository.ExpenseFundingInput
import com.ticketbox.data.repository.fundingInputAdapter
import com.ticketbox.data.repository.readExpenseFunding
import com.ticketbox.domain.model.CurrencyCode
import com.ticketbox.domain.model.FinancialAccount
import kotlin.test.*

class ManualJourneyDraftTest {
    private val account = FinancialAccount("cash", "钱包", "book", 1, "cash", "CNY", "shared", null, null,
        7, false, null, 0, "2026-01-01", "manual", null, true)
    private val row = ExpenseFundingInput("part", "cash", 7, "钱包", "CNY", "CNY", "12", "12", true)

    @Test fun dismissAndRestoreRetainsAllRawFieldsOnlyForTheOriginalBinding() {
        val session = LedgerManualEntrySession("account/device/book")
        session.prepared(CurrencyCode.CNY)
        val editor = assertNotNull(session.editor)
        editor.edit { copy(amountText = "12.", merchant = "茶馆", currency = CurrencyCode.USD, category = "聚餐",
            note = "未完成", categoryChoice = "one_off", fundingJson = fundingInputAdapter.toJson(listOf(row)),
            timeFormJson = "incomplete-local-date") }
        val saved = session.snapshot()
        val reopened = LedgerManualEntrySession.restore(saved.binding, saved)
        assertEquals(editor.value, reopened.editor?.value)
        assertEquals(CurrencyCode.CNY, reopened.currency)
        listOf("another/device/book", "account/another/book", "account/device/another").forEach {
            val switched = LedgerManualEntrySession.restore(it, saved)
            assertNull(switched.editor)
            assertNull(switched.currency)
        }
        reopened.discard()
        assertNotEquals(editor.value.clientRef, reopened.editor?.value?.clientRef)
        assertFalse(assertNotNull(reopened.editor).value.edited)
    }

    @Test fun continuationRequiresMatchingReceiptAndRepricesOneAccountFromTheNextAmount() {
        val session = LedgerManualEntrySession("book")
        session.prepared(CurrencyCode.CNY)
        val editor = assertNotNull(session.editor)
        editor.edit { copy(amountText = "12", merchant = "小店", category = "午餐", note = "旧备注",
            expenseTime = "2000-01-01T00:00:00Z", categoryChoice = "one_off", fundingJson = fundingInputAdapter.toJson(listOf(row))) }
        val original = editor.value
        session.nextFunding = original.nextFunding(listOf(account))
        assertFalse(session.accepted("other"))
        assertEquals(original, editor.value)
        assertTrue(session.accepted(original.clientRef))
        val next = editor.value
        assertNotEquals(original.clientRef, next.clientRef)
        assertNotEquals(original.expenseTime, next.expenseTime)
        assertNull(next.timeFormJson)
        assertEquals(listOf("小店", "午餐", "manual", "", ""), listOf(next.merchant, next.category, next.categoryChoice, next.amountText, next.note))
        val retained = assertNotNull(fundingInputAdapter.fromJson(next.fundingJson)).single()
        assertNotEquals(row.componentId, retained.componentId)
        assertEquals("", retained.accountAmount)
        assertEquals("", retained.expenseAmount)
        assertEquals(975L, readExpenseFunding(next.fundingJson, next.currency, 975).single().accountAmountMinor)
        assertTrue(session.accepted(next.clientRef))
        assertNull(session.editor)
    }

    @Test fun splitArchivedAndMissingFundingSelectionsAreDropped() {
        val draft = ManualExpenseSheetInitials(fundingJson = fundingInputAdapter.toJson(listOf(row))).toDraft(CurrencyCode.CNY)
        assertEquals("[]", draft.nextFunding(emptyList()))
        assertEquals("[]", draft.nextFunding(listOf(account.copy(archived = true))))
        assertEquals("[]", draft.nextFunding(listOf(account.copy(creditKind = "one_off"))))
        assertEquals("[]", draft.copy(fundingJson = fundingInputAdapter.toJson(listOf(row, row.copy(componentId = "other"))))
            .nextFunding(listOf(account)))
    }

    @Test fun currencyWithdrawalInvalidatesPreparationAndPreservesCapturedDraft() {
        val session = LedgerManualEntrySession("book")
        session.invalidateIfChanged(CurrencyCode.CNY)
        session.prepared(CurrencyCode.CNY)
        val saved = assertNotNull(session.editor).value
        assertTrue(session.accepted(saved.clientRef))
        assertNull(session.editor)
        assertEquals(CurrencyCode.CNY, session.currency)
        session.prepared(session.currency)
        val original = assertNotNull(session.editor).value
        assertNotEquals(saved.clientRef, original.clientRef)
        session.invalidateIfChanged(null)
        assertNull(session.currency)
        session.prepared(CurrencyCode.JPY)
        assertEquals(original, session.editor?.value)
        session.discard()
        assertEquals(CurrencyCode.JPY, session.editor?.value?.currency)
    }
}
