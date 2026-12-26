#!/bin/sh
# Run after the fresh Compose startup in CI's disposable Linux source directory.
set -eu

uid=$(id -u)
gid=$(id -g)
test "$(docker compose exec -T web id -u)" = "$uid"
test "$(docker compose exec -T web id -g)" = "$gid"
docker compose exec -T web sh -ec '
    test "$SR_PERMISSIONS_FIXTURE" = preserved
    test -r config/storage.json
    test ! -w config/storage.json
    for directory in data state logs reports; do
        printf "fresh\n" > "$directory/permissions-test"
    done
'
for directory in data state logs reports; do
    test "$(stat -c '%u:%g' "$directory/permissions-test")" = "$uid:$gid"
done

docker compose restart web
docker compose up --wait --wait-timeout 180
for directory in data state logs reports; do
    test "$(cat "$directory/permissions-test")" = fresh
done

# Model files and directories created by the former UID 0 Compose default.
docker compose exec -T --user 0:0 web sh -ec '
    mkdir state/legacy
    printf "existing\n" > state/legacy/permissions-test
'
test "$(stat -c '%u:%g' state/legacy/permissions-test)" = 0:0
docker compose stop
sudo chown 0:0 data state logs reports

if docker compose up --wait --wait-timeout 180; then
    printf >&2 'Startup accepted root-owned mount directories.\n'
    exit 1
fi
docker compose logs web | grep -F 'Cannot access /app/data as UID:GID'
test "$(stat -c '%u:%g' data)" = 0:0

# Apply the documented transfer to these disposable app-only directories.
sudo find -P data state logs reports -xdev -uid 0 \
    \( -type f -o -type d \) -exec chown -h "$uid:$gid" {} +
docker compose up --wait --wait-timeout 180
docker compose exec -T web sh -ec '
    test "$(cat state/legacy/permissions-test)" = existing
    printf "upgraded\n" >> state/legacy/permissions-test
'
test "$(tail -n1 state/legacy/permissions-test)" = upgraded
test "$(stat -c '%u:%g' state/legacy/permissions-test)" = "$uid:$gid"
