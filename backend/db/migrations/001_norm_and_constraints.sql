-- Repeatable migration: normalized vendor/bill_number columns & unique duplicate index.
-- Safe to run on both fresh and existing databases.

ALTER TABLE bills
    ADD COLUMN IF NOT EXISTS vendor_norm TEXT GENERATED ALWAYS AS (
        lower(regexp_replace(trim(coalesce(vendor, '')), '\s+', ' ', 'g'))
    ) STORED;

ALTER TABLE bills
    ADD COLUMN IF NOT EXISTS bill_number_norm TEXT GENERATED ALWAYS AS (
        lower(regexp_replace(coalesce(bill_number, ''), '[^a-zA-Z0-9]', '', 'g'))
    ) STORED;

CREATE UNIQUE INDEX IF NOT EXISTS idx_bills_no_duplicate_norm
    ON bills (vendor_norm, bill_number_norm, bill_date, amount)
    WHERE vendor IS NOT NULL AND bill_number IS NOT NULL AND bill_date IS NOT NULL AND amount IS NOT NULL;
