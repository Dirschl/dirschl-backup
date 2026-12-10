#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/.."
vendor="$PWD/.build/vendor"
version=20190702
name="argon2-$version"
output="$vendor/$name"
if [[ -r "$output/libargon2.a" && -r "$output/LICENSE" ]]; then
    printf '%s\n' "$output"
    exit 0
fi
mkdir -p "$vendor"
scratch="$(mktemp -d "$vendor/.argon2.XXXXXX")"
trap 'rm -rf "$scratch"' EXIT
/usr/bin/curl --fail --silent --show-error --location --retry 2 \
    "https://codeload.github.com/P-H-C/phc-winner-argon2/tar.gz/refs/tags/$version" -o "$scratch/source.tar.gz"
checksum=daf972a89577f8772602bf2eb38b6a3dd3d922bf5724d45e7f9589b5e830442c
printf '%s  %s\n' "$checksum" "$scratch/source.tar.gz" | /usr/bin/shasum -a 256 -c >&2
/usr/bin/tar -xzf "$scratch/source.tar.gz" -C "$scratch"
source_dir="$scratch/phc-winner-argon2-$version"
mkdir "$scratch/product"
objects=()
for file in argon2 core blake2/blake2b thread encoding ref; do
    object="$scratch/${file##*/}.o"
    /usr/bin/xcrun clang -target arm64-apple-macos14.0 -O2 -pthread -I "$source_dir/include" \
        -c "$source_dir/src/$file.c" -o "$object"
    objects+=("$object")
done
/usr/bin/xcrun ar rcs "$scratch/product/libargon2.a" "${objects[@]}"
/usr/bin/install -m 0644 "$source_dir/LICENSE" "$scratch/product/LICENSE"
# Publish both files together after a successful compile.
if [[ ! -d "$output" ]]; then
    /bin/mv -n "$scratch/product" "$output"
fi
[[ -r "$output/libargon2.a" && -r "$output/LICENSE" ]]
printf '%s\n' "$output"
