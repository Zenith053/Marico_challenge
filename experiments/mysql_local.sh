#!/usr/bin/env bash
# Runs a MySQL server for the project under your own user: no sudo, and its data stays outside
# the project. The first time, it makes the `marico` database and user, and writes
# MARICO_DATABASE to .env, so that the call page and the sales brain use MySQL.
#
#   experiments/mysql_local.sh        start it (again)
#   experiments/mysql_local.sh stop   stop it
#
# Without MARICO_DATABASE in .env, everything uses the SQLite file marico.db, as before.
set -euo pipefail

HOME_DIR=${MARICO_MYSQL_DIR:-/var/tmp/marico-mysql}
PORT=${MARICO_MYSQL_PORT:-3307}
SOCKET=$HOME_DIR/mysql.sock
PROJECT=$(cd "$(dirname "$0")/.." && pwd)
MYSQLD=$(command -v mysqld || echo /usr/libexec/mysqld)

if [[ ${1:-} == stop ]]; then
    mysqladmin --socket="$SOCKET" -u root shutdown && echo "MySQL stopped"
    exit
fi

if [[ ! -d $HOME_DIR/data ]]; then
    mkdir -p "$HOME_DIR"
    # Only reachable from this computer (socket and 127.0.0.1), so root has no password.
    "$MYSQLD" --no-defaults --initialize-insecure --datadir="$HOME_DIR/data" --log-error="$HOME_DIR/error.log"
    NEW=1
fi

if ! mysqladmin --socket="$SOCKET" -u root ping >/dev/null 2>&1; then
    "$MYSQLD" --no-defaults --daemonize --datadir="$HOME_DIR/data" --socket="$SOCKET" --port="$PORT" \
        --bind-address=127.0.0.1 --mysqlx=OFF --pid-file="$HOME_DIR/mysqld.pid" --log-error="$HOME_DIR/error.log" \
        --innodb-buffer-pool-size=1G --max-connections=500
fi

if [[ ${NEW:-} ]]; then
    PASSWORD=$(head -c 18 /dev/urandom | base64 | tr -dc 'A-Za-z0-9')
    mysql --socket="$SOCKET" -u root <<SQL
CREATE DATABASE IF NOT EXISTS marico CHARACTER SET utf8mb4 COLLATE utf8mb4_bin;
CREATE USER IF NOT EXISTS 'marico'@'127.0.0.1' IDENTIFIED BY '$PASSWORD';
GRANT ALL ON marico.* TO 'marico'@'127.0.0.1';
-- For MARICO_TEST_MYSQL=1 pytest, which empties it before each test.
CREATE DATABASE IF NOT EXISTS marico_test CHARACTER SET utf8mb4 COLLATE utf8mb4_bin;
GRANT ALL ON marico_test.* TO 'marico'@'127.0.0.1';
SQL
    sed -i '/^MARICO_DATABASE=/d' "$PROJECT/.env" 2>/dev/null || true
    [[ -s $PROJECT/.env && $(tail -c1 "$PROJECT/.env") ]] && echo >> "$PROJECT/.env"  # end the last line first
    echo "MARICO_DATABASE=mysql://marico:$PASSWORD@127.0.0.1:$PORT/marico" >> "$PROJECT/.env"
    echo "Made the marico database and user, and put MARICO_DATABASE in .env"
fi
echo "MySQL is running on 127.0.0.1:$PORT (data in $HOME_DIR)"
