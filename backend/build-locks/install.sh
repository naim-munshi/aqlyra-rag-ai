#!/bin/sh
# Only add the packages and exact versions reviewed for this stage.
set -eu
lock="/locks/$1.apk.lock"
snapshot() {
    awk '/^P:/{name=substr($0,3)} /^V:/{print name "=" substr($0,3)}' /lib/apk/db/installed
}
snapshot > /tmp/before.lock
set --
while IFS= read -r pin; do
    case "$pin" in
        -*|*[!a-zA-Z0-9_+.=~-]*|'') exit 1 ;;
        ?*=?*) set -- "$@" "$pin" ;;
        *) exit 1 ;;
    esac
done < "$lock"
test "$#" -gt 0
apk add --no-cache "$@"
snapshot > /tmp/after.lock
awk -F= '
    FILENAME == ARGV[1] || FILENAME == ARGV[2] { expected[$1]=$2; next }
    { if (!($1 in expected) || expected[$1]!=$2) {print "Unexpected APK:",$0; bad=1}
      delete expected[$1] }
    END { for (p in expected) {print "Missing APK:",p; bad=1} exit bad }
' /tmp/before.lock "$lock" /tmp/after.lock
rm /tmp/before.lock /tmp/after.lock
