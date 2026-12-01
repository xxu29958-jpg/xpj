package com.ticketbox.ui.screens

import android.app.Activity
import android.content.Intent
import androidx.activity.compose.LocalActivityResultRegistryOwner
import androidx.activity.result.ActivityResultRegistry
import androidx.activity.result.ActivityResultRegistryOwner
import androidx.activity.result.contract.ActivityResultContract
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.mutableStateOf
import androidx.compose.ui.graphics.asAndroidBitmap
import androidx.compose.ui.test.DeviceConfigurationOverride
import androidx.compose.ui.test.ExperimentalTestApi
import androidx.compose.ui.test.FontScale
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.assertIsNotEnabled
import androidx.compose.ui.test.assertTextContains
import androidx.compose.ui.test.captureToImage
import androidx.compose.ui.test.junit4.StateRestorationTester
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.onRoot
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performScrollTo
import androidx.compose.ui.test.performTextInput
import androidx.core.app.ActivityOptionsCompat
import com.google.zxing.client.android.Intents
import com.ticketbox.domain.model.AppSkin
import com.ticketbox.domain.model.UiText
import com.ticketbox.ui.saveConsumerArtPreview
import com.ticketbox.ui.RealKeyboard
import com.ticketbox.ui.theme.TicketboxTheme
import org.junit.Rule
import org.junit.Test

class BindingQrHandoffTest {
    @get:Rule val compose = createComposeRule()
    @get:Rule val keyboard = RealKeyboard()

    @Test
    fun scannerPrefillsBothFieldsAndRequiresExplicitBindWithoutLosingInputOnCancel() {
        val registry = ScanResultRegistry()
        val binds = mutableListOf<Pair<String, String>>()
        showScreen(registry, false, binds)
        val matchingLink = "https://family.example.com/web/auth/login#pairing=12345678"
        compose.onNodeWithText("扫一扫连接").performClick()
        compose.runOnIdle {
            registry.reply(Activity.RESULT_OK, Intent().putExtra(Intents.Scan.RESULT,
                "https://another.example.com/web/auth/login#pairing=87654321"))
        }
        compose.onNodeWithText("连接账本").assertIsNotEnabled()
        compose.onNodeWithText("扫一扫连接").performClick()
        compose.runOnIdle {
            registry.reply(Activity.RESULT_OK, Intent().putExtra(Intents.Scan.RESULT, matchingLink))
        }
        compose.onNodeWithText("绑定码").assertTextContains("12345678")
        compose.onNodeWithText("扫一扫连接").performScrollTo().performClick()
        compose.runOnIdle { registry.reply(Activity.RESULT_CANCELED, Intent()) }
        compose.onNodeWithText("绑定码").assertTextContains("12345678")
        compose.onNodeWithText("扫一扫连接").performScrollTo().performClick()
        compose.runOnIdle { registry.reply(Activity.RESULT_OK, Intent().putExtra(Intents.Scan.RESULT, "not a connection")) }
        compose.onNodeWithText("绑定码").assertTextContains("12345678")
        compose.runOnIdle { check(binds.isEmpty()) }
        compose.onNodeWithText("连接账本").assertIsNotEnabled()
        compose.onNodeWithText("扫一扫连接").performScrollTo().performClick()
        compose.runOnIdle { registry.reply(Activity.RESULT_OK, Intent().putExtra(Intents.Scan.RESULT, matchingLink)) }
        compose.onNodeWithText("连接账本").assertIsDisplayed().performClick()
        compose.runOnIdle { check(binds.single() == ("https://family.example.com" to "12345678")) }
    }

    @Test
    fun pendingEnrollmentCannotBeReplacedByAnotherScan() {
        var abandoned = 0
        showScreen(ScanResultRegistry(), true, mutableListOf(), onAbandon = { abandoned++ })
        compose.onNodeWithText("扫一扫连接").assertIsNotEnabled()
        compose.onNodeWithText("放弃未完成的绑定").performScrollTo().performClick()
        compose.onNodeWithText("取消").performClick()
        compose.runOnIdle { check(abandoned == 0) }
        compose.onNodeWithText("扫一扫连接").performScrollTo().assertIsNotEnabled()
    }

    @OptIn(ExperimentalTestApi::class)
    @Test
    fun blankAddressStaysUnconfiguredAndSubmittedDraftSurvivesRestorationAndExplicitRetry() {
        val restoration = StateRestorationTester(compose)
        val binds = mutableListOf<Pair<String, String>>()
        val message = mutableStateOf<UiText?>(null)
        val skin = mutableStateOf(AppSkin.Paper)
        val scale = mutableStateOf(1f)
        restoration.setContent {
            DeviceConfigurationOverride(DeviceConfigurationOverride.FontScale(scale.value)) {
                TicketboxTheme(skin = skin.value) {
                    BindServerScreen(false, message.value, false, ServerUrlEntryConfig("", true),
                        BindServerActions(onBind = { server, code ->
                            binds += server to code
                            message.value = UiText.raw("暂时未能连接，已保留本次输入。")
                        }, onJoinWithInvitation = {}, onAbandonPendingEnrollment = {}))
                }
            }
        }
        saveConsumerArtPreview("binding-paper-empty", compose.onRoot().captureToImage().asAndroidBitmap())
        compose.onNodeWithText("绑定码").performScrollTo().performTextInput("12345678")
        compose.onNodeWithText("连接账本").assertIsDisplayed().assertIsNotEnabled()
        compose.onNodeWithText("账本地址").performScrollTo().performClick().performTextInput("https://family.example.test")
        keyboard.assertActionAboveKeyboard(compose, "连接账本", "binding-keyboard-submit")
        compose.onNodeWithText("连接账本").performClick()
        keyboard.dismissAndWait(compose)
        restoration.emulateSavedInstanceStateRestore()
        compose.onNodeWithText("账本地址").assertTextContains("https://family.example.test")
        compose.onNodeWithText("绑定码").assertTextContains("12345678")
        compose.runOnIdle { check(binds.size == 1); skin.value = AppSkin.Midnight }
        compose.onNodeWithText("暂时未能连接，已保留本次输入。").performScrollTo()
        saveConsumerArtPreview("binding-midnight-retained-failure", compose.onRoot().captureToImage().asAndroidBitmap())
        compose.runOnIdle { scale.value = 2f }
        compose.onNodeWithText("绑定码").performScrollTo()
        saveConsumerArtPreview("binding-large-font-code", compose.onRoot().captureToImage().asAndroidBitmap())
        compose.onNodeWithText("连接账本").assertIsDisplayed().performClick()
        compose.runOnIdle {
            check(binds == listOf("https://family.example.test" to "12345678",
                "https://family.example.test" to "12345678"))
        }
        saveConsumerArtPreview("binding-large-font-actions", compose.onRoot().captureToImage().asAndroidBitmap())
    }

    private fun showScreen(registry: ScanResultRegistry, pending: Boolean,
                           binds: MutableList<Pair<String, String>>, onAbandon: () -> Unit = {}) {
        val owner = object : ActivityResultRegistryOwner { override val activityResultRegistry = registry }
        compose.setContent {
            CompositionLocalProvider(LocalActivityResultRegistryOwner provides owner) {
                TicketboxTheme(skin = AppSkin.Default) {
                    BindServerScreen(false, null, pending, ServerUrlEntryConfig("https://family.example.com", false),
                        BindServerActions(onBind = { server, code -> binds += server to code },
                            onJoinWithInvitation = {}, onAbandonPendingEnrollment = onAbandon))
                }
            }
        }
    }
}

private class ScanResultRegistry : ActivityResultRegistry() {
    private var pendingRequest = 0
    override fun <I, O> onLaunch(requestCode: Int, contract: ActivityResultContract<I, O>, input: I,
                                options: ActivityOptionsCompat?) { pendingRequest = requestCode }

    fun reply(resultCode: Int, intent: Intent) { dispatchResult(pendingRequest, resultCode, intent) }
}
