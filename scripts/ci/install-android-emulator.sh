#!/usr/bin/env bash
# Installs the Android emulator and one API level's google_apis x86_64 system image, and proves each before a job
# starts an emulator from them.
#
#   install-android-emulator.sh <api level>
#
# sdkmanager reports a corrupt download as a warning and exits 0 ("Error reading Zip content from a
# SeekableByteChannel"), so the emulator action went on without an emulator and the job failed much later with no
# test run. Here a package that does not prove itself is removed and downloaded once more, with the first failure
# logged as a warning; a second failure fails the step at once and names the package. This handles a download inside
# the install step; no test is retried. The emulator action then finds both packages installed.
set -u

api="${1:?the API level of the system image}"
sdk="${ANDROID_HOME:?ANDROID_HOME names the Android SDK}"
image="system-images;android-${api};google_apis;x86_64"

folder() {
  if [ "$1" = emulator ]; then echo "$sdk/emulator"; else echo "$sdk/${1//;//}"; fi
}

# A finished install has its package record, which sdkmanager writes last. The emulator also has its launcher and
# the engine the launcher starts; the image has its system partition. The launcher is not run: on a hosted runner a
# good one answers -version with a failure.
proved() {
  if [ "$1" = emulator ]; then
    [ -f "$sdk/emulator/package.xml" ] && [ -x "$sdk/emulator/emulator" ] && compgen -G "$sdk/emulator/qemu/*/qemu-system-*" >/dev/null
  else
    [ -f "$(folder "$1")/package.xml" ] && [ -f "$(folder "$1")/system.img" ]
  fi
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

install emulator || exit 1
install "$image" || exit 1
echo "The Android emulator and $image are installed and proved."
