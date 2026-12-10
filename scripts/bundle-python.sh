#!/bin/bash
set -euo pipefail

bundle="$1"
vendor="$PWD/.build/vendor"
release=20261201
version=3.13.18
archive="cpython-$version+$release-aarch64-apple-darwin-install_only_stripped.tar.gz"
sources="python-build-standalone-$release.tar.gz"
stage="$(/usr/bin/mktemp -d "$vendor/python.XXXXXX")"
trap '/bin/rm -rf "$stage"' EXIT

fetch_verified() {
    local name="$1" url="$2" hash="$3" file="$vendor/$1"
    if [[ ! -f "$file" ]]; then
        /usr/bin/curl --fail --silent --show-error --location --retry 2 --output "$stage/$name" "$url"
        printf '%s  %s\n' "$hash" "$stage/$name" | /usr/bin/shasum -a 256 -c
        /bin/mv "$stage/$name" "$file"
    fi
    printf '%s  %s\n' "$hash" "$file" | /usr/bin/shasum -a 256 -c
}

fetch_verified "$archive" \
    "https://github.com/astral-sh/python-build-standalone/releases/download/$release/$archive" \
    268742d897c489ab565f7d6d00079ddf27cf5960abae4901dfb9abe51a774474
fetch_verified "$sources" \
    "https://codeload.github.com/astral-sh/python-build-standalone/tar.gz/refs/tags/$release" \
    6be6717856317e89d755eef0dfdf8ad9c0b48e61517906def3ad18134a8f440d

# The engine uses the statically linked command-line interpreter and pure Python standard library.
/usr/bin/tar -xzf "$vendor/$archive" -C "$stage" \
    --exclude='*/__pycache__' --exclude='*/config-3.13-*' --exclude='*/lib-dynload' \
    --exclude='*/site-packages' --exclude='*/ensurepip' --exclude='*/idlelib' \
    --exclude='*/tkinter' python/bin/python3.13 python/lib/python3.13

src="python-build-standalone-$release"
/usr/bin/tar -xzf "$vendor/$sources" -C "$stage" "$src/python-licenses.rst"
/usr/bin/install -m 0644 "$stage/$src/python-licenses.rst" "$stage/python/Python-LICENSES.rst"

/usr/bin/install -m 0755 "$stage/python/bin/python3.13" "$bundle/Contents/Helpers/python3"
/bin/rm "$stage/python/bin/python3.13"
/bin/rmdir "$stage/python/bin"
/bin/rm -rf "$bundle/Contents/Resources/Python"
/bin/mv "$stage/python" "$bundle/Contents/Resources/Python"
