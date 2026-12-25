# Data Model, Indexing & Partitioning (`docs/data-model.md`)

## 1. Why PostgreSQL 16 + `pgvector`
- **Cross-claim SQL & Integrity:** Daily meal caps (`SUM() OVER (PARTITION BY employee_id, bill_date)`) and duplicate-bill prevention (`UNIQUE` partial index on `(vendor, bill_number, bill_date, amount)`) are enforced natively in the database.
- **Unified Store:** Relational tables (`claims`, `bills`, `decisions`), raw extracted `JSONB` (`idx_bills_raw_gin`), full-text search (`tsvector` + GIN), and vector search (`pgvector` HNSW) reside in one ACID engine.

## 2. Core Tables (`backend/db/schema.sql`)
- `policy_versions` & `policy_rules`: Versioned numbered rules with `one_active_policy` partial unique index (`WHERE is_active`), `embedding vector(768)`, and generated `tsvector`.
- `claims` & `bills`: Claim metadata + extracted bill fields, `CHECK (amount >= 0)`, `CHECK (travel_end >= travel_start)`, `raw_extracted JSONB`, generated normalized columns `vendor_norm` and `bill_number_norm` (`backend/db/migrations/001_norm_and_constraints.sql`), and `idx_bills_no_duplicate` / `idx_bills_no_duplicate_norm`.
- Concurrency & cap accuracy: `evaluate_with_day_lock` runs LLM evaluation *outside* any database lock, then acquires `pg_advisory_xact_lock(hashtextextended(employee_id || '|' || bill_date, 0))` only for the millisecond duplicate/meal-cap re-check and ACID insert, and the daily meal cap SQL excludes previously rejected claims.
- `decisions` & `audit_logs`: Written together in a single ACID transaction via `save_claim_and_decision()`.
- `claims_history`: 50,000-row table of past claims (2025-01-01 to 2026-08-23). It is read by `compute_sql_flags` for historical duplicate and daily-meal checks, and used for index benchmarking.

## 3. Index Rationale (`backend/db/indexes.sql`)
1. `idx_hist_emp_date ON claims_history (employee_id, bill_date)`: Supports employee date-range lookups and daily meal-cap window queries.
2. `idx_hist_dup ON claims_history (vendor, bill_number, bill_date, amount)`: Supports historical duplicate-bill checks.
3. `idx_rules_hnsw` & `idx_rules_gin`: Hybrid semantic + keyword retrieval on active policy rules.
4. `idx_bills_raw_gin`: Fast querying over raw extracted JSONB payloads.

### Query-Plan Verification (`EXPLAIN ANALYZE`, 50,000-row `claims_history`)
Measured on `pgvector/pgvector:pg16` after `python -m scripts.load_db` and `ANALYZE claims_history`
(warm cache, `EXPLAIN (ANALYZE, BUFFERS, COSTS OFF, TIMING OFF)`). "Before" = both `idx_hist_*` indexes dropped;
"after" = recreated from `backend/db/indexes.sql`. Each query mirrors a real lookup in `backend/db/queries.py`.

| Query | Used by | Before | After |
|---|---|---|---|
| Q1 employee date-range sum | employee/date window scans | Seq Scan, 600 buffers, **2.082 ms** | Bitmap Index Scan `idx_hist_emp_date`, 41 buffers, **0.101 ms** |
| Q2 duplicate-bill lookup | `compute_sql_flags` duplicate check | Seq Scan, 275 buffers, **1.268 ms** | Index Scan `idx_hist_dup`, 4 buffers, **0.029 ms** |
| Q3 daily meal total (history branch) | `compute_sql_flags` meal cap | Seq Scan, 600 buffers, **2.682 ms** | Index Scan `idx_hist_emp_date`, 2 buffers, **0.014 ms** |

Both history indexes are used by real queries, so both are kept. `idx_hist_emp_date` serves Q1 and Q3;
`idx_hist_dup` serves Q2. Absolute times are small at 50k rows; the buffer counts show the scan-to-index
change that matters at 50M rows.

<details><summary>Plans before indexes</summary>

```text
=== Q1: employee date-range
                                                             QUERY PLAN                                                             
------------------------------------------------------------------------------------------------------------------------------------
 GroupAggregate (actual rows=34 loops=1)
   Group Key: bill_date
   Buffers: shared hit=600
   ->  Sort (actual rows=42 loops=1)
         Sort Key: bill_date
         Sort Method: quicksort  Memory: 26kB
         Buffers: shared hit=600
         ->  Seq Scan on claims_history (actual rows=42 loops=1)
               Filter: ((bill_date >= '2026-01-01'::date) AND (bill_date <= '2026-03-31'::date) AND (employee_id = 'EMP007'::text))
               Rows Removed by Filter: 49958
               Buffers: shared hit=600
 Planning:
   Buffers: shared hit=12 read=3
 Planning Time: 0.101 ms
 Execution Time: 2.082 ms
(15 rows)

=== Q2: duplicate lookup
                                                                      QUERY PLAN                                                                      
------------------------------------------------------------------------------------------------------------------------------------------------------
 Limit (actual rows=1 loops=1)
   Buffers: shared hit=275
   ->  Seq Scan on claims_history (actual rows=1 loops=1)
         Filter: ((vendor = 'Spice Garden'::text) AND (bill_number = 'HIST-025000'::text) AND (bill_date = '2025-02-07'::date) AND (amount = 802.59))
         Rows Removed by Filter: 24999
         Buffers: shared hit=275
 Planning:
   Buffers: shared hit=6
 Planning Time: 0.031 ms
 Execution Time: 1.268 ms
(10 rows)

=== Q3: daily meal total (history branch of compute_sql_flags)
                                                        QUERY PLAN                                                         
---------------------------------------------------------------------------------------------------------------------------
 Aggregate (actual rows=1 loops=1)
   Buffers: shared hit=600
   ->  WindowAgg (actual rows=0 loops=1)
         Buffers: shared hit=600
         ->  Seq Scan on claims_history (actual rows=0 loops=1)
               Filter: ((category = 'meal'::text) AND (employee_id = 'EMP007'::text) AND (bill_date = '2025-06-15'::date))
               Rows Removed by Filter: 50000
               Buffers: shared hit=600
 Planning:
   Buffers: shared hit=3
 Planning Time: 0.046 ms
 Execution Time: 2.682 ms
(12 rows)
```
</details>

<details><summary>Plans after indexes</summary>

```text
=== Q1: employee date-range
                                                                  QUERY PLAN                                                                  
----------------------------------------------------------------------------------------------------------------------------------------------
 GroupAggregate (actual rows=34 loops=1)
   Group Key: bill_date
   Buffers: shared hit=39 read=2
   ->  Sort (actual rows=42 loops=1)
         Sort Key: bill_date
         Sort Method: quicksort  Memory: 26kB
         Buffers: shared hit=39 read=2
         ->  Bitmap Heap Scan on claims_history (actual rows=42 loops=1)
               Recheck Cond: ((employee_id = 'EMP007'::text) AND (bill_date >= '2026-01-01'::date) AND (bill_date <= '2026-03-31'::date))
               Heap Blocks: exact=39
               Buffers: shared hit=39 read=2
               ->  Bitmap Index Scan on idx_hist_emp_date (actual rows=42 loops=1)
                     Index Cond: ((employee_id = 'EMP007'::text) AND (bill_date >= '2026-01-01'::date) AND (bill_date <= '2026-03-31'::date))
                     Buffers: shared read=2
 Planning:
   Buffers: shared hit=15
 Planning Time: 0.070 ms
 Execution Time: 0.101 ms
(18 rows)

=== Q2: duplicate lookup
                                                                        QUERY PLAN                                                                        
----------------------------------------------------------------------------------------------------------------------------------------------------------
 Limit (actual rows=1 loops=1)
   Buffers: shared hit=1 read=3
   ->  Index Scan using idx_hist_dup on claims_history (actual rows=1 loops=1)
         Index Cond: ((vendor = 'Spice Garden'::text) AND (bill_number = 'HIST-025000'::text) AND (bill_date = '2025-02-07'::date) AND (amount = 802.59))
         Buffers: shared hit=1 read=3
 Planning:
   Buffers: shared hit=6
 Planning Time: 0.046 ms
 Execution Time: 0.029 ms
(9 rows)

=== Q3: daily meal total (history branch of compute_sql_flags)
                                           QUERY PLAN                                            
-------------------------------------------------------------------------------------------------
 Aggregate (actual rows=1 loops=1)
   Buffers: shared hit=2
   ->  WindowAgg (actual rows=0 loops=1)
         Buffers: shared hit=2
         ->  Index Scan using idx_hist_emp_date on claims_history (actual rows=0 loops=1)
               Index Cond: ((employee_id = 'EMP007'::text) AND (bill_date = '2025-06-15'::date))
               Filter: (category = 'meal'::text)
               Buffers: shared hit=2
 Planning:
   Buffers: shared hit=3
 Planning Time: 0.059 ms
 Execution Time: 0.014 ms
(12 rows)
```
</details>

Reproduce: `python -m scripts.load_db`, then run the three queries above with `EXPLAIN (ANALYZE, BUFFERS)` in `psql`.

> `policy_rules.embedding` is left `NULL` by `load_db`; P2's policy embedder fills it before vector search is used.
> `idx_rules_hnsw` / `idx_rules_gin` are retrieval indexes owned in practice by P2's queries, so they are not benchmarked here.

## 4. Partitioning Design (50M-Row Scale — `backend/db/partition_demo.sql`)
- **Strategy:** Declarative `RANGE` partitioning on `claims_history_partitioned (bill_date)` by month.
- **Speeds up:** Date-bounded history scans and fiscal archival (`DROP`/`DETACH PARTITION`).
- **Trade-off:** Queries without a `bill_date` predicate scan all partitions.

## 5. Kickoff Changes (Rules & Data Layer)
- **Organiser kickoff policy rules (`data/policy.md`):** Rules `R08` (alcohol/tobacco prohibition), `R09` (GSTIN required above ₹500 for non-cab bills), and `R10` (valid business `trip_purpose`) were added on top of the base `R01`–`R07` rules and exercised in `scripts/generate_data.py` (`RARE_RULE_KINDS`).
- **Kickoff data-layer change:** Added normalized duplicate-detection columns (`vendor_norm`, `bill_number_norm` + `idx_bills_no_duplicate_norm` in `backend/db/migrations/001_norm_and_constraints.sql`), excluded rejected claims from daily meal-cap `SUM() OVER` totals, and added two-phase `pg_advisory_xact_lock` serialization in `backend/db/queries.py`.
