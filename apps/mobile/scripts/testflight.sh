#!/usr/bin/env bash
# Build the iOS app on this Mac and upload it to App Store Connect, for TestFlight.
#
#   TEAM_ID=ABCDE12345 ./scripts/testflight.sh
#
# TEAM_ID is the paid Apple Developer team (developer.apple.com > Account > Membership details).
# Signing is automatic: Xcode makes the distribution certificate and App Store profile itself and
# turns on Sign in with Apple for the bundle id, the first time.
#
# Apple sign-in for the build and the upload, one of:
#   - Xcode > Settings > Accounts has the Apple ID of the paid team (nothing else to set), or
#   - an App Store Connect API key (Users and Access > Integrations > Team Keys, role App Manager
#     or Admin):  ASC_KEY_PATH=~/private_keys/AuthKey_XXXX.p8 ASC_KEY_ID=XXXX ASC_ISSUER_ID=uuid
#
# Upload an archive already built (e.g. after creating the app record):
#   TEAM_ID=... ARCHIVE=build-testflight/<build>/MechanicAssistant.xcarchive ./scripts/testflight.sh
#
# The build number is the time (yymmddHHMM), so every upload is higher than the one before.
# The version (1.0.0) is "version" in app.json. The app talks to the live server in app.json
# (extra.apiUrl): EXPO_PUBLIC_API_URL is cleared so a local server never ends up in a store build.
set -euo pipefail

cd "$(dirname "$0")/.."
: "${TEAM_ID:?Set TEAM_ID to the paid Apple Developer team id}"
unset EXPO_PUBLIC_API_URL

if [[ -n "${ARCHIVE:-}" ]]; then
  ARCHIVE="${ARCHIVE%/}"; BUILD="$(basename "$(dirname "$ARCHIVE")")"; OUT="$(dirname "$ARCHIVE")"
fi
BUILD="${BUILD:-$(date +%y%m%d%H%M)}"
OUT="${OUT:-build-testflight/$BUILD}"
mkdir -p "$OUT"

auth=()
if [[ -n "${ASC_KEY_PATH:-}" ]]; then
  auth=(-authenticationKeyPath "$ASC_KEY_PATH" -authenticationKeyID "${ASC_KEY_ID:?}" -authenticationKeyIssuerID "${ASC_ISSUER_ID:?}")
fi

if [[ -z "${ARCHIVE:-}" ]]; then
echo "== ios/ from app.json"
npx expo prebuild --platform ios

plist=ios/MechanicAssistant/Info.plist
/usr/libexec/PlistBuddy -c "Set :CFBundleVersion $BUILD" "$plist"
version=$(/usr/libexec/PlistBuddy -c "Print :CFBundleShortVersionString" "$plist")
echo "== version $version, build $BUILD, team $TEAM_ID"

# Metro's transform cache keeps EXPO_PUBLIC_API_URL inlined from earlier local builds (a simulator
# build against a laptop server once shipped to TestFlight that way): start the bundle from scratch.
rm -rf "${TMPDIR:-/tmp}"/metro-* "${TMPDIR:-/tmp}"/haste-map-* node_modules/.cache .expo/web/cache

echo "== archive"
xcodebuild archive \
  -workspace ios/MechanicAssistant.xcworkspace -scheme MechanicAssistant -configuration Release \
  -destination 'generic/platform=iOS' -archivePath "$OUT/MechanicAssistant.xcarchive" \
  -allowProvisioningUpdates ${auth[@]+"${auth[@]}"} \
  DEVELOPMENT_TEAM="$TEAM_ID" CODE_SIGN_STYLE=Automatic CURRENT_PROJECT_VERSION="$BUILD" \
  | tee "$OUT/archive.log" | grep -E "error:|warning: .*sign|ARCHIVE (SUCCEEDED|FAILED)" || true
[[ -d "$OUT/MechanicAssistant.xcarchive" ]] || { echo "Archive failed: see $OUT/archive.log"; exit 1; }
fi
bundle="$OUT/MechanicAssistant.xcarchive/Products/Applications/MechanicAssistant.app/main.jsbundle"
if strings "$bundle" | grep -Eq 'https?://(localhost|127\.0\.0\.1):80(0[0-9]|1[0-9])'; then
  echo "The bundle points at a local dev server, not the live one: not uploading. Clear the Metro cache and build again."; exit 1
fi
version=$(/usr/libexec/PlistBuddy -c "Print :ApplicationProperties:CFBundleShortVersionString" "$OUT/MechanicAssistant.xcarchive/Info.plist")

cat > "$OUT/ExportOptions.plist" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>method</key><string>app-store-connect</string>
  <key>destination</key><string>${DESTINATION:-upload}</string>
  <key>teamID</key><string>$TEAM_ID</string>
  <key>signingStyle</key><string>automatic</string>
  <key>uploadSymbols</key><true/>
  <key>manageAppVersionAndBuildNumber</key><false/>
</dict>
</plist>
EOF

echo "== export and upload to App Store Connect"
xcodebuild -exportArchive -archivePath "$OUT/MechanicAssistant.xcarchive" \
  -exportOptionsPlist "$OUT/ExportOptions.plist" -exportPath "$OUT/export" \
  -allowProvisioningUpdates ${auth[@]+"${auth[@]}"} | tee "$OUT/export.log" | grep -E "error:|EXPORT (SUCCEEDED|FAILED)|Upload|upload" || true
grep -q "EXPORT SUCCEEDED" "$OUT/export.log" || { echo "Export/upload failed: see $OUT/export.log"; exit 1; }

echo "Uploaded $version ($BUILD). It shows in App Store Connect > TestFlight after Apple processes it (5-30 min)."
