package com.ticketbox.ui.screens

import com.ticketbox.data.repository.ExpenseFundingInput
import com.ticketbox.data.repository.fundingInputAdapter
import com.ticketbox.data.repository.readExpenseFunding
import com.ticketbox.data.repository.toDomain
import com.ticketbox.data.repository.toLocalCreateEntity
import com.ticketbox.data.repository.toManualCreateRequest
import com.ticketbox.domain.model.CurrencyCode
import com.ticketbox.domain.model.DEFAULT_EXPENSE_CATEGORIES
import com.ticketbox.domain.model.Expense
import com.ticketbox.domain.model.FinancialAccount
import com.ticketbox.domain.model.RecentMerchant
import com.ticketbox.domain.model.normalizeExpenseCategory
import com.ticketbox.domain.model.recentLedgerMerchants
import com.ticketbox.presentation.parseMinorAmount
import com.ticketbox.viewmodel.ExpenseTimeForm
import com.ticketbox.viewmodel.toSavedJson
import java.time.ZoneOffset
import kotlin.test.*

class ManualJourneyDraftTest {
    private val account = FinancialAccount("cash", "钱包", "book", 1, "cash", "CNY", "shared", null, null,
        7, false, null, 0, "2026-01-01", "manual", null, true)
    private val row = ExpenseFundingInput("part", "cash", 7, "钱包", "CNY", "CNY", "12", "12", true)

    private fun receiptFor(draft: ManualExpenseSheetDraft, clientRef: String? = draft.clientRef): Expense {
        val minor = parseMinorAmount(draft.amountText.ifBlank { "12" }, draft.currency) ?: 1200L
        return Expense(
            id = -1L, publicId = "local", amountCents = minor, originalAmountMinor = minor,
            originalCurrencyCode = draft.currency, merchant = draft.merchant.ifBlank { "手动" },
            category = normalizeExpenseCategory(draft.category), note = draft.note.ifEmpty { null },
            source = "manual", imagePath = null, thumbnailPath = null, imageHash = null, rawText = null,
            confidence = null, duplicateStatus = "none", duplicateOfId = null, duplicateReason = null,
            tags = null, valueScore = null, regretScore = null, status = "confirmed",
            expenseTime = draft.expenseTime, createdAt = draft.expenseTime, updatedAt = draft.expenseTime,
            rowVersion = 1L, confirmedAt = draft.expenseTime, rejectedAt = null, homeCurrencyCode = "CNY",
            clientRef = clientRef, pendingSync = true,
        )
    }

    @Test fun dismissAndRestoreRetainsAllRawFieldsAndDetachesPostSubmitEdits() {
        val session = LedgerManualEntrySession("account/device/book")
        session.prepared(CurrencyCode.CNY)
        val editor = assertNotNull(session.editor)
        editor.edit { copy(amountText = "12.", merchant = "茶馆", currency = CurrencyCode.USD, category = "聚餐",
            note = "未完成", categoryChoice = "one_off", fundingJson = fundingInputAdapter.toJson(listOf(row)),
            timeFormJson = "incomplete-local-date") }
        val rawSaved = session.snapshot()
        assertEquals(editor.value, LedgerManualEntrySession.restore(rawSaved.binding, rawSaved).editor?.value)
        listOf("another/device/book", "account/another/book", "account/device/another").forEach {
            val switched = LedgerManualEntrySession.restore(it, rawSaved)
            assertNull(switched.editor)
            assertNull(switched.currency)
        }
        editor.edit { copy(amountText = "12", currency = CurrencyCode.CNY, timeFormJson = null) }
        val time = ExpenseTimeForm.initial(editor.value.expenseTime, null, null, ZoneOffset.UTC)
        val firstSubmit = session.beginSubmit(editor.value.submission(CurrencyCode.CNY, time, "bad", null).getOrThrow(), false)
        val originalRef = firstSubmit.clientRef
        val savedAfterSubmit = session.snapshot()
        val reopened = LedgerManualEntrySession.restore(savedAfterSubmit.binding, savedAfterSubmit)
        val reopenedEditor = assertNotNull(reopened.editor)
        reopenedEditor.edit { copy(amountText = "99", merchant = "改后新店") }
        val staleReceipt = receiptFor(editor.value, clientRef = originalRef)
        assertFalse(reopened.accepted(staleReceipt), "Stale receipt for prior values must not close or overwrite edited draft")
        assertEquals("改后新店", reopenedEditor.value.merchant)
        assertEquals("99", reopenedEditor.value.amountText)
        assertNotEquals(originalRef, reopenedEditor.value.clientRef)

        val crashRestored = LedgerManualEntrySession.restore(
            savedAfterSubmit.binding, savedAfterSubmit.copy(submittedFingerprint = null),
        )
        val crashEditor = assertNotNull(crashRestored.editor)
        val laterTime = ExpenseTimeForm.dateOnly("2026-01-15", 1L, "UTC")
        crashEditor.edit { copy(timeFormJson = laterTime.toSavedJson()) }
        val detachedSubmit = crashRestored.beginSubmit(crashEditor.value.submission(CurrencyCode.CNY, laterTime, "bad", null).getOrThrow(), false)
        assertNotEquals(originalRef, detachedSubmit.clientRef)

        val currencyMismatchRestored = LedgerManualEntrySession.restore(
            savedAfterSubmit.binding, savedAfterSubmit.copy(submittedFingerprint = null),
        )
        assertFalse(currencyMismatchRestored.accepted(staleReceipt.copy(originalCurrencyCode = CurrencyCode.USD)))
        assertNotEquals(originalRef, currencyMismatchRestored.editor?.value?.clientRef)
    }

    @Test fun trimmedLocalNoteAcceptsOwnReceiptWhileSourceRegionChangeDetachesClientRef() {
        val session = LedgerManualEntrySession("account/device/book")
        session.prepared(CurrencyCode.CNY)
        val editor = assertNotNull(session.editor)
        val shanghaiTime = ExpenseTimeForm(
            precision = "instant", date = "2026-11-28", time = "12:30", sourceZone = "Asia/Shanghai",
            offsetSeconds = 28800, originalInstant = null, calendarRevision = 1L, calendarZone = "Asia/Shanghai", changed = true,
        )
        editor.edit {
            copy(amountText = "12", merchant = " 茶馆 ", note = "午餐 ", timeFormJson = shanghaiTime.toSavedJson(),
                expenseTime = shanghaiTime.resolve().instant.orEmpty())
        }
        val outgoing = session.beginSubmit(editor.value.submission(CurrencyCode.CNY, shanghaiTime, "bad", null).getOrThrow(), false)
        val localProjection = outgoing.toLocalCreateEntity("book", outgoing.clientRef!!).copy(id = 1L).toDomain()
        val postSubmitSnapshot = session.snapshot()
        assertTrue(session.accepted(localProjection), "Trailing whitespace normalized by toLocalCreateEntity must still match its own receipt")
        assertNull(session.editor)

        val restoredForRegionEdit = LedgerManualEntrySession.restore(postSubmitSnapshot.binding, postSubmitSnapshot)
        val regionEditor = assertNotNull(restoredForRegionEdit.editor)
        val taipeiTime = shanghaiTime.copy(sourceZone = "Asia/Taipei")
        assertEquals(shanghaiTime.resolve().instant, taipeiTime.resolve().instant)
        regionEditor.edit { copy(timeFormJson = taipeiTime.toSavedJson()) }
        assertFalse(restoredForRegionEdit.accepted(localProjection), "Same-instant region edit must reject prior Shanghai receipt")
        assertNotEquals(outgoing.clientRef, regionEditor.value.clientRef)
        val resubmitted = restoredForRegionEdit.beginSubmit(regionEditor.value.submission(CurrencyCode.CNY, taipeiTime, "bad", null).getOrThrow(), false)
        assertEquals("Asia/Taipei", resubmitted.timeInput?.sourceTimezone)
        assertNotEquals(outgoing.clientRef, resubmitted.clientRef)

        val correctedCanonical = localProjection.copy(
            id = 71L, rowVersion = 2L, pendingSync = false, amountCents = 3400L, originalAmountMinor = 3400L,
            originalSubmission = outgoing.toManualCreateRequest(outgoing.clientRef).toDomain(),
        )
        val restoredUnedited = LedgerManualEntrySession.restore(postSubmitSnapshot.binding, postSubmitSnapshot)
        assertTrue(restoredUnedited.accepted(correctedCanonical), "Unedited retry must match original submission even after bill correction")
        assertNull(restoredUnedited.editor)
    }

    @Test fun continuationRequiresMatchingReceiptAndRepricesOneAccountFromTheNextAmount() {
        val session = LedgerManualEntrySession("book")
        session.prepared(CurrencyCode.CNY)
        val editor = assertNotNull(session.editor)
        editor.edit { copy(amountText = "12", merchant = "小店", category = "一次性礼金", note = "旧备注",
            expenseTime = "2000-01-01T00:00:00Z", categoryChoice = "one_off", fundingJson = fundingInputAdapter.toJson(listOf(row))) }
        val original = editor.value
        session.continueRequested = true
        val refreshedAccount = account.copy(rowVersion = 8)
        val resolvedFunding = original.nextFunding(listOf(refreshedAccount))
        assertFalse(session.accepted(receiptFor(original, clientRef = "other"), resolvedFunding))
        assertEquals(original, editor.value)
        assertTrue(session.accepted(receiptFor(original), resolvedFunding))
        val next = editor.value
        assertNotEquals(original.clientRef, next.clientRef)
        assertNotEquals(original.expenseTime, next.expenseTime)
        assertNull(next.timeFormJson)
        assertEquals(listOf("小店", DEFAULT_EXPENSE_CATEGORIES.first(), null, "", ""),
            listOf(next.merchant, next.category, next.categoryChoice, next.amountText, next.note))
        val retained = assertNotNull(fundingInputAdapter.fromJson(next.fundingJson)).single()
        assertNotEquals(row.componentId, retained.componentId)
        assertEquals(8L, retained.accountVersion)
        assertEquals("", retained.accountAmount)
        assertEquals("", retained.expenseAmount)
        assertEquals(975L, readExpenseFunding(next.fundingJson, next.currency, 975).single().accountAmountMinor)
        editor.selectCategory("午餐")
        editor.edit { copy(amountText = "20") }
        assertEquals(listOf("午餐", "manual"), listOf(editor.value.category, editor.value.categoryChoice))
        editor.toggleCategoryOneOff(true)
        assertEquals("one_off", editor.value.categoryChoice)
        editor.toggleCategoryOneOff(false)
        assertEquals("manual", editor.value.categoryChoice)
        session.continueRequested = true
        assertTrue(session.accepted(receiptFor(editor.value)))
        assertEquals(listOf("午餐", null), listOf(editor.value.category, editor.value.categoryChoice))
        editor.toggleCategoryOneOff(true)
        assertEquals("one_off", editor.value.categoryChoice)
        editor.toggleCategoryOneOff(false)
        assertNull(editor.value.categoryChoice, "Toggling single-use on/off over a carried category must not fabricate manual feedback")
        val oneOffSubmitted = original.submission(
            CurrencyCode.CNY,
            ExpenseTimeForm.initial(original.expenseTime, null, null, ZoneOffset.UTC),
            "bad",
            null,
        ).getOrThrow()
        val oneOffExpense = receiptFor(original).copy(
            originalSubmission = oneOffSubmitted.toManualCreateRequest(original.clientRef).toDomain(),
        )
        val recentChips = recentLedgerMerchants(listOf(oneOffExpense))
        assertEquals(listOf(RecentMerchant(merchant = "小店", category = "")), recentChips)
        editor.pickRecent(recentChips.single())
        assertEquals(listOf("小店", DEFAULT_EXPENSE_CATEGORIES.first(), null),
            listOf(editor.value.merchant, editor.value.category, editor.value.categoryChoice))
        editor.edit { copy(amountText = "30") }
        assertTrue(session.accepted(receiptFor(editor.value)))
        assertNull(session.editor)
    }

    @Test fun splitArchivedAndMissingFundingSelectionsAreDropped() {
        val draft = ManualExpenseSheetInitials(fundingJson = fundingInputAdapter.toJson(listOf(row))).toDraft(CurrencyCode.CNY)
        assertEquals("[]", draft.nextFunding(emptyList()))
        assertEquals("[]", draft.nextFunding(listOf(account)))
        assertEquals("[]", draft.nextFunding(listOf(account.copy(rowVersion = 8)), fromCache = true))
        assertEquals("[]", draft.nextFunding(listOf(account.copy(rowVersion = 8, archived = true))))
        assertEquals("[]", draft.nextFunding(listOf(account.copy(rowVersion = 8, creditKind = "one_off"))))
        assertEquals("[]", draft.copy(fundingJson = fundingInputAdapter.toJson(listOf(row, row.copy(componentId = "other"))))
            .nextFunding(listOf(account.copy(rowVersion = 8))))
    }

    @Test fun currencyWithdrawalInvalidatesPreparationAndPreservesCapturedDraft() {
        val session = LedgerManualEntrySession("book")
        session.invalidateIfChanged(CurrencyCode.CNY)
        session.prepared(CurrencyCode.CNY)
        val savedEditor = assertNotNull(session.editor)
        savedEditor.edit { copy(amountText = "15") }
        assertTrue(session.accepted(receiptFor(savedEditor.value)))
        assertNull(session.editor)
        assertEquals(CurrencyCode.CNY, session.currency)
        session.prepared(session.currency)
        val original = assertNotNull(session.editor).value
        assertNotEquals(savedEditor.value.clientRef, original.clientRef)
        session.invalidateIfChanged(null)
        assertNull(session.currency)
        session.prepared(CurrencyCode.JPY)
        assertEquals(original, session.editor?.value)
        session.discard()
        assertEquals(CurrencyCode.JPY, session.editor?.value?.currency)
    }
}
