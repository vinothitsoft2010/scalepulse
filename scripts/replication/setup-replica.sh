#!/bin/sh
set -eu

export PGPASSWORD="$SCALEPULSE_REPLICATION_POSTGRES_PASSWORD"

psql -h postgres-primary -U "$POSTGRES_USER" -d "$POSTGRES_DB" \
    --set=replication_password="$SCALEPULSE_REPLICATION_USER_PASSWORD" \
    --set=ON_ERROR_STOP=1 <<'SQL'
SELECT format(
    'CREATE ROLE scalepulse_replicator WITH LOGIN REPLICATION PASSWORD %L',
    :'replication_password'
)
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'scalepulse_replicator')
\gexec

CREATE TABLE IF NOT EXISTS public.replication_probe (
    id uuid PRIMARY KEY,
    payload text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now()
);

GRANT SELECT ON public.replication_probe TO scalepulse_replicator;

SELECT 'CREATE PUBLICATION scalepulse_replication FOR TABLE public.replication_probe'
WHERE NOT EXISTS (
    SELECT 1 FROM pg_publication WHERE pubname = 'scalepulse_replication'
)
\gexec
SQL

psql -h postgres-replica -U "$POSTGRES_USER" -d "$POSTGRES_DB" -v ON_ERROR_STOP=1 \
    -c "CREATE TABLE IF NOT EXISTS public.replication_probe (id uuid PRIMARY KEY, payload text NOT NULL, created_at timestamptz NOT NULL DEFAULT now())"

subscription_exists=$(psql -h postgres-replica -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Atc \
    "SELECT 1 FROM pg_subscription WHERE subname = 'scalepulse_replication_subscription'")
if [ "$subscription_exists" = "1" ]; then
    exit 0
fi

psql -h postgres-replica -U "$POSTGRES_USER" -d "$POSTGRES_DB" \
    --set=replication_db="$POSTGRES_DB" \
    --set=replication_password="$SCALEPULSE_REPLICATION_USER_PASSWORD" \
    --set=ON_ERROR_STOP=1 <<'SQL'
SELECT format(
    'CREATE SUBSCRIPTION scalepulse_replication_subscription CONNECTION %L '
    'PUBLICATION scalepulse_replication WITH (copy_data = true, create_slot = true)',
    format(
        'host=postgres-primary port=5432 dbname=%s user=scalepulse_replicator password=%s',
        :'replication_db',
        :'replication_password'
    )
)
\gexec
SQL
