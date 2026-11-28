package com.ticketbox.data.local

import android.content.Context
import androidx.room.Database
import androidx.room.Room
import androidx.room.RoomDatabase
import androidx.room.migration.Migration
import androidx.sqlite.db.SupportSQLiteDatabase
import com.ticketbox.domain.model.FxContract

@Database(
    entities = [NotificationSnapshotEntity::class, DebtBillInputEntity::class, FundsInputEntity::class, SavedQueryInputEntity::class, RuleDefinitionInputEntity::class, MerchantCreationInputEntity::class, ExpenseEntity::class, PendingMutationEntity::class, ExpenseOffsetStreamEntity::class, StatsProjectionCacheEntity::class, GoalQueryCacheEntity::class, MonthlyArrangementCacheEntity::class, RepaymentReviewInputEntity::class, ExpenseFactQueryCacheEntity::class, ExpenseFactInputEntity::class],
    version = 34,
    exportSchema = true,
)
abstract class AppDatabase : RoomDatabase() {
    abstract fun notificationSnapshotDao(): NotificationSnapshotDao
    abstract fun debtBillInputDao(): DebtBillInputDao
    abstract fun fundsInputDao(): FundsInputDao
    abstract fun savedQueryInputDao(): SavedQueryInputDao
    abstract fun ruleDefinitionInputDao(): RuleDefinitionInputDao
    abstract fun merchantCreationInputDao(): MerchantCreationInputDao
    abstract fun expenseDao(): ExpenseDao
    abstract fun pendingMutationDao(): PendingMutationDao
    abstract fun monthlyArrangementCacheDao(): MonthlyArrangementCacheDao
    abstract fun incomeQueryCacheDao(): IncomeQueryCacheDao
    abstract fun repaymentReviewInputDao(): RepaymentReviewInputDao

    companion object {
        internal val Migration33To34 = object : Migration(33, 34) {
            override fun migrate(db: SupportSQLiteDatabase) {
                db.execSQL("ALTER TABLE expenses ADD COLUMN categoryOneOff INTEGER")
            }
        }
        internal val Migration32To33 = object : Migration(32, 33) {
            override fun migrate(db: SupportSQLiteDatabase) {
                db.execSQL("CREATE TABLE IF NOT EXISTS notification_snapshots (slotKey TEXT NOT NULL, deliveryKey TEXT NOT NULL, postTimeMillis INTEGER NOT NULL, cardsJson TEXT NOT NULL, originalId INTEGER NOT NULL, closed INTEGER NOT NULL, PRIMARY KEY(slotKey))")
            }
        }
        internal val Migration31To32 = object : Migration(31, 32) {
            override fun migrate(db: SupportSQLiteDatabase) {
                db.execSQL("CREATE TABLE IF NOT EXISTS debt_bill_inputs (captureKey TEXT NOT NULL, ownerKey TEXT NOT NULL, ledgerId TEXT NOT NULL, creationKey TEXT NOT NULL, payloadJson TEXT NOT NULL, draftJson TEXT NOT NULL, sourceJson TEXT, parseAttemptKey TEXT, parseExpectedRowVersion INTEGER, closed INTEGER NOT NULL, PRIMARY KEY(captureKey))")
            }
        }
        @Volatile
        private var instance: AppDatabase? = null

        private val Migration1To2 = object : Migration(1, 2) {
            override fun migrate(db: SupportSQLiteDatabase) {
                db.execSQL(
                    """
                    CREATE TABLE IF NOT EXISTS expenses_new (
                        id INTEGER PRIMARY KEY AUTOINCREMENT NOT NULL,
                        serverId INTEGER NOT NULL,
                        publicId TEXT NOT NULL,
                        amountCents INTEGER,
                        merchant TEXT,
                        category TEXT NOT NULL,
                        note TEXT,
                        source TEXT NOT NULL,
                        thumbnailPath TEXT,
                        imageHash TEXT,
                        rawText TEXT,
                        duplicateStatus TEXT NOT NULL,
                        duplicateOfId INTEGER,
                        duplicateReason TEXT,
                        tags TEXT,
                        valueScore INTEGER,
                        regretScore INTEGER,
                        status TEXT NOT NULL,
                        expenseTime TEXT,
                        createdAt TEXT NOT NULL,
                        confirmedAt TEXT,
                        updatedAt TEXT
                    )
                    """.trimIndent(),
                )
                db.execSQL(
                    """
                    INSERT INTO expenses_new (
                        id,
                        serverId,
                        publicId,
                        amountCents,
                        merchant,
                        category,
                        note,
                        source,
                        thumbnailPath,
                        imageHash,
                        rawText,
                        duplicateStatus,
                        duplicateOfId,
                        duplicateReason,
                        tags,
                        valueScore,
                        regretScore,
                        status,
                        expenseTime,
                        createdAt,
                        confirmedAt,
                        updatedAt
                    )
                    SELECT
                        id,
                        serverId,
                        'server-' || serverId,
                        amountCents,
                        merchant,
                        category,
                        note,
                        source,
                        thumbnailPath,
                        imageHash,
                        rawText,
                        duplicateStatus,
                        duplicateOfId,
                        duplicateReason,
                        tags,
                        valueScore,
                        regretScore,
                        status,
                        expenseTime,
                        createdAt,
                        confirmedAt,
                        updatedAt
                    FROM expenses
                    """.trimIndent(),
                )
                db.execSQL("DROP TABLE expenses")
                db.execSQL("ALTER TABLE expenses_new RENAME TO expenses")
                db.execSQL("CREATE UNIQUE INDEX IF NOT EXISTS index_expenses_serverId ON expenses (serverId)")
                db.execSQL("CREATE UNIQUE INDEX IF NOT EXISTS index_expenses_publicId ON expenses (publicId)")
            }
        }

        private val Migration2To3 = object : Migration(2, 3) {
            override fun migrate(db: SupportSQLiteDatabase) {
                db.execSQL("CREATE INDEX IF NOT EXISTS index_expenses_status_expenseTime ON expenses (status, expenseTime)")
                db.execSQL("CREATE INDEX IF NOT EXISTS index_expenses_status_confirmedAt ON expenses (status, confirmedAt)")
                db.execSQL("CREATE INDEX IF NOT EXISTS index_expenses_status_createdAt ON expenses (status, createdAt)")
            }
        }

        // v0.4-alpha1 multi-ledger foundation: every confirmed-cache row belongs to
        // a specific ledger. Existing rows are tagged with the sentinel ledgerId
        // 'legacy' and will be replaced the next time a token-bound ledger refreshes
        // its cache. We never use destructiveMigration.
        private val Migration3To4 = object : Migration(3, 4) {
            override fun migrate(db: SupportSQLiteDatabase) {
                db.execSQL(
                    "ALTER TABLE expenses ADD COLUMN ledgerId TEXT NOT NULL DEFAULT 'legacy'",
                )
                db.execSQL(
                    "CREATE INDEX IF NOT EXISTS index_expenses_ledgerId ON expenses (ledgerId)",
                )
            }
        }

        private val Migration4To5 = object : Migration(4, 5) {
            override fun migrate(db: SupportSQLiteDatabase) {
                db.execSQL("ALTER TABLE expenses ADD COLUMN originalCurrencyCode TEXT NOT NULL DEFAULT '${FxContract.HomeCurrency.storageKey}'")
                db.execSQL("ALTER TABLE expenses ADD COLUMN originalAmountMinor INTEGER")
                db.execSQL("ALTER TABLE expenses ADD COLUMN exchangeRateToCny TEXT")
                db.execSQL("ALTER TABLE expenses ADD COLUMN exchangeRateDate TEXT")
                db.execSQL("ALTER TABLE expenses ADD COLUMN exchangeRateSource TEXT")
                db.execSQL(
                    """
                    UPDATE expenses
                    SET originalAmountMinor = amountCents,
                        exchangeRateToCny = CASE WHEN amountCents IS NULL THEN NULL ELSE '${FxContract.BaseRateToHome}' END,
                        exchangeRateSource = CASE WHEN amountCents IS NULL THEN NULL ELSE '${FxContract.SourceBase}' END
                    WHERE originalCurrencyCode = '${FxContract.HomeCurrency.storageKey}'
                    """.trimIndent(),
                )
            }
        }

        private val Migration5To6 = object : Migration(5, 6) {
            override fun migrate(db: SupportSQLiteDatabase) {
                db.execSQL("ALTER TABLE expenses ADD COLUMN homeCurrencyCode TEXT NOT NULL DEFAULT '${FxContract.HomeCurrency.storageKey}'")
                db.execSQL("ALTER TABLE expenses ADD COLUMN fxStatus TEXT NOT NULL DEFAULT '${FxContract.StatusReady}'")
            }
        }

        private val Migration6To7 = object : Migration(6, 7) {
            override fun migrate(db: SupportSQLiteDatabase) {
                db.execSQL("DROP INDEX IF EXISTS index_expenses_serverId")
                db.execSQL(
                    """
                    CREATE UNIQUE INDEX IF NOT EXISTS index_expenses_ledgerId_serverId
                    ON expenses (ledgerId, serverId)
                    """.trimIndent(),
                )
            }
        }

        private val Migration7To8 = object : Migration(7, 8) {
            override fun migrate(db: SupportSQLiteDatabase) {
                db.execSQL("ALTER TABLE expenses ADD COLUMN imageDeletedAt TEXT")
                db.execSQL("ALTER TABLE expenses ADD COLUMN thumbnailDeletedAt TEXT")
                db.execSQL("ALTER TABLE expenses ADD COLUMN confidence REAL")
            }
        }

        // ADR-0038 PR-2f: offline outbox skeleton. New table only —
        // no ALTER on existing tables, no backfill needed. The
        // skeleton is landable without PR-2g (WorkManager drain) so
        // a partial roll-out leaves the queue empty rather than
        // wedged.
        private val Migration8To9 = object : Migration(8, 9) {
            override fun migrate(db: SupportSQLiteDatabase) {
                db.execSQL(
                    """
                    CREATE TABLE IF NOT EXISTS pending_mutations (
                        id INTEGER PRIMARY KEY AUTOINCREMENT NOT NULL,
                        type TEXT NOT NULL,
                        targetId TEXT NOT NULL,
                        payload TEXT NOT NULL,
                        expectedUpdatedAt TEXT NOT NULL,
                        status TEXT NOT NULL,
                        retryCount INTEGER NOT NULL DEFAULT 0,
                        lastError TEXT,
                        createdAt TEXT NOT NULL,
                        attemptedAt TEXT,
                        completedAt TEXT
                    )
                    """.trimIndent(),
                )
                db.execSQL(
                    "CREATE INDEX IF NOT EXISTS index_pending_mutations_createdAt ON pending_mutations (createdAt)",
                )
                db.execSQL(
                    "CREATE INDEX IF NOT EXISTS index_pending_mutations_targetId_status ON pending_mutations (targetId, status)",
                )
                db.execSQL(
                    "CREATE INDEX IF NOT EXISTS index_pending_mutations_status ON pending_mutations (status)",
                )
            }
        }

        private val Migration9To10 = object : Migration(9, 10) {
            override fun migrate(db: SupportSQLiteDatabase) {
                db.execSQL("ALTER TABLE pending_mutations ADD COLUMN serverUrl TEXT NOT NULL DEFAULT ''")
                db.execSQL("ALTER TABLE pending_mutations ADD COLUMN ledgerId TEXT NOT NULL DEFAULT ''")
                db.execSQL(
                    "CREATE INDEX IF NOT EXISTS index_pending_mutations_serverUrl_ledgerId_createdAt ON pending_mutations (serverUrl, ledgerId, createdAt)",
                )
                db.execSQL(
                    "CREATE INDEX IF NOT EXISTS index_pending_mutations_serverUrl_ledgerId_targetId_status ON pending_mutations (serverUrl, ledgerId, targetId, status)",
                )
                db.execSQL(
                    "CREATE INDEX IF NOT EXISTS index_pending_mutations_serverUrl_ledgerId_status ON pending_mutations (serverUrl, ledgerId, status)",
                )
            }
        }

        // ADR-0041 phase-3 slice C: flip the optimistic-concurrency token from
        // the row's ``updated_at`` ISO string to the server-side ``row_version``
        // monotonic int. Two structural changes:
        //   1. expenses cache gains a ``rowVersion`` column (DEFAULT 1; the real
        //      value arrives on the next sync refresh).
        //   2. The outbox token column changes TEXT → INTEGER. SQLite can't ALTER
        //      a column type, and a string ``updated_at`` token captured by a
        //      pre-0041 build cannot be replayed against the int-CAS backend.
        //      Preserve the intent as FAILED with a review marker and token 0;
        //      v14 later quarantines it without guessing an owner. Losing an
        //      offline financial intent during an app upgrade is never valid.
        // SQL exposed as a list (not inline) so AppDatabaseMigrationSqlTest (JVM,
        // sqlite-jdbc) runs the EXACT production statements against in-memory
        // SQLite, while the instrumented AppDatabaseMigrationTest hands the
        // Migration10To11 object below to MigrationTestHelper and validates the
        // result against the exported 11.json on a device.
        internal val MIGRATION_10_11_STATEMENTS: List<String> = listOf(
            "ALTER TABLE expenses ADD COLUMN rowVersion INTEGER NOT NULL DEFAULT 1",
            "ALTER TABLE pending_mutations RENAME TO pending_mutations_v10",
            "DROP INDEX IF EXISTS index_pending_mutations_createdAt",
            "DROP INDEX IF EXISTS index_pending_mutations_targetId_status",
            "DROP INDEX IF EXISTS index_pending_mutations_status",
            "DROP INDEX IF EXISTS index_pending_mutations_serverUrl_ledgerId_createdAt",
            "DROP INDEX IF EXISTS index_pending_mutations_serverUrl_ledgerId_targetId_status",
            "DROP INDEX IF EXISTS index_pending_mutations_serverUrl_ledgerId_status",
            """
            CREATE TABLE IF NOT EXISTS pending_mutations (
                id INTEGER PRIMARY KEY AUTOINCREMENT NOT NULL,
                serverUrl TEXT NOT NULL DEFAULT '',
                ledgerId TEXT NOT NULL DEFAULT '',
                type TEXT NOT NULL,
                targetId TEXT NOT NULL,
                payload TEXT NOT NULL,
                expectedRowVersion INTEGER NOT NULL DEFAULT 0,
                status TEXT NOT NULL,
                retryCount INTEGER NOT NULL DEFAULT 0,
                lastError TEXT,
                createdAt TEXT NOT NULL,
                attemptedAt TEXT,
                completedAt TEXT
            )
            """.trimIndent(),
            """
            INSERT INTO pending_mutations (
                id, serverUrl, ledgerId, type, targetId, payload,
                expectedRowVersion, status, retryCount, lastError,
                createdAt, attemptedAt, completedAt
            )
            SELECT
                id, serverUrl, ledgerId, type, targetId, payload,
                0,
                CASE WHEN status = 'done' THEN 'done' ELSE 'failed' END,
                retryCount,
                CASE
                    WHEN status = 'done' THEN lastError
                    ELSE 'legacy_concurrency_token_requires_review'
                END,
                createdAt, attemptedAt, completedAt
            FROM pending_mutations_v10
            """.trimIndent(),
            "DROP TABLE pending_mutations_v10",
            "CREATE INDEX IF NOT EXISTS index_pending_mutations_createdAt ON pending_mutations (createdAt)",
            "CREATE INDEX IF NOT EXISTS index_pending_mutations_targetId_status ON pending_mutations (targetId, status)",
            "CREATE INDEX IF NOT EXISTS index_pending_mutations_status ON pending_mutations (status)",
            "CREATE INDEX IF NOT EXISTS index_pending_mutations_serverUrl_ledgerId_createdAt ON pending_mutations (serverUrl, ledgerId, createdAt)",
            "CREATE INDEX IF NOT EXISTS index_pending_mutations_serverUrl_ledgerId_targetId_status ON pending_mutations (serverUrl, ledgerId, targetId, status)",
            "CREATE INDEX IF NOT EXISTS index_pending_mutations_serverUrl_ledgerId_status ON pending_mutations (serverUrl, ledgerId, status)",
        )

        // internal (not private) so AppDatabaseMigrationTest can hand this exact
        // Migration to MigrationTestHelper.runMigrationsAndValidate.
        internal val Migration10To11 = object : Migration(10, 11) {
            override fun migrate(db: SupportSQLiteDatabase) {
                MIGRATION_10_11_STATEMENTS.forEach(db::execSQL)
            }
        }

        // ADR-0042 Slice A: add the request-idempotency key column to the
        // outbox. Nullable additive ALTER (no rebuild, no backfill) — Slice A is
        // groundwork (column + plumbing); the call sites that generate the
        // intent-time UUID land in Slice B+, so rows enqueued before then carry
        // NULL. Exposed as a list so AppDatabaseMigrationSqlTest (JVM,
        // sqlite-jdbc) runs the EXACT production statement, mirroring 10→11.
        internal val MIGRATION_11_12_STATEMENTS: List<String> = listOf(
            "ALTER TABLE pending_mutations ADD COLUMN idempotencyKey TEXT",
        )

        internal val Migration11To12 = object : Migration(11, 12) {
            override fun migrate(db: SupportSQLiteDatabase) {
                MIGRATION_11_12_STATEMENTS.forEach(db::execSQL)
            }
        }

        // issue #65 slice 4: offline manual create needs a row that exists BEFORE
        // it has a server id. Two structural changes to the expenses cache:
        //   1. ``serverId`` becomes NULLABLE (null until the CreateExpense outbox
        //      row drains and writes the server id back). SQLite can't ALTER a
        //      column's NOT NULL away, so the table is rebuilt (create-new →
        //      copy → drop → rename → re-index) — the standard SQLite recipe.
        //   2. a nullable ``clientRef`` column + a UNIQUE ``(ledgerId, clientRef)``
        //      index (NULLs distinct, so it only constrains local-create rows).
        // Existing rows copy across unchanged with ``clientRef`` defaulting to
        // NULL (they're all server-originated). Exposed as a list (mirroring
        // 10→11 / 11→12) so AppDatabaseMigrationSqlTest runs the EXACT production
        // statements against in-memory SQLite, while the instrumented
        // AppDatabaseMigrationTest validates the result against the exported
        // 13.json on a device. The column/index definitions match Room's
        // generated 13.json so TableInfo validation passes.
        internal val MIGRATION_12_13_STATEMENTS: List<String> = listOf(
            """
            CREATE TABLE IF NOT EXISTS expenses_new (
                id INTEGER PRIMARY KEY AUTOINCREMENT NOT NULL,
                ledgerId TEXT NOT NULL,
                serverId INTEGER,
                publicId TEXT NOT NULL,
                amountCents INTEGER,
                homeCurrencyCode TEXT NOT NULL,
                originalCurrencyCode TEXT NOT NULL,
                originalAmountMinor INTEGER,
                exchangeRateToCny TEXT,
                exchangeRateDate TEXT,
                exchangeRateSource TEXT,
                fxStatus TEXT NOT NULL,
                merchant TEXT,
                category TEXT NOT NULL,
                note TEXT,
                source TEXT NOT NULL,
                thumbnailPath TEXT,
                imageDeletedAt TEXT,
                thumbnailDeletedAt TEXT,
                imageHash TEXT,
                rawText TEXT,
                confidence REAL,
                duplicateStatus TEXT NOT NULL,
                duplicateOfId INTEGER,
                duplicateReason TEXT,
                tags TEXT,
                valueScore INTEGER,
                regretScore INTEGER,
                status TEXT NOT NULL,
                expenseTime TEXT,
                createdAt TEXT NOT NULL,
                confirmedAt TEXT,
                updatedAt TEXT,
                rowVersion INTEGER NOT NULL DEFAULT 1,
                clientRef TEXT
            )
            """.trimIndent(),
            """
            INSERT INTO expenses_new (
                id, ledgerId, serverId, publicId, amountCents, homeCurrencyCode,
                originalCurrencyCode, originalAmountMinor, exchangeRateToCny,
                exchangeRateDate, exchangeRateSource, fxStatus, merchant, category,
                note, source, thumbnailPath, imageDeletedAt, thumbnailDeletedAt,
                imageHash, rawText, confidence, duplicateStatus, duplicateOfId,
                duplicateReason, tags, valueScore, regretScore, status, expenseTime,
                createdAt, confirmedAt, updatedAt, rowVersion
            )
            SELECT
                id, ledgerId, serverId, publicId, amountCents, homeCurrencyCode,
                originalCurrencyCode, originalAmountMinor, exchangeRateToCny,
                exchangeRateDate, exchangeRateSource, fxStatus, merchant, category,
                note, source, thumbnailPath, imageDeletedAt, thumbnailDeletedAt,
                imageHash, rawText, confidence, duplicateStatus, duplicateOfId,
                duplicateReason, tags, valueScore, regretScore, status, expenseTime,
                createdAt, confirmedAt, updatedAt, rowVersion
            FROM expenses
            """.trimIndent(),
            "DROP TABLE expenses",
            "ALTER TABLE expenses_new RENAME TO expenses",
            "CREATE UNIQUE INDEX IF NOT EXISTS index_expenses_ledgerId_serverId ON expenses (ledgerId, serverId)",
            "CREATE UNIQUE INDEX IF NOT EXISTS index_expenses_ledgerId_clientRef ON expenses (ledgerId, clientRef)",
            "CREATE UNIQUE INDEX IF NOT EXISTS index_expenses_publicId ON expenses (publicId)",
            "CREATE INDEX IF NOT EXISTS index_expenses_status_expenseTime ON expenses (status, expenseTime)",
            "CREATE INDEX IF NOT EXISTS index_expenses_status_confirmedAt ON expenses (status, confirmedAt)",
            "CREATE INDEX IF NOT EXISTS index_expenses_status_createdAt ON expenses (status, createdAt)",
            "CREATE INDEX IF NOT EXISTS index_expenses_ledgerId ON expenses (ledgerId)",
        )

        internal val Migration12To13 = object : Migration(12, 13) {
            override fun migrate(db: SupportSQLiteDatabase) {
                MIGRATION_12_13_STATEMENTS.forEach(db::execSQL)
            }
        }

        internal val MIGRATION_13_14_STATEMENTS: List<String> = listOf(
            "ALTER TABLE pending_mutations ADD COLUMN ownerKey TEXT",
            "DROP INDEX IF EXISTS index_pending_mutations_serverUrl_ledgerId_createdAt",
            "DROP INDEX IF EXISTS index_pending_mutations_serverUrl_ledgerId_targetId_status",
            "DROP INDEX IF EXISTS index_pending_mutations_serverUrl_ledgerId_status",
            "CREATE INDEX IF NOT EXISTS index_pending_mutations_ownerKey_ledgerId_createdAt ON pending_mutations (ownerKey, ledgerId, createdAt)",
            "CREATE INDEX IF NOT EXISTS index_pending_mutations_ownerKey_ledgerId_targetId_status ON pending_mutations (ownerKey, ledgerId, targetId, status)",
            "CREATE INDEX IF NOT EXISTS index_pending_mutations_ownerKey_ledgerId_status ON pending_mutations (ownerKey, ledgerId, status)",
        )

        internal val Migration13To14 = object : Migration(13, 14) {
            override fun migrate(db: SupportSQLiteDatabase) {
                MIGRATION_13_14_STATEMENTS.forEach(db::execSQL)
            }
        }

        // 218-B3 data quality: expenses gains categoryRaw (server-stored category
        // before display normalization) + hasImage (receipt-image presence), so the
        // missing-category / confirmed-without-image filters on cached rows match
        // the backend predicates. categoryRaw stays NULL for pre-existing rows
        // (filters fall back to the normalized ``category`` until the next sync);
        // hasImage backfills best-effort from the thumbnail columns and likewise
        // self-heals on the next sync rewrite.
        internal val MIGRATION_14_15_STATEMENTS: List<String> = listOf(
            "ALTER TABLE expenses ADD COLUMN categoryRaw TEXT",
            "ALTER TABLE expenses ADD COLUMN hasImage INTEGER NOT NULL DEFAULT 0",
            "UPDATE expenses SET hasImage = 1 WHERE thumbnailPath IS NOT NULL AND thumbnailDeletedAt IS NULL",
        )

        internal val Migration14To15 = object : Migration(14, 15) {
            override fun migrate(db: SupportSQLiteDatabase) {
                MIGRATION_14_15_STATEMENTS.forEach(db::execSQL)
            }
        }

        internal val MIGRATION_15_16_STATEMENTS: List<String> = listOf(
            "ALTER TABLE expenses ADD COLUMN factRevision INTEGER NOT NULL DEFAULT 0",
        )

        internal val Migration15To16 = object : Migration(15, 16) {
            override fun migrate(db: SupportSQLiteDatabase) {
                MIGRATION_15_16_STATEMENTS.forEach(db::execSQL)
            }
        }

        internal val MIGRATION_16_17_STATEMENTS: List<String> = listOf(
            "ALTER TABLE expenses ADD COLUMN streamDate TEXT",
            "ALTER TABLE expenses ADD COLUMN streamSortTime TEXT",
            "ALTER TABLE expenses ADD COLUMN streamSortId INTEGER",
            "ALTER TABLE expenses ADD COLUMN streamAmountCents INTEGER",
            "ALTER TABLE expenses ADD COLUMN lineageStatus TEXT",
            "ALTER TABLE expenses ADD COLUMN lineageHomeNetCents INTEGER",
            """
            CREATE TABLE IF NOT EXISTS expense_offset_stream (
                ledgerId TEXT NOT NULL,
                publicId TEXT NOT NULL,
                rootServerId INTEGER NOT NULL,
                kind TEXT NOT NULL,
                streamDate TEXT NOT NULL,
                streamSortTime TEXT NOT NULL,
                streamSortId INTEGER NOT NULL,
                streamAmountCents INTEGER NOT NULL,
                amountCents INTEGER NOT NULL,
                originalAmountMinor INTEGER NOT NULL,
                originalCurrencyCode TEXT NOT NULL,
                homeCurrencyCode TEXT NOT NULL,
                category TEXT NOT NULL,
                PRIMARY KEY(ledgerId, publicId)
            )
            """.trimIndent(),
            "CREATE INDEX IF NOT EXISTS index_expense_offset_stream_ledgerId_streamDate " +
                "ON expense_offset_stream (ledgerId, streamDate)",
            "CREATE INDEX IF NOT EXISTS index_expense_offset_stream_ledgerId_rootServerId " +
                "ON expense_offset_stream (ledgerId, rootServerId)",
        )

        internal val Migration16To17 = object : Migration(16, 17) {
            override fun migrate(db: SupportSQLiteDatabase) {
                MIGRATION_16_17_STATEMENTS.forEach(db::execSQL)
            }
        }

        internal val MIGRATION_17_18_STATEMENTS: List<String> = listOf(
            "ALTER TABLE pending_mutations ADD COLUMN receiptJson TEXT DEFAULT NULL",
            "ALTER TABLE pending_mutations ADD COLUMN blocksFollowing INTEGER NOT NULL DEFAULT 1",
        )

        internal val Migration17To18 = object : Migration(17, 18) {
            override fun migrate(db: SupportSQLiteDatabase) {
                MIGRATION_17_18_STATEMENTS.forEach(db::execSQL)
            }
        }

        internal val MIGRATION_18_19_STATEMENTS: List<String> = listOf(
            """
            CREATE TABLE IF NOT EXISTS stats_projection_cache (
                bindingKey TEXT NOT NULL, ledgerId TEXT NOT NULL, kind TEXT NOT NULL,
                month TEXT NOT NULL, tag TEXT NOT NULL, homeCurrencyCode TEXT NOT NULL,
                timezone TEXT NOT NULL, responseJson TEXT NOT NULL, fetchedAt TEXT NOT NULL,
                PRIMARY KEY(bindingKey, kind, month, tag, homeCurrencyCode, timezone)
            )
            """.trimIndent(),
            "CREATE INDEX IF NOT EXISTS index_stats_projection_cache_ledgerId ON stats_projection_cache (ledgerId)",
        )

        internal val Migration18To19 = object : Migration(18, 19) {
            override fun migrate(db: SupportSQLiteDatabase) {
                MIGRATION_18_19_STATEMENTS.forEach(db::execSQL)
            }
        }

        internal val MIGRATION_19_20_STATEMENTS: List<String> = listOf(
            """
            CREATE TABLE IF NOT EXISTS goal_query_cache (
                bindingKey TEXT NOT NULL, ledgerId TEXT NOT NULL, timezone TEXT NOT NULL,
                queryKey TEXT NOT NULL, responseJson TEXT NOT NULL, fetchedAt TEXT NOT NULL,
                PRIMARY KEY(bindingKey, timezone, queryKey)
            )
            """.trimIndent(),
            "CREATE INDEX IF NOT EXISTS index_goal_query_cache_ledgerId ON goal_query_cache (ledgerId)",
        )

        internal val Migration19To20 = object : Migration(19, 20) {
            override fun migrate(db: SupportSQLiteDatabase) {
                MIGRATION_19_20_STATEMENTS.forEach(db::execSQL)
            }
        }

        internal val MIGRATION_20_21_STATEMENTS: List<String> = listOf(
            "ALTER TABLE expenses ADD COLUMN timePrecision TEXT",
            "ALTER TABLE expenses ADD COLUMN timeInstantUtc TEXT",
            "ALTER TABLE expenses ADD COLUMN userLocalDate TEXT",
            "ALTER TABLE expenses ADD COLUMN sourceTimezone TEXT",
            "ALTER TABLE expenses ADD COLUMN sourceUtcOffsetSeconds INTEGER",
            "ALTER TABLE expenses ADD COLUMN accountingDate TEXT",
            "ALTER TABLE expenses ADD COLUMN calendarRevision INTEGER",
            "ALTER TABLE expenses ADD COLUMN accountingDateBasis TEXT",
        )

        internal val Migration20To21 = object : Migration(20, 21) {
            override fun migrate(db: SupportSQLiteDatabase) {
                MIGRATION_20_21_STATEMENTS.forEach(db::execSQL)
            }
        }

        internal val MIGRATION_21_22_STATEMENTS = listOf(
            "CREATE TABLE IF NOT EXISTS monthly_arrangement_cache (bindingKey TEXT NOT NULL, month TEXT NOT NULL, kind TEXT NOT NULL, json TEXT NOT NULL, PRIMARY KEY(bindingKey, month, kind))",
        )
        internal val Migration21To22 = object : Migration(21, 22) {
            override fun migrate(db: SupportSQLiteDatabase) { MIGRATION_21_22_STATEMENTS.forEach(db::execSQL) }
        }

        internal val MIGRATION_22_23_STATEMENTS = listOf(
            "CREATE TABLE IF NOT EXISTS repayment_review_inputs (ownerKey TEXT NOT NULL, ledgerId TEXT NOT NULL, draftPublicId TEXT NOT NULL, serverUrl TEXT NOT NULL, sessionGeneration TEXT NOT NULL, bindingRevision TEXT NOT NULL, originalKey TEXT NOT NULL, currency TEXT NOT NULL, amountText TEXT NOT NULL, debtPublicId TEXT, debtLabel TEXT, debtHomeCurrency TEXT, debtRowVersion INTEGER, submittedAction TEXT, PRIMARY KEY(ownerKey, ledgerId, draftPublicId))",
        )
        internal val Migration22To23 = object : Migration(22, 23) {
            override fun migrate(db: SupportSQLiteDatabase) { MIGRATION_22_23_STATEMENTS.forEach(db::execSQL) }
        }

        internal val MIGRATION_23_24_STATEMENTS = listOf(
            "CREATE TABLE IF NOT EXISTS expense_fact_query_cache (bindingKey TEXT NOT NULL, ledgerId TEXT NOT NULL, expenseId INTEGER NOT NULL, queryKey TEXT NOT NULL, responseJson TEXT NOT NULL, fetchedAt TEXT NOT NULL, PRIMARY KEY(bindingKey, expenseId, queryKey))",
            "CREATE INDEX IF NOT EXISTS index_expense_fact_query_cache_ledgerId ON expense_fact_query_cache (ledgerId)",
            "CREATE TABLE IF NOT EXISTS expense_fact_inputs (ownerKey TEXT NOT NULL, ledgerId TEXT NOT NULL, expenseId INTEGER NOT NULL, formKey TEXT NOT NULL, bindingJson TEXT NOT NULL, originalKey TEXT NOT NULL, inputJson TEXT NOT NULL, PRIMARY KEY(ownerKey, ledgerId, expenseId, formKey))",
        )
        internal val Migration23To24 = object : Migration(23, 24) {
            override fun migrate(db: SupportSQLiteDatabase) { MIGRATION_23_24_STATEMENTS.forEach(db::execSQL) }
        }

        internal val Migration24To25 = object : Migration(24, 25) {
            override fun migrate(db: SupportSQLiteDatabase) {
                db.execSQL("CREATE TABLE IF NOT EXISTS merchant_creation_inputs (serverUrl TEXT NOT NULL, ownerKey TEXT NOT NULL, ledgerId TEXT NOT NULL, kind TEXT NOT NULL, originalKey TEXT NOT NULL, draftJson TEXT NOT NULL, PRIMARY KEY(serverUrl, ownerKey, ledgerId, kind))")
            }
        }

        internal val Migration25To26 = object : Migration(25, 26) {
            override fun migrate(db: SupportSQLiteDatabase) {
                db.execSQL("CREATE TABLE IF NOT EXISTS rule_definition_inputs (serverUrl TEXT NOT NULL, ownerKey TEXT NOT NULL, ledgerId TEXT NOT NULL, slot TEXT NOT NULL, originalKey TEXT NOT NULL, inputJson TEXT NOT NULL, PRIMARY KEY(serverUrl, ownerKey, ledgerId, slot))")
            }
        }

        internal val Migration26To27 = object : Migration(26, 27) {
            override fun migrate(db: SupportSQLiteDatabase) {
                db.execSQL("CREATE TABLE IF NOT EXISTS saved_query_inputs (serverUrl TEXT NOT NULL, ownerKey TEXT NOT NULL, ledgerId TEXT NOT NULL, slot TEXT NOT NULL, inputJson TEXT NOT NULL, PRIMARY KEY(serverUrl, ownerKey, ledgerId, slot))")
            }
        }

        internal val Migration27To28 = object : Migration(27, 28) {
            override fun migrate(db: SupportSQLiteDatabase) {
                db.execSQL("ALTER TABLE repayment_review_inputs ADD COLUMN paymentDate TEXT")
                db.execSQL("ALTER TABLE repayment_review_inputs ADD COLUMN calendarRevision INTEGER")
            }
        }

        internal val Migration28To29 = object : Migration(28, 29) {
            override fun migrate(db: SupportSQLiteDatabase) {
                db.execSQL("CREATE TABLE IF NOT EXISTS funds_inputs (serverUrl TEXT NOT NULL, ownerKey TEXT NOT NULL, ledgerId TEXT NOT NULL, originalKey TEXT NOT NULL, inputJson TEXT NOT NULL, commandJson TEXT, PRIMARY KEY(serverUrl, ownerKey, ledgerId))")
            }
        }

        internal val Migration29To30 = object : Migration(29, 30) {
            override fun migrate(db: SupportSQLiteDatabase) {
                db.execSQL("ALTER TABLE expenses ADD COLUMN duplicateDecisionPublicId TEXT")
            }
        }

        internal val Migration30To31 = object : Migration(30, 31) {
            override fun migrate(db: SupportSQLiteDatabase) {
                db.execSQL("ALTER TABLE repayment_review_inputs ADD COLUMN targetChoiceExplicit INTEGER NOT NULL DEFAULT 0")
            }
        }

        fun getDatabase(context: Context): AppDatabase {
            return instance ?: synchronized(this) {
                instance ?: Room.databaseBuilder(
                    context.applicationContext,
                    AppDatabase::class.java,
                    "ticketbox.db",
                )
                    .addMigrations(
                        Migration1To2,
                        Migration2To3,
                        Migration3To4,
                        Migration4To5,
                        Migration5To6,
                        Migration6To7,
                        Migration7To8,
                        Migration8To9,
                        Migration9To10,
                        Migration10To11,
                        Migration11To12,
                        Migration12To13,
                        Migration13To14,
                        Migration14To15,
                        Migration15To16,
                        Migration16To17,
                        Migration17To18,
                        Migration18To19,
                        Migration19To20,
                        Migration20To21,
                        Migration21To22,
                        Migration22To23,
                        Migration23To24,
                        Migration24To25,
                        Migration25To26,
                        Migration26To27,
                        Migration27To28,
                        Migration28To29,
                        Migration29To30,
                        Migration30To31,
                        Migration31To32,
                        Migration32To33,
                        Migration33To34,
                    )
                    .build()
                    .also { instance = it }
            }
        }
    }
}
