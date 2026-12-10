#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/.."

: "${DIRSCHL_BACKUP_SIGNING_IDENTITY:?Set the Developer ID Application identity}"
: "${DIRSCHL_BACKUP_NOTARY_PROFILE:?Set the notarytool Keychain profile}"

project="$PWD"
product_url='https://www.dirschl.com/app/dirschl-backup/'
feed_url='https://www.dirschl.com/updates/dirschl-backup/appcast.xml'
sparkle_account='dirschl-backup.release'
version="$(/usr/libexec/PlistBuddy -c 'Print CFBundleShortVersionString' Info.plist)"
release="$project/.build/releases/$version"
if [[ -e "$release" ]]; then
    printf 'Release directory already exists: %s\n' "$release" >&2
    exit 1
fi

sparkle="$(scripts/bundle-sparkle.sh "$project/.build/vendor")"
public_key="$("$sparkle/bin/generate_keys" --account "$sparkle_account" -p)"
if [[ ! "$public_key" =~ ^[A-Za-z0-9+/]{43}=$ ]]; then
    printf '%s\n' 'The DIRSCHL Backup release signing key is not available.' >&2
    exit 1
fi

/bin/mkdir -p "$project/.build/releases"
stage="$(/usr/bin/mktemp -d "$project/.build/releases/staging.XXXXXX")"
trap '/bin/rm -rf "$stage"' EXIT

app="$stage/build/DIRSCHL Backup.app"
artifacts="$stage/artifacts"
/bin/mkdir -p "$artifacts"

DIRSCHL_BACKUP_DISTRIBUTION=1 \
DIRSCHL_BACKUP_BUNDLE="$app" \
DIRSCHL_BACKUP_UPDATE_FEED="$feed_url" \
DIRSCHL_BACKUP_UPDATE_PUBLIC_KEY="$public_key" \
    ./build.sh

notarize() {
    local artifact="$1"
    local report="$2"
    /usr/bin/xcrun notarytool submit "$artifact" --keychain-profile "$DIRSCHL_BACKUP_NOTARY_PROFILE" \
        --wait --output-format json > "$report"
    if [[ "$(/usr/bin/plutil -extract status raw -o - "$report")" != Accepted ]]; then
        /bin/cat "$report" >&2
        exit 1
    fi
}

/usr/bin/ditto -c -k --sequesterRsrc --keepParent "$app" "$stage/notary-app.zip"
notarize "$stage/notary-app.zip" "$artifacts/notarization-app.json"
/usr/bin/xcrun stapler staple "$app"
/usr/bin/xcrun stapler validate "$app"
/usr/sbin/spctl --assess --type execute --verbose "$app"

dmg_root="$stage/disk-image"
/bin/mkdir "$dmg_root"
/usr/bin/ditto "$app" "$dmg_root/DIRSCHL Backup.app"
/bin/ln -s /Applications "$dmg_root/Applications"
dmg="$artifacts/DIRSCHL-Backup.dmg"
/usr/bin/hdiutil create -quiet -volname 'DIRSCHL Backup' -fs HFS+ -format UDZO -srcfolder "$dmg_root" "$dmg"
/usr/bin/codesign --force --sign "$DIRSCHL_BACKUP_SIGNING_IDENTITY" --timestamp "$dmg"
notarize "$dmg" "$artifacts/notarization-dmg.json"
/usr/bin/xcrun stapler staple "$dmg"
/usr/bin/xcrun stapler validate "$dmg"

update="$artifacts/DIRSCHL-Backup-$version-update.zip"
/usr/bin/ditto -c -k --sequesterRsrc --keepParent "$app" "$update"
plugin='dirschl-backup-connector'
/usr/bin/ditto "$project/wordpress/$plugin" "$stage/$plugin"
/usr/bin/install -m 0644 "$project/LICENSE" "$stage/$plugin/LICENSE"
(
    cd "$stage"
    /usr/bin/zip -q -r -X "$artifacts/$plugin.zip" "$plugin" -x '*/.DS_Store'
)
case "${DIRSCHL_BACKUP_RELEASE_REPO:-Dirschl/dirschl-backup}" in
    *[!A-Za-z0-9_./-]*|*..*) printf '%s\n' 'Invalid repository name.' >&2; exit 1 ;;
esac
repository="${DIRSCHL_BACKUP_RELEASE_REPO:-Dirschl/dirschl-backup}"
update_files="$stage/update"
/bin/mkdir "$update_files"
/bin/ln "$update" "$update_files/${update##*/}"
if [[ -f "$project/CHANGELOG.md" ]]; then
    /usr/bin/awk -v version="$version" '
      index($0, "## " version " ") == 1 || $0 == "## " version { show=1; next }
      show && /^## / { exit }
      show { print }
    ' "$project/CHANGELOG.md" > "$update_files/DIRSCHL-Backup-$version-update.md"
fi

"$sparkle/bin/generate_appcast" --account "$sparkle_account" --maximum-deltas 0 \
    --download-url-prefix "https://github.com/$repository/releases/download/v$version/" \
    --link "$product_url" --embed-release-notes -o "$artifacts/appcast.xml" "$update_files"
(
    cd "$artifacts"
    /usr/bin/shasum -a 256 DIRSCHL-Backup.dmg "DIRSCHL-Backup-$version-update.zip" "$plugin.zip" appcast.xml > SHA256SUMS
)
/bin/mv "$artifacts" "$release"
printf 'Prepared release artifacts in %s\n' "$release"
