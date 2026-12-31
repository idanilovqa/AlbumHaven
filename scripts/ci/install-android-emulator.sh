#!/usr/bin/env bash
# Installs what the emulator action needs, and proves each package before a job starts an emulator: the Android
# emulator, one API level's google_apis x86_64 system image and platform, and the build-tools the action asks for.
#
#   install-android-emulator.sh <api level>
#
# sdkmanager reports a corrupt download as a warning and exits 0 ("Error reading Zip content from a
# SeekableByteChannel"), so the emulator action went on without an emulator and the job failed much later with no
# test run. Here a package that does not prove itself is removed and downloaded once more, with the first failure
# logged as a warning; a second failure fails the step at once and names the package. This handles a download inside
# the install step; no test is retried. The emulator action then finds the packages installed: its own sdkmanager call
# ended a job with "SDK Platform 29" corrupt and no test run (run 52770059435).
set -u

api="${1:?the API level of the system image}"
sdk="${ANDROID_HOME:?ANDROID_HOME names the Android SDK}"
image="system-images;android-${api};google_apis;x86_64"
# The version is a constant of the action, whose files the runner unpacks before the job's first step.
action="${RUNNER_WORKSPACE:-/nonexistent}/../_actions/reactivecircus/android-emulator-runner"
build_tools="$(grep -rhoE "BUILD_TOOLS_VERSION = '[0-9.]+'" "$action" --include=sdk-installer.js 2>/dev/null | head -n 1 | grep -oE '[0-9][0-9.]*')"

folder() {
  if [ "$1" = emulator ]; then echo "$sdk/emulator"; else echo "$sdk/${1//;//}"; fi
}

# A finished install has its package record, which sdkmanager writes last. The emulator also has its launcher and
# the engine the launcher starts; the image has its system partition, the platform its android.jar, the build-tools
# their aapt2. The launcher is not run: on a hosted runner a
# good one answers -version with a failure.
proved() {
  local folder; folder="$(folder "$1")"
  [ -f "$folder/package.xml" ] || return 1
  case "$1" in
    emulator) [ -x "$folder/emulator" ] && compgen -G "$folder/qemu/*/qemu-system-*" >/dev/null ;;
    platforms*) [ -s "$folder/android.jar" ] ;;
    build-tools*) [ -x "$folder/aapt2" ] ;;
    *) [ -f "$folder/system.img" ] ;;
  esac
}

install() {
  local package="$1" attempt
  for attempt in first second; do
    # sdkmanager's exit status does not tell a corrupt download from a good one; its words stay in the log.
    # A package whose licence the runner has not accepted yet would otherwise wait for an answer.
    yes | sdkmanager --install "$package" --channel=0 || true
    if proved "$package"; then return 0; fi
    if [ "$attempt" = first ]; then
      echo "::warning::corrupt Android SDK download: $package (first attempt); downloading it once more"
      # The package folder, and what sdkmanager keeps of a download it did not finish unpacking: it would pick the
      # same corrupt file up again.
      rm -rf "$(folder "$package")" "$sdk/.downloadIntermediates" "$sdk/.temp"
    fi
  done
  echo "::error::corrupt Android SDK download: $package (second attempt)"
  return 1
}

packages=(emulator "$image" "platforms;android-${api}")
if [ -n "$build_tools" ]; then
  packages+=("build-tools;$build_tools")
else
  echo "::warning::the build-tools version the emulator action asks for was not found; the action installs them unproved"
fi
for package in "${packages[@]}"; do install "$package" || exit 1; done
echo "Installed and proved: ${packages[*]}"
