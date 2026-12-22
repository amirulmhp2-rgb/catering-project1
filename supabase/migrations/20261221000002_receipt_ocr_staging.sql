ALTER TABLE transactions
  ADD COLUMN IF NOT EXISTS ocr_source_transaction_id UUID,
  ADD COLUMN IF NOT EXISTS ocr_receipt_index INTEGER;

DO $$
BEGIN
  IF NOT EXISTS (
    SELECT 1
    FROM pg_constraint
    WHERE conname = 'transactions_ocr_source_receipt_unique'
  ) THEN
    ALTER TABLE transactions
      ADD CONSTRAINT transactions_ocr_source_receipt_unique
      UNIQUE (ocr_source_transaction_id, ocr_receipt_index);
  END IF;
END $$;

CREATE TABLE IF NOT EXISTS receipt_ocr_staging (
  source_transaction_id UUID PRIMARY KEY REFERENCES transactions(id) ON DELETE CASCADE,
  tenant_id UUID NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
  batch_id UUID,
  image_sha256 TEXT NOT NULL,
  raw_response JSONB,
  normalized_response JSONB,
  status TEXT NOT NULL DEFAULT 'received'
    CHECK (status IN ('received', 'processing', 'parse_anomaly', 'validated', 'processed', 'failed')),
  raw_item_count INTEGER NOT NULL DEFAULT 0,
  normalized_item_count INTEGER NOT NULL DEFAULT 0,
  duplicate_item_count INTEGER NOT NULL DEFAULT 0,
  anomaly_detail TEXT,
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

ALTER TABLE receipt_ocr_staging ENABLE ROW LEVEL SECURITY;

CREATE OR REPLACE FUNCTION claim_receipt_ocr_job(
  p_source_transaction_id UUID,
  p_tenant_id UUID,
  p_batch_id UUID,
  p_image_sha256 TEXT
)
RETURNS BOOLEAN
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = public
AS $$
DECLARE
  claimed_rows INTEGER;
BEGIN
  INSERT INTO receipt_ocr_staging (
    source_transaction_id,
    tenant_id,
    batch_id,
    image_sha256,
    status
  )
  VALUES (
    p_source_transaction_id,
    p_tenant_id,
    p_batch_id,
    p_image_sha256,
    'received'
  )
  ON CONFLICT (source_transaction_id) DO NOTHING;

  UPDATE receipt_ocr_staging
  SET status = 'processing',
      batch_id = p_batch_id,
      image_sha256 = p_image_sha256,
      anomaly_detail = NULL,
      updated_at = NOW()
  WHERE source_transaction_id = p_source_transaction_id
    AND (
      status IN ('received', 'failed')
      OR (status IN ('processing', 'validated') AND updated_at < NOW() - INTERVAL '10 minutes')
    );

  GET DIAGNOSTICS claimed_rows = ROW_COUNT;
  RETURN claimed_rows = 1;
END;
$$;

REVOKE ALL ON FUNCTION claim_receipt_ocr_job(UUID, UUID, UUID, TEXT) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION claim_receipt_ocr_job(UUID, UUID, UUID, TEXT) TO service_role;
