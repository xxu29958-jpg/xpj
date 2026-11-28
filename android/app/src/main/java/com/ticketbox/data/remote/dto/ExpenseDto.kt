package com.ticketbox.data.remote.dto

import com.squareup.moshi.Json
import com.squareup.moshi.JsonClass
import com.ticketbox.domain.model.RecognitionTime

@JsonClass(generateAdapter = true)
data class UploadResponseDto(
    val id: Long,
    @param:Json(name = "public_id")
    val publicId: String,
    @param:Json(name = "enrichment_task_public_id")
    val enrichmentTaskPublicId: String,
    val status: String,
    val message: String,
    @param:Json(name = "image_hash")
    val imageHash: String,
    @param:Json(name = "thumbnail_path")
    val thumbnailPath: String?,
    @param:Json(name = "duplicate_status")
    val duplicateStatus: String,
    @param:Json(name = "duplicate_of_id")
    val duplicateOfId: Long?,
    @param:Json(name = "upload_size_bytes")
    val uploadSizeBytes: Long? = null,
    @param:Json(name = "duration_ms")
    val durationMs: Long? = null,
    @param:Json(name = "timing_ms")
    val timingMs: Map<String, Long>? = null,
)

data class PendingCategorySuggestionDto(
    @param:Json(name = "decision_public_id")
    val decisionPublicId: String,
    val category: String,
    val score: Double,
    @param:Json(name = "sample_size")
    val sampleSize: Int,
    @param:Json(name = "algorithm_version")
    val algorithmVersion: String,
)

data class PendingDuplicateCandidateDto(
    @param:Json(name = "decision_public_id")
    val decisionPublicId: String,
    @param:Json(name = "candidate_id")
    val candidateId: Long,
    @param:Json(name = "candidate_public_id")
    val candidatePublicId: String? = null,
    val score: Double,
    val reasons: List<String> = emptyList(),
    @param:Json(name = "algorithm_version")
    val algorithmVersion: String,
)

data class ExpenseDto(
    val id: Long,
    @param:Json(name = "public_id")
    val publicId: String? = null,
    @param:Json(name = "amount_cents")
    val amountCents: Long?,
    @param:Json(name = "home_amount_cents")
    val homeAmountCents: Long? = null,
    @param:Json(name = "home_currency")
    val homeCurrency: String? = null,
    @param:Json(name = "original_currency")
    val originalCurrency: String? = null,
    @param:Json(name = "original_amount")
    val originalAmount: String? = null,
    @param:Json(name = "fx_rate")
    val fxRate: String? = null,
    @param:Json(name = "fx_rate_date")
    val fxRateDate: String? = null,
    @param:Json(name = "fx_source")
    val fxSource: String? = null,
    @param:Json(name = "fx_status")
    val fxStatus: String? = null,
    @param:Json(name = "fx_task")
    val fxTask: BackgroundTaskDto? = null,
    @param:Json(name = "original_currency_code")
    val originalCurrencyCode: String? = null,
    @param:Json(name = "original_amount_minor")
    val originalAmountMinor: Long? = null,
    @param:Json(name = "exchange_rate_to_cny")
    val exchangeRateToCny: String? = null,
    @param:Json(name = "exchange_rate_date")
    val exchangeRateDate: String? = null,
    @param:Json(name = "exchange_rate_source")
    val exchangeRateSource: String? = null,
    val merchant: String?,
    val category: String,
    @param:Json(name = "category_one_off")
    val categoryOneOff: Boolean? = null,
    @param:Json(name = "category_suggestion")
    val categorySuggestion: PendingCategorySuggestionDto? = null,
    @param:Json(name = "duplicate_candidates")
    val duplicateCandidates: List<PendingDuplicateCandidateDto> = emptyList(),
    val note: String?,
    val source: String,
    @param:Json(name = "image_path")
    val imagePath: String?,
    @param:Json(name = "thumbnail_path")
    val thumbnailPath: String?,
    @param:Json(name = "image_deleted_at")
    val imageDeletedAt: String? = null,
    @param:Json(name = "thumbnail_deleted_at")
    val thumbnailDeletedAt: String? = null,
    @param:Json(name = "image_hash")
    val imageHash: String?,
    @param:Json(name = "raw_text")
    val rawText: String?,
    val confidence: Double?,
    @param:Json(name = "duplicate_status")
    val duplicateStatus: String,
    @param:Json(name = "duplicate_of_id")
    val duplicateOfId: Long?,
    @param:Json(name = "duplicate_reason")
    val duplicateReason: String?,
    val tags: String?,
    @param:Json(name = "value_score")
    val valueScore: Int?,
    @param:Json(name = "regret_score")
    val regretScore: Int?,
    val status: String,
    @param:Json(name = "expense_time")
    val expenseTime: String?,
    @param:Json(name = "created_at")
    val createdAt: String,
    @param:Json(name = "updated_at")
    val updatedAt: String,
    @param:Json(name = "row_version")
    val rowVersion: Long,
    @param:Json(name = "fact_revision")
    val factRevision: Long = 0L,
    @param:Json(name = "confirmed_at")
    val confirmedAt: String?,
    @param:Json(name = "rejected_at")
    val rejectedAt: String?,
    @param:Json(name = "accounting_time")
    val accountingTime: ExpenseAccountingTimeDto? = null,
    @param:Json(name = "confirmation_receipt")
    val confirmationReceipt: ExpenseConfirmationReceiptDto? = null,
    @param:Json(name = "recognition_time")
    val recognitionTime: RecognitionTime? = null,
    @param:Json(name = "recognition_notes")
    val recognitionNotes: List<String> = emptyList(),
    @param:Json(name = "recognition_fields")
    val recognitionFields: List<com.ticketbox.domain.model.RecognitionFieldCandidate> = emptyList(),
    @param:Json(name = "recognition_text_lines")
    val recognitionTextLines: com.ticketbox.domain.model.RecognitionTextLines? = null,
)

@JsonClass(generateAdapter = true)
data class ExpenseUpdateRequest(
    @param:Json(name = "recognition_time_choice")
    val recognitionTimeChoice: com.ticketbox.domain.model.RecognitionTimeChoice? = null,
    @param:Json(name = "recognition_field_choices")
    val recognitionFieldChoices: List<com.ticketbox.domain.model.RecognitionFieldChoice>? = null,
    @param:Json(name = "original_text_feedback")
    val originalTextFeedback: List<com.ticketbox.domain.model.OriginalTextFeedback>? = null,
    @param:Json(name = "category_choice")
    val categoryChoice: String? = null,
    @param:Json(name = "category_decision_public_id")
    val categoryDecisionPublicId: String? = null,
    @param:Json(name = "expected_row_version")
    val expectedRowVersion: Long? = null,
    @param:Json(name = "original_currency")
    val originalCurrency: String? = null,
    @param:Json(name = "original_amount")
    val originalAmount: String? = null,
    @param:Json(name = "spent_at")
    val spentAt: String? = null,
    @param:Json(name = "manual_exchange_rate")
    val manualExchangeRate: String? = null,
    val merchant: String?,
    val category: String?,
    val note: String?,
    @param:Json(name = "expense_time")
    val expenseTime: String?,
    val tags: String?,
    @param:Json(name = "value_score")
    val valueScore: Int?,
    @param:Json(name = "regret_score")
    val regretScore: Int?,
    @param:Json(name = "time_input")
    val timeInput: ExpenseTimeInputDto? = null,
    @param:Json(ignore = true)
    @Transient
    val clearOriginalAmount: Boolean = false,
)

/**
 * Body for ``POST /api/expenses/manual`` (backend ``ExpenseManualCreateRequest``).
 *
 * Dedicated create DTO — this endpoint previously reused [ExpenseUpdateRequest]
 * and only stayed safe because the create path always left ``expectedRowVersion``
 * null and Moshi omitted the key; the backend create model is ``extra="forbid"``
 * and does NOT declare ``expected_row_version``, so any non-null value would 422.
 * A separate type makes that contract structural instead of accidental.
 */
@JsonClass(generateAdapter = true)
data class ExpenseManualCreateRequestDto(
    @param:Json(name = "original_currency")
    val originalCurrency: String? = null,
    @param:Json(name = "original_amount")
    val originalAmount: String? = null,
    @param:Json(name = "spent_at")
    val spentAt: String? = null,
    val merchant: String?,
    val category: String?,
    @param:Json(name = "category_choice")
    val categoryChoice: String? = null,
    val note: String?,
    @param:Json(name = "expense_time")
    val expenseTime: String?,
    val tags: String?,
    @param:Json(name = "value_score")
    val valueScore: Int?,
    @param:Json(name = "regret_score")
    val regretScore: Int?,
    // issue #65 slice 4: device-unique idempotency ref for offline-capable
    // manual create. New submissions always capture a UUID before persistence.
    // Nullable only to read legacy durable JSON; a missing ref requires review
    // and must never be regenerated during replay.
    @param:Json(name = "client_ref")
    val clientRef: String? = null,
    @param:Json(name = "home_currency_code")
    val homeCurrencyCode: String? = null,
    @param:Json(name = "time_input")
    val timeInput: ExpenseTimeInputDto? = null,
    val funding: List<ExpenseFundingPartDto>? = null,
)

/**
 * ADR-0038 PR-2b: optimistic-concurrency token shared by the
 * confirm / reject / mark-not-duplicate state-machine POSTs and OCR retry.
 *
 * Client passes the ``rowVersion`` of the last ``Expense`` snapshot it
 * saw. Backend ``UPDATE WHERE row_version = expected_row_version``
 * rejects stale writes with HTTP 409 (ADR-0041).
 */
@JsonClass(generateAdapter = true)
data class ExpenseStateTokenRequest(
    @param:Json(name = "expected_row_version")
    val expectedRowVersion: Long,
    val funding: List<ExpenseFundingPartDto>? = null,
    @param:Json(name = "duplicate_decision_public_id")
    val duplicateDecisionPublicId: String? = null,
    val region: OcrRegionRequestDto? = null,
    val changes: ExpenseUpdateRequest? = null,
)

@JsonClass(generateAdapter = true)
data class OcrRegionRequestDto(
    @param:Json(name = "image_sha256") val imageSha256: String,
    val box: List<Int>,
)

/**
 * ADR-0042 Slice E-2: ``POST /api/expenses/{id}/recognize-text`` body.
 *
 * Body-carrying (unlike the token-only [ExpenseStateTokenRequest]): the client
 * supplies the receipt text it pasted and the server parses it into the draft
 * fields (DISTINCT from OCR retry, which re-runs the server OCR provider on the
 * stored image). ``expectedRowVersion`` is the optimistic-concurrency token; the
 * outbox row strips it to ``0L`` and the dispatcher overwrites it from the row on
 * replay, so a KeepMine token refresh doesn't require re-serialising ``rawText``.
 */
@JsonClass(generateAdapter = true)
data class ExpenseRecognizeTextRequestDto(
    @param:Json(name = "expected_row_version")
    val expectedRowVersion: Long,
    @param:Json(name = "raw_text")
    val rawText: String,
)

data class NotificationDraftRequestDto(
    val source: String,
    @param:Json(name = "original_currency")
    val originalCurrency: String? = null,
    @param:Json(name = "original_amount")
    val originalAmount: String? = null,
    @param:Json(name = "spent_at")
    val spentAt: String? = null,
    val merchant: String?,
    val category: String?,
    @param:Json(name = "expense_time")
    val expenseTime: String?,
    // 这条通知的**每次投递身份** = notificationIdentityKey(sbn.key, sbn.postTime) 的 hash(不是原始 key)。
    // 后端幂等键以它为主轴去重——两个不同投递身份即便同金额同商户同分钟也各记一笔,同一投递身份重发才去重
    // (codex PR#20 P1/P2)。Moshi 省略 null=旧内容键回退(非通知来源)。
    @param:Json(name = "notification_key")
    val notificationKey: String? = null,
)

@JsonClass(generateAdapter = true)
data class ConfirmedOffsetStreamDto(
    @param:Json(name = "public_id")
    val publicId: String,
    val kind: ExpenseOffsetKindDto,
    @param:Json(name = "amount_cents")
    val amountCents: Long,
    @param:Json(name = "original_amount_minor")
    val originalAmountMinor: Long,
    @param:Json(name = "original_currency_code")
    val originalCurrencyCode: String,
    @param:Json(name = "home_currency_code")
    val homeCurrencyCode: String,
    val category: String,
)

@JsonClass(generateAdapter = true)
data class ConfirmedExpenseStreamItemDto(
    @param:Json(name = "entry_kind")
    val entryKind: ConfirmedStreamEntryKindDto,
    @param:Json(name = "stream_date")
    val streamDate: String?,
    @param:Json(name = "stream_sort_time")
    val streamSortTime: String,
    @param:Json(name = "stream_sort_id")
    val streamSortId: Long,
    @param:Json(name = "stream_amount_cents")
    val streamAmountCents: Long,
    val root: ExpenseDto,
    val offset: ConfirmedOffsetStreamDto? = null,
    @param:Json(name = "lineage_status")
    val lineageStatus: ExpenseLineageStatusDto,
    @param:Json(name = "lineage_home_net_cents")
    val lineageHomeNetCents: Long,
)

data class PaginatedExpensesDto(
    val items: List<ConfirmedExpenseStreamItemDto>,
    val page: Int,
    @param:Json(name = "page_size")
    val pageSize: Int,
    val total: Int,
    @param:Json(name = "calendar_revision")
    val calendarRevision: Long? = null,
    @param:Json(name = "undated_expense_count")
    val undatedExpenseCount: Int? = null,
)
