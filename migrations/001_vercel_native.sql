CREATE TABLE accessproof.sessions (
    session_id text PRIMARY KEY CHECK (length(session_id) = 64),
    expires_at timestamptz NOT NULL
);
CREATE INDEX sessions_expiry ON accessproof.sessions (expires_at);

CREATE TABLE accessproof.quotas (
    kind text NOT NULL CHECK (kind IN ('session', 'post', 'run', 'model')),
    bucket timestamptz NOT NULL,
    principal text NOT NULL,
    attempts integer NOT NULL CHECK (attempts > 0),
    PRIMARY KEY (kind, bucket, principal)
);
CREATE INDEX quotas_expiry ON accessproof.quotas (bucket);

CREATE TABLE accessproof.investigation_lease (
    singleton boolean PRIMARY KEY CHECK (singleton),
    token uuid NOT NULL,
    session_id text NOT NULL REFERENCES accessproof.sessions (session_id) ON DELETE CASCADE,
    expires_at timestamptz NOT NULL,
    model_attempts smallint NOT NULL CHECK (model_attempts BETWEEN 0 AND 10)
);

CREATE TABLE accessproof.runs (
    run_id uuid PRIMARY KEY,
    session_id text NOT NULL REFERENCES accessproof.sessions (session_id) ON DELETE CASCADE,
    digest text NOT NULL CHECK (length(digest) = 64),
    evidence text NOT NULL CHECK (octet_length(evidence) <= 524288),
    expires_at timestamptz NOT NULL DEFAULT (now() + interval '72 hours'),
    UNIQUE (run_id, session_id, digest)
);
CREATE INDEX runs_expiry ON accessproof.runs (expires_at);
CREATE INDEX runs_session ON accessproof.runs (session_id);

CREATE TABLE accessproof.annotations (
    review_id uuid PRIMARY KEY,
    run_id uuid NOT NULL,
    session_id text NOT NULL,
    digest text NOT NULL,
    annotation text NOT NULL CHECK (octet_length(annotation) <= 32768),
    FOREIGN KEY (run_id, session_id, digest)
        REFERENCES accessproof.runs (run_id, session_id, digest) ON DELETE CASCADE
);
CREATE INDEX annotations_run ON accessproof.annotations (run_id);
