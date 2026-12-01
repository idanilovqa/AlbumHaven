#!/usr/bin/env bash
# Release APKs trust only what Android trusts: no network security config (so no extra trust
# anchor) and none of the test server CA a debug build can be given (albumHavenTestServerCa).
# Usage: check-release-network-security.sh <aapt2> <the app's apk output folder>
set -euo pipefail

aapt2="$1"
shopt -s nullglob
apks=("$2"/*/release/*.apk)
if [ "${#apks[@]}" -eq 0 ]; then
  echo "::error::No release APKs under $2."
  exit 1
fi
for apk in "${apks[@]}"; do
  manifest="$("$aapt2" dump xmltree --file AndroidManifest.xml "$apk")"
  if grep -q "networkSecurityConfig" <<< "$manifest"; then
    echo "::error::$apk names a network security config; release builds must trust only the system's CAs."
    exit 1
  fi
  if unzip -l "$apk" | grep -qi "test_server"; then
    echo "::error::$apk carries the test server's CA."
    exit 1
  fi
  echo "$apk: no network security config, no test server CA"
done
