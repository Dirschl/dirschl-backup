#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")"
bundle="${DIRSCHL_BACKUP_BUNDLE:-$PWD/App/DIRSCHL Backup.app}"
vendor="$PWD/.build/vendor"
mkdir -p "$bundle/Contents/MacOS" "$bundle/Contents/Resources" "$bundle/Contents/Helpers" "$bundle/Contents/Library/LaunchAgents" "$vendor"

signing_identity="${DIRSCHL_BACKUP_SIGNING_IDENTITY:-}"
signing_options=(--timestamp=none)
sparkle_feed="${DIRSCHL_BACKUP_UPDATE_FEED:-}"
sparkle_key="${DIRSCHL_BACKUP_UPDATE_PUBLIC_KEY:-}"
if [[ "${DIRSCHL_BACKUP_DISTRIBUTION:-}" == 1 ]]; then
    if [[ -z "$signing_identity" || "$signing_identity" == '-' ]]; then
        printf '%s\n' 'A Developer ID Application signing identity is required for distribution.' >&2
        exit 1
    fi
    signing_options=(--options runtime --timestamp)
fi
if [[ -z "$signing_identity" ]]; then
    installed_identities="$(/usr/bin/security find-identity -v -p codesigning | /usr/bin/awk '/"Apple Development: / {print $2}')"
    if [[ -n "$installed_identities" && "$installed_identities" != *$'\n'* ]]; then
        signing_identity="$installed_identities"
    else
        signing_identity='-'
    fi
fi

if [[ ! -x "$vendor/restic" ]]; then
    asset='restic_0.20.0_darwin_arm64.bz2'
    checksum='0962c515acd9fb6937a658e9d8505200f72a6a0c6a2d334c0290b8002377dfb7'
    /usr/bin/curl --fail --silent --show-error --location --retry 2 \
        --output "$vendor/$asset" "https://github.com/restic/restic/releases/download/v0.20.0/$asset"
    printf '%s  %s\n' "$checksum" "$vendor/$asset" | /usr/bin/shasum -a 256 -c
    /usr/bin/bzip2 -dc "$vendor/$asset" > "$vendor/restic.pending"
    /bin/chmod 755 "$vendor/restic.pending"
    /bin/mv "$vendor/restic.pending" "$vendor/restic"
fi

wp_cli='wp-cli-2.12.0.phar'
wp_cli_checksum='be928f6b8ca1e8dfb9d2f4b75a13aa4aee0896f8a9a0a1c45cd5d2c98605e6172e6d014dda2e27f88c98befc16c040cbb2bd1bfa121510ea5cdf5f6a30fe8832'
if [[ ! -f "$vendor/$wp_cli" ]]; then
    /usr/bin/curl --fail --silent --show-error --location --retry 2 \
        --output "$vendor/$wp_cli.pending" "https://github.com/wp-cli/wp-cli/releases/download/v2.12.0/$wp_cli"
    printf '%s  %s\n' "$wp_cli_checksum" "$vendor/$wp_cli.pending" | /usr/bin/shasum -a 512 -c
    /bin/mv "$vendor/$wp_cli.pending" "$vendor/$wp_cli"
fi
printf '%s  %s\n' "$wp_cli_checksum" "$vendor/$wp_cli" | /usr/bin/shasum -a 512 -c

compiler_options=(-module-cache-path "$PWD/.build/module-cache" -swift-version 5 -parse-as-library -target arm64-apple-macos14.0 -O)
if [[ "${DIRSCHL_BACKUP_CONSTRAINED_BUILD:-}" == 1 ]]; then
    # The outer build sandbox already confines the bundled SwiftUI macro process.
    compiler_options+=(-disable-sandbox)
fi
if [[ -n "$sparkle_feed" || -n "$sparkle_key" ]]; then
    if [[ "$sparkle_feed" != https://* || ! "$sparkle_key" =~ ^[A-Za-z0-9+/]{43}=$ ]]; then
        printf '%s\n' 'Sparkle requires an HTTPS feed and a valid EdDSA public key.' >&2
        exit 1
    fi
    sparkle="$(scripts/bundle-sparkle.sh "$vendor")"
    compiler_options+=(-D DIRSCHL_BACKUP_UPDATER -F "$sparkle" -framework Sparkle
                       -Xlinker -rpath -Xlinker @executable_path/../Frameworks)
fi
argon2="$(scripts/build-argon2.sh)"
/usr/bin/swiftc "${compiler_options[@]}" -I Sources/Argon2 Sources/BackupApp.swift Sources/BackupHelp.swift \
    Sources/Keys.swift Sources/AccessTransfer.swift Sources/AppUpdates.swift "$argon2/libargon2.a" -o "$bundle/Contents/MacOS/DIRSCHL Backup"
/usr/bin/install -m 0644 "$argon2/LICENSE" "$bundle/Contents/Resources/Argon2-LICENSE.txt"
/usr/bin/install -m 0644 Resources/backup.py Resources/cloud_files.py Resources/malware_scan.py Resources/sftp_client.py Resources/wordpress_core.py Resources/wordpress_preview.py Resources/database.php Resources/direct-connector.php Resources/direct-stream.php Resources/server-edit.php Resources/server-trash.php Resources/connector-install.php Resources/ConnectorVersion.txt "$bundle/Contents/Resources/"
/usr/bin/install -m 0644 Resources/migration.py Resources/migration-installer.php "$bundle/Contents/Resources/"
/usr/bin/install -m 0644 "$vendor/$wp_cli" "$bundle/Contents/Resources/wp-cli.phar"
/usr/bin/install -m 0644 Resources/com.dirschl.backup.schedule.plist "$bundle/Contents/Library/LaunchAgents/"
for localization in Resources/Localizations/*.lproj; do
    target="$bundle/Contents/Resources/${localization##*/}"
    mkdir -p "$target"
    /usr/bin/install -m 0644 "$localization"/*.json "$target/"
done
/usr/bin/install -m 0755 "$vendor/restic" "$bundle/Contents/Helpers/restic"
scripts/bundle-python.sh "$bundle"
licenses="$bundle/Contents/Resources/Licenses"
mkdir -p "$licenses"
/usr/bin/install -m 0644 Resources/Licenses/*.txt "$licenses/"
/usr/bin/install -m 0644 "$argon2/LICENSE" "$licenses/Argon2.txt"
/usr/bin/install -m 0644 "$bundle/Contents/Resources/Python/lib/python3.13/LICENSE.txt" "$licenses/Python.txt"
/usr/bin/install -m 0644 "$bundle/Contents/Resources/Python/Python-LICENSES.rst" "$licenses/Python runtime.txt"
/usr/bin/install -m 0644 LICENSE "$licenses/DIRSCHL Backup GPLv3.txt"
/bin/rm -f "$bundle/Contents/Resources/restic"
/usr/bin/swift -module-cache-path "$PWD/.build/module-cache" Resources/make-icon.swift "$PWD/.build/Backup.iconset"
/usr/bin/iconutil -c icns "$PWD/.build/Backup.iconset" -o "$bundle/Contents/Resources/Backup.icns"
/usr/bin/xcrun actool --compile "$bundle/Contents/Resources" --platform macosx --minimum-deployment-target 14.0 \
    --target-device mac "$PWD/Resources/ProfileIcons.xcassets"
/usr/bin/install -m 0644 Info.plist "$bundle/Contents/Info.plist"
if [[ -n "$sparkle_feed" ]]; then
    framework="$bundle/Contents/Frameworks/Sparkle.framework"
    /bin/mkdir -p "$bundle/Contents/Frameworks"
    /bin/rm -rf "$framework"
    /usr/bin/ditto "$sparkle/Sparkle.framework" "$framework"
    /usr/bin/install -m 0644 "$sparkle/LICENSE" "$licenses/Sparkle 2.10.1.txt"
    plist="$bundle/Contents/Info.plist"
    /usr/bin/plutil -insert SUFeedURL -string "$sparkle_feed" "$plist"
    /usr/bin/plutil -insert SUPublicEDKey -string "$sparkle_key" "$plist"
    /usr/bin/plutil -insert SUEnableAutomaticChecks -bool YES "$plist"
    /usr/bin/plutil -insert SUScheduledCheckInterval -integer 86400 "$plist"
    /usr/bin/plutil -insert SUAutomaticallyUpdate -bool NO "$plist"
    /usr/bin/plutil -insert SUAllowsAutomaticUpdates -bool NO "$plist"
    /usr/bin/plutil -insert SUVerifyUpdateBeforeExtraction -bool YES "$plist"
    /usr/bin/plutil -insert SURequireSignedFeed -bool YES "$plist"
    sparkle_version="$framework/Versions/B"
    /usr/bin/codesign --force --sign "$signing_identity" "${signing_options[@]}" "$sparkle_version/Autoupdate"
    /usr/bin/codesign --force --sign "$signing_identity" "${signing_options[@]}" "$sparkle_version/Updater.app"
    for service in "$sparkle_version"/XPCServices/*.xpc; do
        /usr/bin/codesign --force --sign "$signing_identity" "${signing_options[@]}" --preserve-metadata=entitlements "$service"
    done
    /usr/bin/codesign --force --sign "$signing_identity" "${signing_options[@]}" "$sparkle_version"
else
    /bin/rm -rf "$bundle/Contents/Frameworks/Sparkle.framework"
    /bin/rm -f "$licenses/Sparkle 2.10.1.txt"
fi
/usr/bin/codesign --force --sign "$signing_identity" "${signing_options[@]}" "$bundle/Contents/Helpers/restic"
/usr/bin/codesign --force --sign "$signing_identity" "${signing_options[@]}" "$bundle/Contents/Helpers/python3"
/usr/bin/codesign --force --sign "$signing_identity" "${signing_options[@]}" "$bundle"
/usr/bin/codesign --verify --deep --strict "$bundle"
printf '%s\n' "$bundle"
