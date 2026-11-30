-- Reference-paddle corrections and the ordered handover ledger.
--
-- A batch is rooted at the base run whose judgment was published. A deformation
-- correction removes the reported paddle from the covariance reference and
-- re-fits cumulatively, producing a derived "refit" run. A refit only becomes
-- live through an approving review, and that switch is applied to the whole
-- batch in one transaction together with every affected order.

ALTER TABLE runs ADD COLUMN kind text NOT NULL DEFAULT 'base'
    CHECK (kind IN ('base','refit'));
ALTER TABLE runs ADD COLUMN basis_run_id uuid REFERENCES runs(id);
ALTER TABLE runs ADD COLUMN correction_generation integer;
ALTER TABLE runs ADD COLUMN excluded_ids jsonb NOT NULL DEFAULT '[]'::jsonb
    CHECK (jsonb_typeof(excluded_ids) = 'array');
ALTER TABLE runs ADD CONSTRAINT runs_refit_lineage CHECK (
    (kind = 'base' AND basis_run_id IS NULL AND correction_generation IS NULL)
    OR (kind = 'refit' AND basis_run_id IS NOT NULL AND correction_generation >= 1)
);
CREATE UNIQUE INDEX runs_refit_generation ON runs (basis_run_id, correction_generation)
    WHERE kind = 'refit';

CREATE TABLE handover_batches (
    run_id uuid PRIMARY KEY REFERENCES runs(id),
    state text NOT NULL DEFAULT 'open' CHECK (state IN ('open','suspended')),
    generation integer NOT NULL DEFAULT 0 CHECK (generation >= 0),
    published_generation integer NOT NULL DEFAULT 0 CHECK (published_generation >= 0),
    current_run_id uuid NOT NULL REFERENCES runs(id),
    previous_run_id uuid REFERENCES runs(id),
    previous_generation integer,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    CHECK (published_generation <= generation)
);

CREATE TABLE reference_corrections (
    id uuid PRIMARY KEY,
    batch_run_id uuid NOT NULL REFERENCES handover_batches(run_id),
    generation integer NOT NULL CHECK (generation >= 1),
    paddle_id text NOT NULL,
    reason text NOT NULL,
    run_id uuid NOT NULL REFERENCES runs(id),
    request_key text,
    actor_id uuid REFERENCES users(id),
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (batch_run_id, paddle_id)
);
CREATE INDEX reference_corrections_generation ON reference_corrections (batch_run_id, generation);
CREATE UNIQUE INDEX reference_corrections_key
    ON reference_corrections (batch_run_id, request_key)
    WHERE request_key IS NOT NULL;

CREATE TABLE handover_orders (
    id uuid PRIMARY KEY,
    seq bigint GENERATED ALWAYS AS IDENTITY UNIQUE,
    batch_run_id uuid NOT NULL REFERENCES handover_batches(run_id),
    paddle_id text NOT NULL,
    generation integer NOT NULL CHECK (generation >= 0),
    action text NOT NULL CHECK (action IN ('release','recheck')),
    state text NOT NULL DEFAULT 'issued'
        CHECK (state IN ('issued','signed','settled','withdrawn')),
    origin text NOT NULL CHECK (origin IN ('initial','refit','supplement')),
    supersedes_order_id uuid REFERENCES handover_orders(id),
    pending_action text CHECK (pending_action IN ('supplement_recheck','withdraw_recheck')),
    pending_run_id uuid REFERENCES runs(id),
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    CHECK ((pending_action IS NULL) = (pending_run_id IS NULL))
);
CREATE INDEX handover_orders_batch ON handover_orders (batch_run_id, seq);
CREATE INDEX handover_orders_paddle ON handover_orders (batch_run_id, paddle_id, seq DESC);
-- At most one live line per paddle, so racing postings can never double-dispatch.
CREATE UNIQUE INDEX handover_orders_active ON handover_orders (batch_run_id, paddle_id)
    WHERE state IN ('issued','signed');

CREATE TABLE handover_receipts (
    id uuid PRIMARY KEY,
    order_id uuid NOT NULL UNIQUE REFERENCES handover_orders(id),
    batch_run_id uuid NOT NULL REFERENCES handover_batches(run_id),
    paddle_id text NOT NULL,
    action text NOT NULL,
    idempotency_key text,
    actor_id uuid REFERENCES users(id),
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX handover_receipts_key
    ON handover_receipts (batch_run_id, idempotency_key)
    WHERE idempotency_key IS NOT NULL;

CREATE TABLE handover_ledger (
    seq bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    batch_run_id uuid NOT NULL REFERENCES handover_batches(run_id),
    kind text NOT NULL,
    paddle_id text,
    order_id uuid,
    run_id uuid,
    details jsonb NOT NULL DEFAULT '{}'::jsonb,
    actor_id uuid REFERENCES users(id),
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX handover_ledger_batch ON handover_ledger (batch_run_id, seq);
