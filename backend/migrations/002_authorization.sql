-- Supplier measurement-authorization withdrawals and the batch lineage of runs.
CREATE TABLE lot_withdrawals (
    id uuid PRIMARY KEY,
    supplier text,
    lot text NOT NULL,
    reason text NOT NULL CHECK (char_length(reason) BETWEEN 1 AND 600),
    withdrawn_by uuid NOT NULL REFERENCES users(id),
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (lot)
);

-- Which board lots each finished run actually fit or accepted against.  This
-- survives the purge of withdrawn raw rows / per-sample predictions and is the
-- index used to stop issuance of every model touched by a withdrawn batch.
CREATE TABLE run_batch_usage (
    run_id uuid NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
    lot text NOT NULL,
    supplier text,
    role text NOT NULL CHECK (role IN ('fit', 'holdout')),
    coupon_count integer NOT NULL CHECK (coupon_count > 0),
    PRIMARY KEY (run_id, lot)
);

CREATE INDEX run_batch_usage_lot ON run_batch_usage (lot);

-- Remediation lineage: {"baseline_run_id": <original version compared against>,
-- "parent_run_id": <run the retrain was requested from>,
-- "withdrawal_ids": [...], "inherited_holdout_lots": [...]}.
ALTER TABLE runs ADD COLUMN IF NOT EXISTS lineage jsonb;
