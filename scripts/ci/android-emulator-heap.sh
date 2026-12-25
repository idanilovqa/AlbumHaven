#!/usr/bin/env bash
# Makes sure the booted emulator gives app processes the heap its AVD asks for, before tests run.
#
# One API 29 boot (PR Gates run 49353173320) came up with every process capped at 16 MB: ART
# logged "Clamp target GC heap from 17MB to 16MB" for system_server, GMS and the app, and
# PlaybackNotificationTest ran out of memory. 16 MB is Android's fallback when
# dalvik.vm.heapsize is unset as zygote starts; other boots of the same AVD used 512m and the
# app's heap reached 59 MB. The property can read right while zygote started without it, so the
# heap a zygote child really got counts too: ART maps system_server's main space at twice its
# heap limit (1024 MB at 512m, 32 MB at 16m). This logs both on every run, restarts the
# framework with the expected value when either is wrong, and fails the step if either still is.
#
# Usage: android-emulator-heap.sh [expected heap size in m, default 512m]
set -euo pipefail

expected="${1:-512m}"
expected_mb="${expected%m}"
adb="${ADB:-adb}"

heapsize() { "$adb" shell getprop dalvik.vm.heapsize | tr -d '\r'; }
# system_server's heap limit in MB: half the span of its "dalvik-main space" mappings.
heap_limit_mb() {
  local first="" last=""
  while IFS=' -' read -r start end _; do
    [ -z "$first" ] && first="$start"
    last="$end"
  done < <("$adb" shell 'grep "dalvik-main space" /proc/$(pidof system_server)/maps' | tr -d '\r')
  # Unreadable mappings count as no heap, so the check fails rather than passes.
  if [ -z "$first" ]; then echo 0; return; fi
  echo $(( (16#$last - 16#$first) / 2 / 1048576 ))
}

wait_for_boot() {
  local deadline=$((SECONDS + 300))
  until [ "$("$adb" shell getprop sys.boot_completed 2>/dev/null | tr -d '\r')" = 1 ]; do
    if [ "$SECONDS" -ge "$deadline" ]; then
      echo "::error::The emulator did not finish booting within 300 s after the framework restart."
      exit 1
    fi
    sleep 2
  done
}

# Reading system_server's mappings, like setting the property, needs a root shell. Just after boot the
# connection can close under a root request (run 51432945934: "unable to connect for root: closed"), and
# `adb root` restarts adbd, so wait-for-device can still be satisfied by the old, non-root connection.
# So this waits for the state itself: a shell that answers with uid 0, asking for root whenever a shell
# answers without it, until one overall deadline.
wait_for_root_shell() {
  local wait="${ANDROID_ROOT_WAIT_SECONDS:-120}" state uid answer="" asked=-10
  local deadline=$((SECONDS + wait))
  while :; do
    state="$("$adb" get-state 2>&1 | tr -d '\r')" || true
    uid=""
    if [ "$state" = device ]; then
      uid="$("$adb" shell id -u 2>&1 | tr -d '\r')" || true
      [ "$uid" = 0 ] && return 0
      # A shell that answers as another user is a live, non-root adbd: ask it to restart as root. The
      # old connection may answer once more while adbd restarts, so a request waits 5 s for the next.
      case "$uid" in
        '' | *[!0-9]*) ;;
        *) if [ $((SECONDS - asked)) -ge 5 ]; then answer="$("$adb" root 2>&1 | tr -d '\r')" || true; asked=$SECONDS; fi ;;
      esac
    fi
    if [ "$SECONDS" -ge "$deadline" ]; then
      echo "::error::The emulator gave no root adb shell within $wait s. Last state: get-state ${state:-<no answer>}, shell uid ${uid:-<no answer>}, last root request answered ${answer:-<not asked>}."
      exit 1
    fi
    sleep 1
  done
}

wait_for_root_shell

actual="$(heapsize)"
limit="$(heap_limit_mb)"
echo "dalvik.vm.heapsize=${actual:-<unset>} (expected $expected); system_server heap limit: ${limit} MB"
if [ "$actual" = "$expected" ] && [ "$limit" = "$expected_mb" ]; then
  exit 0
fi

echo "::warning::The emulator booted with dalvik.vm.heapsize=${actual:-<unset>} and a ${limit} MB system_server heap; restarting its framework with $expected."
"$adb" shell setprop dalvik.vm.heapsize "$expected"
# The framework sets sys.boot_completed again once it has restarted.
"$adb" shell setprop sys.boot_completed 0
"$adb" shell stop
"$adb" shell start
wait_for_boot

actual="$(heapsize)"
limit="$(heap_limit_mb)"
echo "after the framework restart: dalvik.vm.heapsize=${actual:-<unset>}; system_server heap limit: ${limit} MB"
if [ "$actual" != "$expected" ] || [ "$limit" != "$expected_mb" ]; then
  echo "::error::After a framework restart the emulator still has dalvik.vm.heapsize=${actual:-<unset>} (expected $expected) and a ${limit} MB system_server heap; app processes would run with a capped heap."
  exit 1
fi
