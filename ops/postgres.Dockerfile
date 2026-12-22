FROM postgres:16
COPY --chmod=0555 ops/init-postgres.sh /docker-entrypoint-initdb.d/20-portal-role.sh
