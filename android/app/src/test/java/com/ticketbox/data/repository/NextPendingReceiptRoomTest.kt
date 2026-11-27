package com.ticketbox.data.repository

import android.app.Application
import androidx.room.Room
import com.ticketbox.data.local.AppDatabase
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.flow.distinctUntilChanged
import kotlinx.coroutines.flow.produceIn
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.withTimeout
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.RuntimeEnvironment
import org.robolectric.annotation.Config
import org.robolectric.annotation.SQLiteMode
import kotlin.test.assertEquals
import kotlin.test.assertNull

@RunWith(RobolectricTestRunner::class)
@Config(application = Application::class, sdk = [35])
@SQLiteMode(SQLiteMode.Mode.NATIVE)
class NextPendingReceiptRoomTest {
    @Test fun liveQueryExcludesCurrentReceiptOtherLedgerAndConfirmedRows() = runBlocking(Dispatchers.IO) {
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
                }
            } finally { ids.cancel() }
        } finally { db.close() }
    }
}
