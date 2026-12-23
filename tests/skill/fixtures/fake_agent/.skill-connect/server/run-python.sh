#!/bin/sh
if [ "$1" != "-m" ] || [ "$2" != "skill_connect.agent" ]; then
    echo "bad args: $*" >&2
    exit 2
fi
if [ "${PYTHONSAFEPATH:-}" != "1" ]; then
    echo "missing PYTHONSAFEPATH=1" >&2
    exit 3
fi
printf 'HELLO {"instance":"FAKE1234","code":"FAKE1234","label":"fake","pid":1,"ciw_pid":1,"workdir":".","log_code":true}\n'
while IFS= read -r line; do
    [ "$line" = "SHUTDOWN" ] && exit 0
done
