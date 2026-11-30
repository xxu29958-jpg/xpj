package com.ticketbox.ui.navigation

import com.ticketbox.viewmodel.changeReviewInput
import com.ticketbox.viewmodel.retryReviewInput
import com.ticketbox.viewmodel.reviewCurrentInputBasis
import com.ticketbox.viewmodel.resumeReviewInput
import com.ticketbox.viewmodel.discardReviewInput

import android.net.Uri
import androidx.activity.compose.ManagedActivityResultLauncher
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.PickVisualMediaRequest
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.remember
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.runtime.rememberUpdatedState
import androidx.compose.runtime.snapshotFlow
import androidx.compose.ui.platform.LocalContext
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import androidx.lifecycle.viewmodel.compose.viewModel
import androidx.navigation.NavHostController
import com.ticketbox.ui.screens.PendingScreen
import com.ticketbox.ui.screens.pending.PendingDuplicateReviewActions
import com.ticketbox.ui.screens.pending.PendingExpenseQueueActions
import com.ticketbox.ui.screens.pending.PendingQueueReviewActions
import com.ticketbox.ui.screens.pending.PendingQuickFixEntryActions
import com.ticketbox.ui.screens.pending.PendingReviewFlowActions
import com.ticketbox.ui.screens.pending.PendingReviewSheetHostActions
import com.ticketbox.ui.screens.pending.PendingScreenChromeActions
import com.ticketbox.ui.screens.pending.PendingUploadSelectionUiState
import com.ticketbox.data.repository.LogicalSessionBinding
import com.ticketbox.data.repository.UploadBatchRequest
import com.ticketbox.viewmodel.PendingViewModel
import com.ticketbox.viewmodel.closeSheet
import com.ticketbox.viewmodel.confirmReadyExpenses
import com.ticketbox.viewmodel.openBulkConfirm
import com.ticketbox.viewmodel.openDuplicateAction
import com.ticketbox.viewmodel.loadDuplicateReference
import com.ticketbox.viewmodel.setDuplicateDecision
import com.ticketbox.viewmodel.openMissingAmount
import com.ticketbox.viewmodel.openQuickCategory
import com.ticketbox.viewmodel.openQuickMerchant
import com.ticketbox.viewmodel.saveAmountAndConfirm
import com.ticketbox.viewmodel.saveAmountDraft
import com.ticketbox.viewmodel.saveQuickCategory
import com.ticketbox.viewmodel.saveQuickMerchant
import com.ticketbox.viewmodel.skipReviewField
import java.util.UUID
import kotlinx.coroutines.flow.first

@Composable
internal fun PendingRoute(
    navController: NavHostController,
    shellState: MainShellState,
    screenFactory: MainScreenFactory,
) {
    val pendingFactory = remember(screenFactory, shellState) {
        screenFactory.repositoryViewModelFactory(shellState::markFinancialDataChanged)
    }
    val pendingViewModel: PendingViewModel = viewModel(factory = pendingFactory)
    // Narrow hook (218-B4 review): only actions that LAND in confirmed
    // expenses (confirm paths) invalidate the advice cache — uploads and
    // pending-side lifecycle leave the advisor inputs unchanged.
    LaunchedEffect(pendingViewModel) {
        pendingViewModel.onAdviceInputsChanged = {
            screenFactory.budgetRepository.invalidateBudgetAdvice()
        }
    }
    val state by pendingViewModel.uiState.collectAsStateWithLifecycle()
    var originalIds by rememberSaveable(state.uploadBinding) { mutableStateOf(emptyList<Long>()) }
    val context = LocalContext.current

    PendingReturnRefresh(pendingViewModel, shellState)

    val imagePickerLauncher = rememberImageUploadLauncher(shellState)
    val launchCamera = rememberReceiptCamera(shellState, pendingViewModel.currentUploadBinding(), state.canStartUpload)
    LaunchedEffect(shellState.launchAction.pending is LaunchAction.OpenCamera, state.canStartUpload) {
        if (shellState.launchAction.pending is LaunchAction.OpenCamera && state.canStartUpload && launchCamera()) {
            shellState.launchAction.consume(LaunchAction.OpenCamera)
        }
    }
    val launchImagePicker: () -> Boolean = {
        if (state.canStartUpload)
            imagePickerLauncher.launch(PickVisualMediaRequest(ActivityResultContracts.PickVisualMedia.ImageOnly))
        state.canStartUpload
    }

    // 待确认页接住快捷入口或系统分享；选图后由用户确认，再交给原上传 Owner。
    PendingLaunchActionEffect(
        shellState = shellState,
        canAcceptUpload = state.canStartUpload,
        uploadBinding = pendingViewModel.currentUploadBinding(),
        onOpenPicker = launchImagePicker,
        onUploadSharedImages = pendingViewModel::acceptUploads,
    )

    PendingScreen(
        state = state,
        chromeActions = pendingScreenChromeActions(
            viewModel = pendingViewModel,
            onUploadScreenshot = { launchImagePicker() },
            navigation = PendingInboxNavigationActions(
                onOpenRepaymentReview = shellState::openRepaymentDrafts,
                onOpenDataQuality = { shellState.openSecondaryPage(ProductSecondaryPage.InsightsDataQuality) },
                onOpenUploadExpense = { navController.openExpense(it) },
                onOpenUploadBatchExpense = { id, batchIds -> navController.openExpense(id, batchIds) },
            ),
            filterRequest = shellState.pendingFilterRequest,
            uploadSelection = pendingUploadSelectionUi(context, shellState.launchAction),
        ),
        itemActions = pendingExpenseQueueActions(navController, pendingViewModel),
        reviewActions = pendingReviewFlowActions(pendingViewModel),
        sheetActions = pendingReviewSheetActions(pendingViewModel).copy(
            onOpenExpense = { navController.openExpense(it) },
            onCompareOriginals = { originalIds = it },
        ),
    )
    if (originalIds.isNotEmpty()) PendingOriginalComparison(originalIds, screenFactory, onAccepted = {
        pendingViewModel.refresh()
        pendingViewModel.loadDuplicateReference()
    }) { originalIds = emptyList() }
}

/** Re-entry updates the queue and reference query without replacing the open command basis. */
@Composable
private fun PendingReturnRefresh(viewModel: PendingViewModel, shellState: MainShellState) {
    androidx.lifecycle.compose.LifecycleEventEffect(androidx.lifecycle.Lifecycle.Event.ON_RESUME) {
        if (viewModel.hasPausedEnrichment) viewModel.refresh()
    }
    LaunchedEffect(shellState.pendingFilterRequest.pending) {
        if (shellState.pendingFilterRequest.pending != null) viewModel.refresh()
    }
    LaunchedEffect(shellState.expenseEditCompletionRevision) {
        if (shellState.expenseEditCompletionRevision > 0) {
            viewModel.refresh()
            viewModel.loadDuplicateReference()
        }
    }
}

internal data class PendingInboxNavigationActions(
    val onOpenRepaymentReview: () -> Unit,
    val onOpenDataQuality: () -> Unit,
    val onOpenUploadExpense: (Long) -> Unit = {},
    val onOpenUploadBatchExpense: ((Long, List<Long>) -> Unit)? = null,
)

internal fun pendingScreenChromeActions(
    viewModel: PendingViewModel,
    onUploadScreenshot: () -> Unit,
    navigation: PendingInboxNavigationActions,
    filterRequest: PendingFilterRequestState,
    uploadSelection: PendingUploadSelectionUiState,
): PendingScreenChromeActions = PendingScreenChromeActions(
    uploadSelection = uploadSelection,
    onRefresh = viewModel::refresh,
    onUploadScreenshot = onUploadScreenshot,
    onOpenRepaymentReview = navigation.onOpenRepaymentReview,
    onOpenDataQuality = navigation.onOpenDataQuality,
    onOpenUploadBulkConfirm = viewModel::openBulkConfirm,
    onOpenUploadExpense = navigation.onOpenUploadExpense,
    onOpenUploadBatchExpense = navigation.onOpenUploadBatchExpense,
    onRetryEnrichment = viewModel::retryEnrichmentObservation,
    onDismissEnrichment = viewModel::dismissEnrichmentFeedback,
    onDismissCompletedUpload = viewModel::dismissCompletedUpload,
    onRetryCapacityUpload = viewModel::retryCapacityUpload,
    onDiscardCapacityUpload = viewModel::discardCapacityUpload,
    requestedFilter = filterRequest.pending,
    onRequestedFilterConsumed = { filterRequest.consume() },
)

private fun pendingExpenseQueueActions(
    navController: NavHostController,
    viewModel: PendingViewModel,
): PendingExpenseQueueActions = PendingExpenseQueueActions(
    onEdit = { navController.openExpense(it.id) },
    onConfirm = viewModel::confirm,
    onReject = viewModel::reject,
    onKeepDuplicate = viewModel::markNotDuplicate,
    onEditScoped = { expense, scopedIds -> navController.openExpense(expense.id, batchIds = scopedIds) },
)

private fun pendingReviewFlowActions(viewModel: PendingViewModel): PendingReviewFlowActions =
    PendingReviewFlowActions(
        quickFix = PendingQuickFixEntryActions(
            onQuickCategory = viewModel::openQuickCategory,
            onQuickMerchant = viewModel::openQuickMerchant,
            onMissingAmount = viewModel::openMissingAmount,
        ),
        duplicate = PendingDuplicateReviewActions(
            onOpenDuplicate = viewModel::openDuplicateAction,
        ),
        queue = PendingQueueReviewActions(
            onOpenBulkConfirm = { viewModel.openBulkConfirm() },
            onUndoReject = viewModel::undoReject,
        ),
    )

private fun pendingReviewSheetActions(viewModel: PendingViewModel): PendingReviewSheetHostActions =
    PendingReviewSheetHostActions(
        onSaveQuickCategory = viewModel::saveQuickCategory,
        onSaveQuickMerchant = viewModel::saveQuickMerchant,
        onSaveAmountDraft = viewModel::saveAmountDraft,
        onSaveAmountAndConfirm = viewModel::saveAmountAndConfirm,
        onSkipReviewField = viewModel::skipReviewField,
        onKeepBoth = viewModel::markNotDuplicate,
        // ADR-0038 V14: distinct from reject() — same backend transition,
        // different UX. "忽略" on duplicate sheet must NOT seed the 撤销
        // banner or show "已删除".
        onIgnoreCurrent = viewModel::ignoreDuplicate,
        onConfirmReady = viewModel::confirmReadyExpenses,
        onDismiss = viewModel::closeSheet,
        onRetryDuplicateReference = viewModel::loadDuplicateReference,
        onDuplicateDecisionChange = viewModel::setDuplicateDecision,
        onReviewInputChange = viewModel::changeReviewInput,
        onRetryReviewInput = viewModel::retryReviewInput,
        onReviewCurrentBasis = viewModel::reviewCurrentInputBasis,
        onResumeReviewInput = viewModel::resumeReviewInput,
        onDiscardReviewInput = viewModel::discardReviewInput,
    )

/**
 * 列表内「上传截图」按钮 + 「传小票」shortcut 共用的系统多图选择器：复核选择后 → IO 预处理
 * → 与分享共用持久接受入口。每个非空结果只生成一次原 selection id，重入不重造。
 */
@Composable
internal fun rememberImageUploadLauncher(
    shellState: MainShellState,
): ManagedActivityResultLauncher<PickVisualMediaRequest, List<Uri>> {
    val context = LocalContext.current
    return rememberLauncherForActivityResult(ActivityResultContracts.PickMultipleVisualMedia(com.ticketbox.data.repository.MAX_UPLOAD_BATCH_ITEMS)) { uris ->
        if (uris.isEmpty()) return@rememberLauncherForActivityResult
        uris.forEach { persistPickedUploadSource(context, it) }
        shellState.launchAction.post(LaunchAction.UploadSharedImages(
            LaunchIntentRequest.ShareImages(UUID.randomUUID().toString(), uris.map(Uri::toString)),
        ))
    }
}

/**
 * 消费 MainShell 派发给待确认页的入口动作（W1）：「传小票」shortcut 拉起系统图片选择，
 * 或系统分享图片。只在动作是自己负责的变体时 [LaunchActionState.consume]
 * （取走即清空），不是自己的留给对的 Route——tab 过场两 Route 短暂共存也不会被错的一方吞掉。
 */
@Composable
internal fun PendingLaunchActionEffect(
    shellState: MainShellState,
    canAcceptUpload: Boolean,
    uploadBinding: LogicalSessionBinding?,
    onOpenPicker: () -> Boolean,
    onUploadSharedImages: suspend (UploadBatchRequest) -> Boolean,
) {
    // rememberUpdatedState 让 effect 始终读到最新回调，不因首帧捕获而失效。
    val context = LocalContext.current
    val uploadSource = remember(context.applicationContext) { pendingUploadSource(context) }
    val currentOpenPicker by rememberUpdatedState(onOpenPicker)
    val currentUploadShared by rememberUpdatedState(onUploadSharedImages)
    val currentCanAccept by rememberUpdatedState(canAcceptUpload)
    val currentBinding by rememberUpdatedState(uploadBinding)
    val actionState = shellState.launchAction
    LaunchedEffect(actionState.pending is LaunchAction.OpenImagePicker, canAcceptUpload) {
        if (actionState.pending is LaunchAction.OpenImagePicker && canAcceptUpload && currentOpenPicker()) {
            actionState.consume(LaunchAction.OpenImagePicker)
        }
    }
    val action = actionState.pendingUpload
    LaunchedEffect(action?.selection?.batchId, actionState.uploadAttempt) {
        if (action == null || actionState.awaitingUploadRetry || !actionState.uploadApproved) return@LaunchedEffect
        val binding = snapshotFlow { currentCanAccept to currentBinding }
            .first { (ready, binding) -> ready && binding != null }.second ?: return@LaunchedEffect
        if (!actionState.beginUpload(action, binding)) return@LaunchedEffect
        val original = requireNotNull(actionState.pendingUpload).selection
        var accepted = false
        try {
            accepted = currentUploadShared(UploadBatchRequest(
                original.batchId, original.uris, requireNotNull(original.expectedBinding), original.timezone, uploadSource,
            ))
        } finally {
            actionState.finishUpload(action, accepted)
            if (accepted) releaseUploadSourceGrants(context, actionState, original)
        }
    }
}
