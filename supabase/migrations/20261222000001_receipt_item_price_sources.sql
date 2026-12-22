ALTER TABLE transaction_items
  ADD COLUMN IF NOT EXISTS raw_ocr_unit_price DECIMAL(15,2),
  ADD COLUMN IF NOT EXISTS derived_unit_price DECIMAL(15,2),
  ADD COLUMN IF NOT EXISTS price_source TEXT NOT NULL DEFAULT 'none';

DO $$
BEGIN
  IF NOT EXISTS (
    SELECT 1
    FROM pg_constraint
    WHERE conname = 'transaction_items_price_source_check'
  ) THEN
    ALTER TABLE transaction_items
      ADD CONSTRAINT transaction_items_price_source_check
      CHECK (price_source IN ('ocr_explicit', 'derived_from_subtotal', 'user_override', 'none'));
  END IF;
END $$;

UPDATE transaction_items
SET raw_ocr_unit_price = COALESCE(raw_ocr_unit_price, price),
    price_source = CASE
      WHEN price_is_explicit IS TRUE THEN 'ocr_explicit'
      WHEN price IS NOT NULL AND price > 0 AND subtotal IS NOT NULL AND subtotal > 0 THEN 'derived_from_subtotal'
      ELSE 'none'
    END,
    derived_unit_price = CASE
      WHEN price_is_explicit IS NOT TRUE AND price IS NOT NULL AND price > 0 THEN price
      ELSE derived_unit_price
    END
WHERE price_source = 'none';
