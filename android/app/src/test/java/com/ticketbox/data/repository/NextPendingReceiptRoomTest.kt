package com.ticketbox.data.repository

import android.app.Application
import android.os.Looper
import androidx.room.Room
import com.ticketbox.data.local.AppDatabase
import com.ticketbox.data.local.ExpenseDao
import com.ticketbox.data.remote.dto.ExpenseDto
import com.ticketbox.ui.screens.pending.NeedsReviewFilter
import com.ticketbox.ui.screens.pending.applyNeedsReviewFilter
import com.ticketbox.ui.screens.pending.scopedQueueIdsForFilter
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.flow.distinctUntilChanged
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.flow.produceIn
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.withTimeout
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.RuntimeEnvironment
import org.robolectric.Shadows
import org.robolectric.annotation.Config
import org.robolectric.annotation.SQLiteMode
import kotlin.test.assertEquals
import kotlin.test.assertNull
import kotlin.test.assertTrue

@RunWith(RobolectricTestRunner::class)
@Config(application = Application::class, sdk = [35])
@SQLiteMode(SQLiteMode.Mode.NATIVE)
class NextPendingReceiptRoomTest {
    @Test fun liveQueryExcludesCurrentReceiptOtherLedgerAndConfirmedRows() {
        runBlocking(Dispatchers.IO) {
            val db = Room.inMemoryDatabaseBuilder(RuntimeEnvironment.getApplication(), AppDatabase::class.java).build()
            try {
                val dao = db.expenseDao()
                val row = confirmedExpenseDtoFixture().copy(status = "pending")
                dao.insert(row.copy(id = 1, publicId = "receipt-1").toEntity("family"))
                dao.insert(row.copy(id = 2, publicId = "receipt-2").toEntity("other"))
                val ids = dao.observeNextPendingId("family", 1).distinctUntilChanged().produceIn(this)
                try {
                    withTimeout(10_000) {
                        assertNull(ids.receive())
                        val third = row.copy(id = 3, publicId = "receipt-3").toEntity("family")
                        val pk = dao.insert(third)
                        assertEquals(3L, ids.receive())
                        dao.update(third.copy(id = pk, status = "confirmed"))
                        assertNull(ids.receive())

                        val b10 = row.copy(id = 10, publicId = "b-10", createdAt = "2026-09-01T10:00:00Z").toEntity("family")
                        val b20 = row.copy(id = 20, publicId = "b-20", createdAt = "2026-09-01T10:01:00Z").toEntity("family")
                        val out99 = row.copy(id = 99, publicId = "out-99", createdAt = "2026-09-01T12:00:00Z").toEntity("family")
                        val pk10 = dao.insert(b10)
                        val pk20 = dao.insert(b20)
                        dao.insert(out99)
                        assertEquals(99L, dao.observeNextPendingId("family", 10L).first())
                        val scopedAfter10 = dao.observeNextPendingId(
                            "family", 10L, filterByBatch = true, batchIds = listOf(10L, 20L),
                        ).first()
                        assertEquals(20L, scopedAfter10)
                        dao.update(b10.copy(id = pk10, status = "confirmed"))
                        dao.update(b20.copy(id = pk20, status = "confirmed"))
                        val scopedAfter20 = dao.observeNextPendingId(
                            "family", 20L, filterByBatch = true, batchIds = listOf(10L, 20L),
                        ).first()
                        assertNull(scopedAfter20)
                        assertEquals(99L, dao.observeNextPendingId("family", 20L).first())
                        val readyRow = row.copy(id = 30, publicId = "r-30", amountCents = 1500L, merchant = "可确认店", category = "餐饮").toEntity("filtered-family")
                        val pk30 = dao.insert(readyRow)
                        dao.insert(row.copy(id = 31, publicId = "m-31", amountCents = null, originalAmountMinor = null, merchant = "缺金额店").toEntity("filtered-family"))
                        val filter = NeedsReviewFilter.ReadyToConfirm
                        val scopedIds = scopedQueueIdsForFilter(
                            applyNeedsReviewFilter(dao.getPending("filtered-family").map { it.toDomain() }, filter), filter,
                        )
                        dao.update(readyRow.copy(id = pk30, status = "confirmed"))
                        assertNull(dao.observeNextPendingId("filtered-family", 30L, filterByBatch = scopedIds.isNotEmpty(), batchIds = scopedIds).first())
                        verifyMultiChunkBatchOrderingAndExhaustion(dao, row)
                    }
                } finally { ids.cancel() }
            } finally { db.close() }
        }
        Shadows.shadowOf(Looper.getMainLooper()).idle()
    }

    private suspend fun verifyMultiChunkBatchOrderingAndExhaustion(
        dao: ExpenseDao,
        template: ExpenseDto,
    ) {
        val ledger = "chunked-batch-ledger"
        val firstChunkOlder = template.copy(id = 1001L, publicId = "c1-1001", createdAt = "2026-09-02T09:00:00Z").toEntity(ledger)
        val thirdChunkNewer = template.copy(id = 2150L, publicId = "c3-2150", createdAt = "2026-09-02T11:00:00Z").toEntity(ledger)
        val outOfBatchNewest = template.copy(id = 9999L, publicId = "out-9999", createdAt = "2026-09-02T12:00:00Z").toEntity(ledger)
        val pkOlder = dao.insert(firstChunkOlder)
        val pkNewer = dao.insert(thirdChunkNewer)
        dao.insert(outOfBatchNewest)
        val largeBatch = (1000L..2150L).toList()
        assertTrue(largeBatch.size > 1100)
        assertEquals(2150L, dao.observeNextPendingId(ledger, 1000L, filterByBatch = true, batchIds = largeBatch).first())
        dao.update(thirdChunkNewer.copy(id = pkNewer, status = "confirmed"))
        assertEquals(1001L, dao.observeNextPendingId(ledger, 2150L, filterByBatch = true, batchIds = largeBatch).first())
        dao.update(firstChunkOlder.copy(id = pkOlder, status = "confirmed"))
        assertNull(dao.observeNextPendingId(ledger, 1001L, filterByBatch = true, batchIds = largeBatch).first())
        assertEquals(9999L, dao.observeNextPendingId(ledger, 1001L).first())
    }
}
