-- Standalone rehearsal schema. Run only through isolated_pg.py.
BEGIN;
SET LOCAL search_path = pg_catalog;
DO $$
BEGIN
    IF current_database() <> 'history_fixture' OR current_setting('cluster_name') <> 'synthetic_history'
       OR inet_server_addr() IS NOT NULL OR current_setting('listen_addresses') <> '' THEN
        RAISE EXCEPTION 'isolated fixture required';
    END IF;
END $$;

CREATE SCHEMA history;
CREATE ROLE history_reader NOLOGIN;
REVOKE ALL ON SCHEMA history FROM PUBLIC;
CREATE DOMAIN history.fingerprint AS text CHECK (VALUE ~ '^[a-f0-9]{64}$' AND VALUE <> repeat('0',64));
CREATE DOMAIN history.units AS numeric CHECK (VALUE >= 0 AND VALUE < 1e20 AND scale(VALUE)=0);

CREATE TABLE history.batch (
    seal history.fingerprint PRIMARY KEY,
    projection_hash history.fingerprint NOT NULL,
    begin_at timestamptz NOT NULL,
    end_at timestamptz NOT NULL,
    snapshot history.fingerprint,
    withdrawn boolean NOT NULL DEFAULT false,
    CHECK (begin_at < end_at)
);
CREATE TABLE history.coverage (
    seal history.fingerprint REFERENCES history.batch,
    source text CHECK (source IN ('legacy','lite')),
    revision text NOT NULL,
    source_digest history.fingerprint NOT NULL,
    begin_at timestamptz NOT NULL,
    end_at timestamptz NOT NULL,
    inventory jsonb NOT NULL,
    PRIMARY KEY (seal,source),
    CHECK (begin_at < end_at),
    CHECK ((source='legacy' AND revision='2.30.2')
        OR (source='lite' AND revision ~ '^[a-f0-9]{40}$'))
);
CREATE TABLE history.day_proof (
    seal history.fingerprint REFERENCES history.batch,
    origin text CHECK (origin IN ('legacy','lite','canonical')),
    day date,
    expected_usage jsonb NOT NULL,
    expected_payments jsonb NOT NULL,
    PRIMARY KEY (seal,origin,day)
);
CREATE TABLE history.dimension (
    seal history.fingerprint,
    source text,
    kind text CHECK (kind IN ('subject','key_ref','account','group','channel')),
    old_id bigint CHECK (old_id > 0),
    ref history.fingerprint NOT NULL,
    subject_id bigint CHECK (subject_id > 0),
    PRIMARY KEY (seal,source,kind,old_id),
    UNIQUE (seal,source,kind,ref),
    FOREIGN KEY (seal,source) REFERENCES history.coverage,
    CHECK ((kind='key_ref')=(subject_id IS NOT NULL))
);
CREATE TABLE history.fact (
    seal history.fingerprint NOT NULL,
    source text,
    kind text CHECK (kind IN ('usage','payment')),
    old_id bigint CHECK (old_id > 0),
    at timestamptz NOT NULL,
    event_key history.fingerprint NOT NULL,
    subject_id bigint NOT NULL CHECK (subject_id > 0),
    key_ref_id bigint, account_id bigint, group_id bigint, channel_id bigint,
    model_ref history.fingerprint,
    input_tokens bigint CHECK (input_tokens >= 0),
    output_tokens bigint CHECK (output_tokens >= 0),
    cache_read_tokens bigint CHECK (cache_read_tokens >= 0),
    cache_creation_tokens bigint CHECK (cache_creation_tokens >= 0),
    total_cost_e10 history.units, actual_cost_e10 history.units,
    status text, currency text CHECK (currency IN ('USD','CNY')),
    amount_e2 history.units, pay_amount_e2 history.units,
    bonus_amount_e2 history.units, refund_amount_e2 history.units,
    PRIMARY KEY (source,kind,old_id),
    UNIQUE (source,kind,event_key),
    FOREIGN KEY (seal,source) REFERENCES history.coverage,
    CHECK (num_nonnulls(key_ref_id, account_id, group_id, channel_id, model_ref,
        input_tokens, output_tokens, cache_read_tokens, cache_creation_tokens,
        total_cost_e10, actual_cost_e10) = CASE WHEN kind='usage' THEN 11 ELSE 0 END),
    CHECK (num_nonnulls(status, currency, amount_e2, pay_amount_e2, bonus_amount_e2,
        refund_amount_e2) = CASE WHEN kind='payment' THEN 6 ELSE 0 END)
);
CREATE TABLE history.link (
    seal history.fingerprint NOT NULL REFERENCES history.batch,
    kind text CHECK (kind IN ('usage','payment')),
    event_key history.fingerprint,
    legacy_id bigint NOT NULL,
    lite_id bigint NOT NULL,
    PRIMARY KEY (kind,event_key),
    UNIQUE (kind,legacy_id), UNIQUE (kind,lite_id)
);

-- Both source facts survive. Only an explicitly reconciled pair has one display row.
CREATE VIEW history.source_facts AS
SELECT f.*, s.ref AS subject_ref, k.ref AS key_ref, a.ref AS account_ref,
       g.ref AS group_ref, c.ref AS channel_ref
FROM history.fact f
JOIN history.batch b ON b.seal=f.seal AND NOT b.withdrawn
JOIN history.dimension s ON (s.seal,s.source,s.kind,s.old_id)=(f.seal,f.source,'subject',f.subject_id)
LEFT JOIN history.dimension k ON (k.seal,k.source,k.kind,k.old_id,k.subject_id)
    =(f.seal,f.source,'key_ref',f.key_ref_id,f.subject_id)
LEFT JOIN history.dimension a ON (a.seal,a.source,a.kind,a.old_id)=(f.seal,f.source,'account',f.account_id)
LEFT JOIN history.dimension g ON (g.seal,g.source,g.kind,g.old_id)=(f.seal,f.source,'group',f.group_id)
LEFT JOIN history.dimension c ON (c.seal,c.source,c.kind,c.old_id)=(f.seal,f.source,'channel',f.channel_id);

CREATE VIEW history.events AS
SELECT f.*,
    CASE WHEN f.source='legacy' THEN f.old_id END AS legacy_id,
    CASE WHEN f.source='lite' THEN f.old_id ELSE l.lite_id END AS lite_id
FROM history.source_facts f
LEFT JOIN history.link l USING (seal,kind,event_key)
WHERE f.source='legacy' OR l.event_key IS NULL;

CREATE VIEW history.daily_usage AS
SELECT (at AT TIME ZONE 'UTC')::date AS day, model_ref, count(*) AS event_count,
       sum(input_tokens) AS input_tokens, sum(output_tokens) AS output_tokens,
       sum(cache_read_tokens) AS cache_read_tokens, sum(cache_creation_tokens) AS cache_creation_tokens,
       sum(total_cost_e10) AS total_cost_e10, sum(actual_cost_e10) AS actual_cost_e10
FROM history.events WHERE kind='usage' GROUP BY 1,2;
CREATE VIEW history.daily_payments AS
SELECT (at AT TIME ZONE 'UTC')::date AS day, currency, status, count(*) AS event_count,
       sum(amount_e2) AS amount_e2, sum(pay_amount_e2) AS pay_amount_e2,
       sum(bonus_amount_e2) AS bonus_amount_e2, sum(refund_amount_e2) AS refund_amount_e2
FROM history.events WHERE kind='payment' GROUP BY 1,2,3;
CREATE VIEW history.approved_days AS
SELECT d.* FROM history.day_proof d JOIN history.batch b USING (seal) WHERE NOT b.withdrawn;
CREATE VIEW history.references_by_source AS
SELECT d.* FROM history.dimension d JOIN history.batch b USING (seal) WHERE NOT b.withdrawn;

-- Digest every stored field, not just counts or daily totals. The active flag
-- and digest itself are control state and are excluded from their own input.
CREATE FUNCTION history.fingerprint_for(p text) RETURNS text
LANGUAGE sql STABLE SET search_path = pg_catalog SET timezone = 'UTC' AS $$
    SELECT encode(sha256(convert_to(jsonb_build_array(
        (SELECT jsonb_build_array(begin_at,end_at,projection_hash) FROM history.batch WHERE seal=p),
        (SELECT jsonb_agg(t ORDER BY source) FROM history.coverage t WHERE seal=p),
        (SELECT jsonb_agg(t ORDER BY origin,day) FROM history.day_proof t WHERE seal=p),
        (SELECT jsonb_agg(t ORDER BY source,kind,old_id) FROM history.dimension t WHERE seal=p),
        (SELECT jsonb_agg(t ORDER BY source,kind,old_id) FROM history.fact t WHERE seal=p),
        (SELECT jsonb_agg(t ORDER BY kind,event_key) FROM history.link t WHERE seal=p)
    )::text,'UTF8')),'hex')
$$;

CREATE FUNCTION history.verify_batch(p text) RETURNS void
LANGUAGE plpgsql SET search_path = pg_catalog AS $$
BEGIN
    IF NOT EXISTS (
        SELECT FROM history.batch b
        JOIN history.coverage a ON a.seal=b.seal AND a.source='legacy'
        JOIN history.coverage z ON z.seal=b.seal AND z.source='lite'
        WHERE b.seal=p AND a.begin_at=b.begin_at AND z.end_at=b.end_at
          AND a.begin_at <= z.begin_at AND z.begin_at <= a.end_at AND a.end_at <= z.end_at
    ) OR EXISTS (
        SELECT FROM history.coverage c WHERE c.seal=p AND NOT EXISTS
        (SELECT FROM history.fact f WHERE f.seal=p AND f.source=c.source)
    ) THEN RAISE EXCEPTION 'source or coverage gap'; END IF;

    IF EXISTS (
        SELECT FROM history.dimension d JOIN history.dimension prior
          ON prior.source=d.source AND prior.kind=d.kind AND prior.seal<>d.seal
        WHERE d.seal=p AND (d.old_id=prior.old_id OR d.ref=prior.ref)
          AND (d.old_id,d.ref,d.subject_id) IS DISTINCT FROM (prior.old_id,prior.ref,prior.subject_id)
    ) OR EXISTS (
        SELECT FROM history.dimension d WHERE d.seal=p AND d.kind='key_ref' AND NOT EXISTS
        (SELECT FROM history.dimension s WHERE s.seal=p AND s.source=d.source
         AND s.kind='subject' AND s.old_id=d.subject_id)
    ) OR EXISTS (
        SELECT FROM history.fact f JOIN history.coverage c USING(seal,source)
        LEFT JOIN history.source_facts m USING(seal,source,kind,old_id)
        WHERE f.seal=p AND (f.at<c.begin_at OR f.at>=c.end_at OR m.subject_ref IS NULL OR
          (f.kind='usage' AND num_nonnulls(m.key_ref,m.account_ref,m.group_ref,m.channel_ref)<>4))
    ) THEN RAISE EXCEPTION 'unmapped or reassigned reference'; END IF;

    IF EXISTS (
        SELECT FROM history.fact a JOIN history.fact z USING(kind,event_key)
        WHERE a.seal=p AND z.seal<>p
    ) OR EXISTS (
        WITH normalized AS (
            SELECT source,kind,event_key,old_id,
              to_jsonb(f) - ARRAY['source','old_id','subject_id','key_ref_id','account_id',
                                  'group_id','channel_id'] AS value
            FROM history.source_facts f WHERE seal=p
        ), pairs AS (
            SELECT a.kind,a.event_key,a.old_id AS legacy_id,z.old_id AS lite_id,a.value=z.value AS matches
            FROM normalized a JOIN normalized z USING(kind,event_key)
            WHERE a.source='legacy' AND z.source='lite'
        )
        SELECT FROM pairs t FULL JOIN (SELECT * FROM history.link WHERE seal=p) l
        USING(kind,event_key,legacy_id,lite_id) WHERE l.seal IS NULL OR t.matches IS NOT TRUE
    ) THEN RAISE EXCEPTION 'unverified or conflicting overlap'; END IF;
END $$;

-- Recalculate each UTC day, including explicit zero days. Keep currencies
-- separate and never fold cache counters into the input token total.
CREATE FUNCTION history.days_for(p text, origin text, t0 timestamptz, t1 timestamptz)
RETURNS jsonb LANGUAGE sql STABLE SET search_path = pg_catalog SET timezone = 'UTC' AS $$
    WITH rows AS (
        SELECT f.* FROM history.source_facts f WHERE f.seal=p AND
            (f.source=origin OR (origin='canonical' AND EXISTS (
                SELECT FROM history.events e WHERE (e.source,e.kind,e.old_id)=(f.source,f.kind,f.old_id))))
    ), calendar AS (
        SELECT t::date AS day FROM generate_series(
            date_trunc('day',t0), t1-interval '1 microsecond', interval '1 day') AS t
    ), amounts AS (
        SELECT at::date AS day, currency, jsonb_build_object(
            'count',count(*),'amount_e2',sum(amount_e2),'pay_amount_e2',sum(pay_amount_e2),
            'bonus_amount_e2',sum(bonus_amount_e2),'refund_amount_e2',sum(refund_amount_e2)
        ) AS bucket FROM rows WHERE kind='payment' GROUP BY 1,2
    )
    SELECT jsonb_agg(jsonb_build_object('day',day,'usage',
        (SELECT jsonb_build_object(
            'count',count(*),'input_tokens',coalesce(sum(input_tokens),0),
            'output_tokens',coalesce(sum(output_tokens),0),
            'cache_read_tokens',coalesce(sum(cache_read_tokens),0),
            'cache_creation_tokens',coalesce(sum(cache_creation_tokens),0),
            'total_cost_e10',coalesce(sum(total_cost_e10),0),
            'actual_cost_e10',coalesce(sum(actual_cost_e10),0))
         FROM rows WHERE kind='usage' AND at::date=calendar.day),
        'payment',coalesce((SELECT jsonb_object_agg(currency,bucket)
                            FROM amounts a WHERE a.day=calendar.day),'{}'::jsonb)
    ) ORDER BY day) FROM calendar
$$;

CREATE FUNCTION history.import_pair(p text, manifest jsonb, incoming jsonb) RETURNS text
LANGUAGE plpgsql SET search_path = pg_catalog SET timezone = 'UTC' AS $$
DECLARE
    item history.batch;
    t0 timestamptz := (manifest->>'start')::timestamptz;
    t1 timestamptz := (manifest->>'end')::timestamptz;
    checksum text := encode(sha256(convert_to(jsonb_build_array(manifest,incoming)::text,'UTF8')),'hex');
    spec jsonb;
    origin text;
    inventory jsonb;
BEGIN
    LOCK TABLE history.batch IN SHARE ROW EXCLUSIVE MODE;
    IF manifest->>'format' IS DISTINCT FROM 'dual-history-v1'
       OR manifest->>'classification' IS DISTINCT FROM 'synthetic'
       OR t1<=t0 OR t1-t0>interval '366 days' OR jsonb_array_length(incoming)>4096 THEN
        RAISE EXCEPTION 'expected bounded synthetic projection';
    END IF;
    SELECT * INTO item FROM history.batch WHERE seal=p;
    IF FOUND THEN
        IF item.withdrawn OR item.projection_hash<>checksum
           OR item.snapshot IS DISTINCT FROM history.fingerprint_for(p) THEN
            RAISE EXCEPTION 'retired or changed batch';
        END IF;
        RETURN 'unchanged';
    END IF;
    IF EXISTS (SELECT FROM history.batch WHERE NOT withdrawn)
       AND (SELECT max(end_at) FROM history.batch WHERE NOT withdrawn)<>t0 THEN
        RAISE EXCEPTION 'gap or overlap with existing history';
    END IF;
    INSERT INTO history.batch(seal, projection_hash, begin_at, end_at) VALUES (p,checksum,t0,t1);
    FOREACH origin IN ARRAY ARRAY['legacy','lite'] LOOP
        spec := manifest->'sources'->origin;
        INSERT INTO history.coverage VALUES (p,origin,spec->>'version',spec->>'sha256',
            (spec->>'start')::timestamptz,(spec->>'end')::timestamptz,spec->'inventory');
    END LOOP;
    INSERT INTO history.dimension
        SELECT (jsonb_populate_record(NULL::history.dimension, row || jsonb_build_object('seal',p))).*
        FROM jsonb_array_elements(incoming) AS q(row) WHERE row->>'kind' NOT IN ('usage','payment');
    INSERT INTO history.fact
        SELECT (jsonb_populate_record(NULL::history.fact, row || jsonb_build_object('seal',p))).*
        FROM jsonb_array_elements(incoming) AS q(row) WHERE row->>'kind' IN ('usage','payment');
    INSERT INTO history.link
        SELECT (jsonb_populate_record(NULL::history.link, row || jsonb_build_object('seal',p))).*
        FROM jsonb_array_elements(manifest->'links') AS q(row);
    PERFORM history.verify_batch(p);
    FOREACH origin IN ARRAY ARRAY['legacy','lite'] LOOP
        spec := manifest->'sources'->origin;
        SELECT jsonb_object_agg(label,(SELECT count(*) FROM history.dimension
            WHERE seal=p AND source=origin AND kind=label)) INTO inventory
        FROM unnest(ARRAY['subject','key_ref','account','group','channel']) AS label;
        IF inventory IS DISTINCT FROM spec->'inventory'
           OR history.days_for(p,origin,(spec->>'start')::timestamptz,
                               (spec->>'end')::timestamptz) IS DISTINCT FROM spec->'days' THEN
            RAISE EXCEPTION 'source reconciliation failed';
        END IF;
    END LOOP;
    IF history.days_for(p,'canonical',t0,t1) IS DISTINCT FROM manifest->'canonical_days' THEN
        RAISE EXCEPTION 'canonical reconciliation failed';
    END IF;
    FOREACH origin IN ARRAY ARRAY['legacy','lite','canonical'] LOOP
        INSERT INTO history.day_proof
        SELECT p,origin,(d->>'day')::date,d->'usage',d->'payment'
        FROM jsonb_array_elements(CASE WHEN origin='canonical' THEN manifest->'canonical_days'
              ELSE manifest->'sources'->origin->'days' END) AS d;
    END LOOP;
    UPDATE history.batch SET snapshot=history.fingerprint_for(p) WHERE seal=p;
    RETURN 'imported';
END $$;

-- A withdrawn batch stays sealed as a tombstone. No DELETE or reverse DDL.
CREATE FUNCTION history.withdraw(p text) RETURNS text
LANGUAGE plpgsql SET search_path = pg_catalog AS $$
DECLARE item history.batch;
BEGIN
    LOCK TABLE history.batch IN SHARE ROW EXCLUSIVE MODE;
    SELECT * INTO STRICT item FROM history.batch WHERE seal=p;
    IF item.snapshot IS DISTINCT FROM history.fingerprint_for(p) THEN
        RAISE EXCEPTION 'archive changed';
    END IF;
    IF item.withdrawn THEN RETURN 'already_withdrawn'; END IF;
    IF EXISTS (SELECT FROM history.batch WHERE NOT withdrawn AND begin_at>=item.end_at) THEN
        RAISE EXCEPTION 'later window present';
    END IF;
    UPDATE history.batch SET withdrawn=true WHERE seal=p;
    RETURN 'withdrawn';
END $$;

REVOKE ALL ON ALL FUNCTIONS IN SCHEMA history FROM PUBLIC;
GRANT USAGE ON SCHEMA history TO history_reader;
GRANT SELECT ON history.source_facts, history.events, history.daily_usage,
                history.daily_payments, history.approved_days, history.references_by_source
                TO history_reader;
COMMIT;
