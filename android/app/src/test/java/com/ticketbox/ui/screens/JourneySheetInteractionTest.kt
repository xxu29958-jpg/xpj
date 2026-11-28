package com.ticketbox.ui.screens

import android.app.Application
import androidx.compose.runtime.mutableStateOf
import androidx.compose.ui.test.assertIsFocused
import androidx.compose.ui.test.assertTextContains
import androidx.compose.ui.test.hasSetTextAction
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performScrollTo
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performTextReplacement
import com.ticketbox.domain.model.AppSkin
import com.ticketbox.domain.model.CurrencyCode
import com.ticketbox.domain.model.ExpenseConfirmationReceipt
import com.ticketbox.domain.model.ExpenseDraft
import com.ticketbox.ui.screens.expense.ExpenseConfirmationScreen
import com.ticketbox.ui.theme.TicketboxTheme
import com.ticketbox.viewmodel.LedgerUiState
import org.junit.Rule
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import kotlin.test.*

@RunWith(RobolectricTestRunner::class)
@Config(application = Application::class, sdk = [35])
class JourneySheetInteractionTest {
    @get:Rule val compose = createComposeRule()

    @Test fun closingReopeningAndLosingWriteAccessScopeTheActualSheetState() {
        val state = mutableStateOf(LedgerUiState(sessionBindingKey = "original"))
        val chrome = LedgerScreenChromeState(showManualSheet = true)
        var preparations = 0
        val submissions = mutableListOf<ExpenseDraft>()
        compose.setContent {
            TicketboxTheme(skin = AppSkin.Default) {
                LedgerSheets(state.value, chrome, LedgerScreenActions(onManualCreate = submissions::add,
                    onPrepareManualCreate = { preparations++; CurrencyCode.CNY }), false)
            }
        }
        val amount = compose.onAllNodes(hasSetTextAction())[0]
        amount.performTextReplacement("12")
        compose.onAllNodes(hasSetTextAction())[1].performTextReplacement("茶馆")
        compose.onNodeWithText("取消").performClick()
        compose.runOnIdle { chrome.showManualSheet = true }
        amount.assertTextContains("12")
        compose.onNodeWithText("再记一笔").performClick()
        assertEquals("茶馆", submissions.single().merchant)
        val original = submissions.single().clientRef
        amount.assertTextContains("12")
        compose.onNodeWithText("再记一笔").performClick()
        assertEquals(original, submissions.last().clientRef)
        assertEquals(1, preparations)
        compose.onNodeWithText("清空重填").performScrollTo().performClick()
        amount.performTextReplacement("2")
        compose.onNodeWithText("保存").performClick()
        assertNotEquals(original, submissions.last().clientRef)
        compose.runOnIdle { state.value = state.value.copy(sessionBindingKey = "other") }
        compose.onNodeWithText("清空重填").assertDoesNotExist()
        amount.performTextReplacement("3")
        compose.runOnIdle { state.value = state.value.copy(readOnly = true) }
        compose.onNodeWithText("手动记一笔").assertDoesNotExist()
        compose.runOnIdle { state.value = state.value.copy(readOnly = false); chrome.showManualSheet = true }
        compose.onNodeWithText("清空重填").assertDoesNotExist()
        assertEquals(3, preparations)
    }

    @Test fun matchingAdmissionAdvancesOnceAndFocusesTheNextAmount() {
        val state = mutableStateOf(LedgerUiState(sessionBindingKey = "original"))
        val chrome = LedgerScreenChromeState(showManualSheet = true)
        val submissions = mutableListOf<ExpenseDraft>()
        compose.setContent {
            TicketboxTheme(skin = AppSkin.Default) {
                LedgerSheets(state.value, chrome, LedgerScreenActions(onManualCreate = submissions::add,
                    onPrepareManualCreate = { CurrencyCode.CNY },
                    onManualCreateSettled = { state.value = state.value.copy(manualCreateResult = null) }), false)
            }
        }
        val amount = compose.onAllNodes(hasSetTextAction())[0]
        amount.performTextReplacement("12")
        compose.onAllNodes(hasSetTextAction())[1].performTextReplacement("茶馆")
        compose.onNodeWithText("再记一笔").performClick()
        val receipt = com.ticketbox.viewmodel.expense(1, "confirmed", "茶馆")
            .copy(category = com.ticketbox.domain.model.DEFAULT_EXPENSE_CATEGORIES.first(), note = null)
        compose.runOnIdle { state.value = state.value.copy(manualCreateResult = receipt.copy(amountCents = 1200, originalAmountMinor = 1200, clientRef = "other")) }
        amount.assertTextContains("12")
        compose.runOnIdle { state.value = state.value.copy(manualCreateResult = receipt.copy(amountCents = 1200, originalAmountMinor = 1200, clientRef = submissions.single().clientRef)) }
        compose.onNodeWithText("上一笔已保存，继续记下一笔").assertExists()
        amount.assertIsFocused()
        compose.onAllNodes(hasSetTextAction())[1].assertTextContains("茶馆")
        amount.performTextReplacement("15")
        compose.onNodeWithText("保存").performClick()
        assertNotEquals(submissions.first().clientRef, submissions.last().clientRef)
        compose.runOnIdle { state.value = state.value.copy(manualCreateResult = receipt.copy(amountCents = 1500, originalAmountMinor = 1500, clientRef = submissions.last().clientRef)) }
        compose.onNodeWithText("手动记一笔").assertDoesNotExist()
        assertEquals(submissions.last().clientRef, chrome.lastManualCreation?.clientRef)
    }

    @Test fun receiptOffersNextOnlyWhenAvailableAndKeepsBothOriginalActions() {
        val receipt = ExpenseConfirmationReceipt(1, "receipt", 2, 1, "confirmed", 1200, "CNY", "CNY", 1200, null, null,
            null, "茶馆", "餐饮", confirmedAt = null)
        val next = mutableStateOf<Long?>(2)
        val opened = mutableListOf<String>()
        compose.setContent {
            TicketboxTheme(skin = AppSkin.Default) {
                ExpenseConfirmationScreen(receipt, "家庭", { opened += "bill" }, { opened += "return" },
                    next.value?.let { id -> { opened += "next-$id" } })
            }
        }
        compose.onNodeWithText("继续核对下一张").performClick()
        compose.runOnIdle { next.value = null }
        compose.onNodeWithText("继续核对下一张").assertDoesNotExist()
        compose.onNodeWithText("查看这笔账单").performScrollTo().performClick()
        compose.onNodeWithText("完成并返回").performClick()
        assertEquals(listOf("next-2", "bill", "return"), opened)
    }
}
