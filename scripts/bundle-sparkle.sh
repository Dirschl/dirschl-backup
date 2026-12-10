#!/bin/bash
set -euo pipefail

vendor="$1"
version=2.10.1
asset="Sparkle-$version.tar.xz"
checksum=1a856d2a9edb8e628de88121d7be04cf0e2167f8641650b78fca00b14244cf27
destination="$vendor/Sparkle-$version"

mkdir -p "$vendor"
stage="$(/usr/bin/mktemp -d "$vendor/sparkle.XXXXXX")"
trap '/bin/rm -rf "$stage"' EXIT

if [[ ! -f "$vendor/$asset" ]]; then
    /usr/bin/curl --fail --silent --show-error --location --retry 2 \
        --output "$stage/$asset" "https://github.com/sparkle-project/Sparkle/releases/download/$version/$asset"
    printf '%s  %s\n' "$checksum" "$stage/$asset" | /usr/bin/shasum -a 256 -c >&2
    /bin/mv "$stage/$asset" "$vendor/$asset"
fi

printf '%s  %s\n' "$checksum" "$vendor/$asset" | /usr/bin/shasum -a 256 -c >&2
if [[ ! -x "$destination/bin/generate_appcast" ]]; then
    /bin/mkdir "$stage/release"
    /usr/bin/tar -xf "$vendor/$asset" -C "$stage/release" ./Sparkle.framework ./bin ./LICENSE
    /bin/mv "$stage/release" "$destination"
fi
printf '%s\n' "$destination"
