#!/bin/sh
# Startet als root, macht /app/data und /app/logs für PUID:PGID beschreibbar und wechselt dann
# zu diesem Benutzer. Klappt das nicht (z. B. Dateisystem ohne chown-Unterstützung), läuft die App
# als root weiter, damit die gemounteten Host-Ordner auf jeden Fall beschreibbar sind.
set -e

PUID="${PUID:-1000}"
PGID="${PGID:-1000}"

if [ "$(id -u)" = "0" ]; then
    mkdir -p "$DATA_DIR" "$LOG_DIR"
    if [ "$PUID" = "0" ]; then
        exec "$@"
    fi
    if chown -R "$PUID:$PGID" "$DATA_DIR" "$LOG_DIR" 2>/dev/null \
        && setpriv --reuid="$PUID" --regid="$PGID" --clear-groups sh -c 'touch "$DATA_DIR/.write-test" "$LOG_DIR/.write-test" && rm -f "$DATA_DIR/.write-test" "$LOG_DIR/.write-test"'; then
        exec setpriv --reuid="$PUID" --regid="$PGID" --clear-groups "$@"
    fi
    echo "WARNUNG: $DATA_DIR/$LOG_DIR nicht für $PUID:$PGID beschreibbar – SpoolDesk läuft als root." >&2
fi
exec "$@"
