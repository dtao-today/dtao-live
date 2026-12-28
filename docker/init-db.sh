#!/bin/bash
# runs once, when the database is made: the three roles and the empty database. The tables are made by the bootstrap
set -euo pipefail
sql() { psql -v ON_ERROR_STOP=1 -U postgres -q "$@"; }
sql < /roles.sql
sql -c "CREATE DATABASE dtao OWNER dtao_migrate"
sql -d dtao -c "ALTER SCHEMA public OWNER TO dtao_migrate"
sql -c "REVOKE ALL ON DATABASE dtao FROM PUBLIC" -c "GRANT CONNECT, TEMPORARY ON DATABASE dtao TO dtao_migrate, dtao_writer, dtao_read"
