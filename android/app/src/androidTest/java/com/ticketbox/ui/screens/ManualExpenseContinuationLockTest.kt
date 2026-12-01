package com.ticketbox.ui.screens

import android.content.Context
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.mutableStateOf
import androidx.compose.ui.test.assertIsEnabled
import androidx.compose.ui.test.assertIsNotEnabled
import androidx.compose.ui.test.click
import androidx.compose.ui.test.hasSetTextAction
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performScrollTo
import androidx.compose.ui.test.performTextInput
import androidx.compose.ui.test.performTouchInput
import androidx.test.core.app.ApplicationProvider
import com.ticketbox.R
import com.ticketbox.domain.model.AppSkin
import com.ticketbox.domain.model.ConfirmedStreamItem
import com.ticketbox.domain.model.CurrencyCode
import com.ticketbox.domain.model.ExpenseDraft
import com.ticketbox.domain.model.ExpenseSourceValues
import com.ticketbox.domain.model.UiText
import com.ticketbox.ui.RealKeyboard
import com.ticketbox.ui.assertEditableTextEquals
import com.ticketbox.ui.theme.TicketboxTheme
import com.ticketbox.viewmodel.LedgerUiState
import kotlinx.coroutines.CompletableDeferred
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test

class ManualExpenseContinuationLockTest {
    @get:Rule val compose = createComposeRule()
    @get:Rule val keyboard = RealKeyboard()
    private val context = ApplicationProvider.getApplicationContext<Context>()

    @Test
    fun pendingContinuationReceiptLocksBothSubmitsUntilTheFreshSeedSettles() {
        val fixture = FundsEditorFixture(context)
        val state = mutableStateOf(LedgerUiState(monthFilter = "", syncedInCurrentSession = true))
        val submitted = mutableListOf<ExpenseDraft>()
        val receipt = (ledgerHeaderConfirmedRow() as ConfirmedStreamItem.ExpenseRow).root
        var accessGate: CompletableDeferred<Unit>? = null
        try {
            compose.setContent {
                CompositionLocalProvider(LocalFundsRepository provides fixture.repository) {
                    TicketboxTheme(skin = AppSkin.Default) {
                        LedgerScreen(
                            state = state.value,
                            actions = LedgerScreenActions(
                                onPrepareManualCreate = { CurrencyCode.CNY },
                                onManualCreate = { draft ->
                                    submitted += draft
                                    state.value = if (submitted.size == 1) {
                                        state.value.copy(
                                            creatingManual = false,
                                            manualCreateResult = null,
                                            manualCreateError = UiText.raw("保存失败，可重试"),
                                        )
                                    } else {
                                        val currency = requireNotNull(draft.originalCurrencyCode)
                                        state.value.copy(
                                            creatingManual = false,
                                            manualCreateError = null,
                                            manualCreateResult = receipt.copy(
                                                id = submitted.size.toLong(),
                                                publicId = "manual-${submitted.size}",
                                                amountCents = draft.originalAmountMinor,
                                                homeAmountCents = draft.originalAmountMinor,
                                                homeCurrency = currency,
                                                homeCurrencyCode = currency.storageKey,
                                                originalCurrency = currency,
                                                originalCurrencyCode = currency,
                                                originalAmountMinor = draft.originalAmountMinor,
                                                source = ExpenseSourceValues.MANUAL_ENTRY,
                                            ),
                                        )
                                    }
                                },
                                onManualCreateSettled = {
                                    state.value = state.value.copy(manualCreateResult = null, manualCreateError = null)
                                },
                            ),
                        )
                    }
                }
            }

            compose.onNodeWithText("记一笔").performTouchInput { click() }
            enterAmount("12")
            val continueLabel = context.getString(R.string.journey_manual_continue)
            val saveLabel = context.getString(R.string.ledger_manual_save_button)

            // Failure has no receipt and must leave the retained draft retryable.
            compose.onNodeWithText(continueLabel).performTouchInput { click() }
            compose.waitForIdle()
            compose.runOnIdle {
                assertEquals(1, submitted.size)
                assertNull(state.value.manualCreateResult)
                assertNotNull(state.value.manualCreateError)
            }
            compose.onNodeWithText(continueLabel).assertIsEnabled()
            compose.onNodeWithText(saveLabel).assertIsEnabled()

            // Hold the receipt continuation between publication and the next seed installation.
            accessGate = compose.runOnIdle { fixture.blockNextAccess() }
            compose.onNodeWithText(continueLabel).performTouchInput { click() }
            compose.waitForIdle()
            compose.runOnIdle {
                assertEquals(2, submitted.size)
                assertFalse(state.value.creatingManual)
                assertNotNull(state.value.manualCreateResult)
                assertTrue(fixture.accessBlocked)
            }
            compose.onNodeWithText("12").assertExists()

            // On the old mapping, this assertion fails because saving only read creatingManual=false.
            compose.onNodeWithText(continueLabel).assertIsNotEnabled()
            val savingLabel = context.getString(R.string.ledger_manual_saving_button)
            compose.onNodeWithText(savingLabel).assertIsNotEnabled()
            compose.onNodeWithText(continueLabel).performTouchInput { click() }
            compose.onNodeWithText(savingLabel).performTouchInput { click() }
            compose.runOnIdle { assertEquals(2, submitted.size) }

            compose.runOnIdle { requireNotNull(accessGate).complete(Unit) }
            compose.waitUntil(10_000) { state.value.manualCreateResult == null }
            compose.runOnIdle {
                assertFalse(fixture.accessBlocked)
                assertNull(state.value.manualCreateResult)
            }
            compose.onNodeWithText(continueLabel).assertIsEnabled()

            // The installed form is a new editable task, not a permanently latched success.
            compose.onAllNodes(hasSetTextAction())[0].assertEditableTextEquals("")
            enterAmount("34")
            compose.onNodeWithText(saveLabel).performTouchInput { click() }
            compose.waitForIdle()
            compose.runOnIdle {
                assertEquals(3, submitted.size)
                assertEquals(3_400L, submitted.last().originalAmountMinor)
            }
            keyboard.dismissAndWait(compose)
        } finally {
            accessGate?.complete(Unit)
            compose.waitForIdle()
            fixture.close()
        }
    }

    private fun enterAmount(value: String) {
        val amount = compose.onAllNodes(hasSetTextAction())[0]
        amount.performScrollTo().performTouchInput { click() }
        amount.performTextInput(value)
        amount.assertEditableTextEquals(value)
    }
}
