#!/usr/bin/env bash
# The emulator's real-server cases, against the HTTPS server the CI job started on the host
# (tests/e2e/support/phase7AuthApp.py --android-handover-media on port $1, its certificate signed by
# the throwaway CA $3, which only the debug build installed here trusts). The leg $4 names
# (tests/ci/android-connected-jobs.json): api36-real-server-return runs the returns to the app after
# songs played away and opening it while the server is gone; api36-real-server the rest, the phone alone first;
# then the phone and the web together: the web plays first, and the phone's run starts once it does.
# api36-real-server-handover, which only the heavy gate android-handover asks for, is that pair alone.
# Reports of each run are kept under $2.
set -euo pipefail

port="$1"
reports="$2"
ca="$3"
leg="$4"
root="$(cd "$(dirname "$0")/../.." && pwd)"
shell_dir="$root/apps/android-shell"

mkdir -p "$reports"
# No reader keeps this script's own output open: a sleep left behind would hold the step until it ends.
# Everything read on the device runs at the lowest priority and no more often than the reports need: at full
# priority top and logcat together took as much of its two processors as the page under test (run 52696237297).
# The tags left out are settings and account chatter of the image, a third of its lines.
quiet_tags="SettingsToPropertiesMapper:S PrefCtrlListHelper:S ConfigUpdater:S gs.intelligence:S AiAiFed:S AiAiEcho:S"
# What adb, the emulator and the device say at the second the host loses the device, and right after it is back, so a
# drop names its trigger. $1: how many drops this run has had.
record_drop() {
  {
    echo "== drop $1, noticed $(date -u +%T.%N)"
    timeout 10 adb devices -l
    echo "== emulator process"; ps -o pid,stat,etime,pcpu,rss,args -C qemu-system-x86_64
    echo "== runner"; uptime; free -m; sudo -n dmesg -T | tail -n 20
    echo "== adb server log"; tail -n 80 "${TMPDIR:-/tmp}/adb.$(id -u).log"
    if timeout 60 adb wait-for-device; then
      echo "== back $(date -u +%T.%N)"
      timeout 10 adb devices -l
      timeout 10 adb shell cat /proc/uptime
      echo "== device log around it"; timeout 20 adb shell "logcat -d -v threadtime -t 4000" | grep -iE "adbd|vsock|usbd|init *:|lowmemorykiller|watchdog" | tail -n 60
      echo "== device kernel"; timeout 10 adb shell "su 0 dmesg" | grep -iE "vsock|adbd|oom|killed" | tail -n 40
    else
      echo "== not back after 60 s"
    fi
  } >> "$reports/adb-drops.txt" 2>&1 || true
}
# The device's log, kept on the host, so a run that loses the device still shows why. The log command ends when adb
# drops: that is the moment to record; it then goes on from the last line it has, which the device still keeps.
follow_logcat() {
  local drops=0 since=
  while true; do
    since="$(tail -n 40 "$reports/device-logcat.txt" 2>/dev/null | grep -oE '^[0-9]{2}-[0-9]{2} [0-9:.]{12}' | tail -n 1 || true)"
    adb shell "nice -n 19 logcat -v threadtime ${since:+-T '$since'} $quiet_tags" >> "$reports/device-logcat.txt" 2>&1 || true
    drops=$((drops + 1))
    record_drop "$drops"
    sleep 1
  done
}
follow_logcat > /dev/null 2>&1 &
logcat=$!
# The runner's memory and busiest processes, and what its kernel ended, in case the emulator itself goes.
while true; do
  { date -u +%T; free -m | sed -n 2p; } >> "$reports/host-memory.txt"
  { date -u +%T; top -b -n 1 -w 200 | sed -n '1,5p;7,17p'; } >> "$reports/host-top.txt"
  sleep 15
done > /dev/null 2>&1 &
memory=$!
# The device's busiest threads every 10 s, and its audio output's tracks (written frames, underruns)
# every 20 s, so CPU starvation and an output that drains faster or slower than real time show.
while true; do
  { date -u +%T; adb shell nice -n 19 top -H -b -n 1 -m 15 -s 9; } >> "$reports/device-top.txt" 2>&1
  sleep 10
done > /dev/null 2>&1 &
devicetop=$!
while true; do
  { date -u +%T; adb shell nice -n 19 dumpsys media.audio_flinger | grep -iE -A14 "^Output thread|Tracks of thread|underrun|frames written|framesWritten"; } >> "$reports/device-audio.txt" 2>&1
  sleep 20
done > /dev/null 2>&1 &
audio=$!
# How the emulator's own process ends, if it does: strace traces no calls, only signals (all but the
# routine timer and I/O ones) and the end itself: "+++ killed by SIG... +++" or "+++ exited with N +++".
qemu="$(pgrep -f qemu-system-x86_64 | head -n 1 || true)"
if [ -n "$qemu" ]; then
  sudo strace -f -tt -e trace=none -e 'signal=!SIGALRM,SIGIO,SIGUSR1,SIGUSR2,SIGCHLD,SIGPROF,SIGVTALRM,SIGWINCH,SIGURG,SIGPIPE' \
    -o "$reports/qemu-strace.txt" -p "$qemu" 2> "$reports/qemu-strace-attach.txt" &
  { echo "qemu pid $qemu"; ps -o pid,ppid,etime,args -p "$qemu"; } > "$reports/qemu-process.txt" 2>&1 || true
  # Its threads' names by id, so the thread a crash names can be told apart (vCPU, render, audio...).
  while kill -0 "$qemu" 2>/dev/null; do
    { date -u +%T.%N; ps -T -o tid=,comm= -p "$qemu"; } >> "$reports/qemu-threads.txt" 2>&1
    sleep 15
  done > /dev/null 2>&1 &
fi
trap 'kill "$logcat" "$memory" "$devicetop" "$audio" 2>/dev/null || true; pkill -P "$logcat" 2>/dev/null || true; sudo pkill -INT -x strace 2>/dev/null || true; sudo dmesg -T 2>/dev/null | grep -iE "killed process|out of memory|oom" > "$reports/host-kills.txt" || true' EXIT
{ adb devices -l; adb shell getprop | grep -iE "adb|qemu"; adb shell ip -br addr; } > "$reports/device-before.txt" 2>&1 || true
# A probe, never a failure: whether this image's logcat stamps lines with the monotonic clock beside threadtime,
# and how its runtime words a collection, before a filtered collector log on the tests' clock is built on both.
{ adb logcat -d -t 200 -v threadtime -v monotonic -v usec; echo "logcat exit $?"; adb shell cat /proc/uptime; } \
  > "$reports/logcat-monotonic-probe.txt" 2>&1 || true
{ adb logcat -d -v threadtime | grep -iE " GC |WaitForGc|OutOfMemory|lowmemorykiller" | tail -n 40; } \
  > "$reports/logcat-collector-probe.txt" 2>&1 || true

# A class that turned the network off and lost the device leaves it off. Each class starts with airplane mode off and a
# network in use; the class is failed by name when they do not come back. No test is run again.
network_back() {
  for _ in $(seq 1 30); do
    if [ "$(timeout 10 adb shell settings get global airplane_mode_on 2>/dev/null | tr -d '\r')" = 0 ] \
      && timeout 10 adb shell dumpsys connectivity 2>/dev/null | grep -qE '^Active default network: [0-9]+'; then
      return 0
    fi
    timeout 10 adb shell cmd connectivity airplane-mode disable >/dev/null 2>&1 || true
    sleep 2
  done
  return 1
}

# $1: the class; $2: the port the phone reaches the server at, when not the server's own.
run_phone() {
  local class="$1" status=0
  if ! network_back; then
    echo "::error::$class was not run: the phone's network did not come back after airplane mode (60 s)"
    return 1
  fi
  (cd "$shell_dir" && ./gradlew --no-daemon --console=plain connectedStableDebugAndroidTest \
    -PalbumHavenDevOrigin=https://127.0.0.1:18765 "-PalbumHavenTestServerCa=$ca" \
    "-Pandroid.testInstrumentationRunnerArguments.class=org.albumhaven.shell.$class" \
    "-Pandroid.testInstrumentationRunnerArguments.albumHavenRealServerPort=${2:-$port}" \
    "-Pandroid.testInstrumentationRunnerArguments.albumHavenControlPort=$((port + 3))") || status=$?
  mkdir -p "$reports/$class"
  cp -r "$shell_dir/app/build/reports/androidTests" "$shell_dir/app/build/outputs/androidTest-results" "$reports/$class/" 2>/dev/null || true
  for picture in $(adb shell 'ls /data/local/tmp/ah-picture-*.png 2>/dev/null' | tr -d '\r'); do
    adb pull "$picture" "$reports/$class/" >/dev/null 2>&1 || true
  done
  { adb devices; adb shell getprop sys.boot_completed; adb shell settings get global airplane_mode_on; } \
    > "$reports/$class/device-after.txt" 2>&1 || true
  return "$status"
}

case "$leg" in
  api36-real-server-return)
    returning=0
    opening=0
    run_phone ReturnWhilePlayingTest || returning=$?
    # Through HTTP/2, as the phone reaches its server; the folder of the CA holds the server's certificate too.
    front_port=$((port + 5))
    node "$root/scripts/ci/http2-front.cjs" "$front_port" "$port" "$(dirname "$ca")" > "$reports/http2-front.txt" 2>&1 &
    front=$!
    run_phone OpeningWithoutServerTest "$front_port" || opening=$?
    kill "$front" 2>/dev/null || true
    test "$returning" -eq 0 && test "$opening" -eq 0
    exit
    ;;
  api36-real-server | api36-real-server-handover) ;;
  *)
    echo "::error::Unknown real-server leg: $leg"
    exit 1
    ;;
esac

outage=0
controls=0
follow=0
if [ "$leg" = api36-real-server ]; then
  run_phone PhoneOutageAndFocusTest || outage=$?
  run_phone MediaControlsTest || controls=$?
  run_phone PlayerFollowsPhoneTest || follow=$?
fi

playing="$reports/web-playing"
rm -f "$playing"
(cd "$root" && ANDROID_HANDOVER_SERVER_PORT="$port" ANDROID_HANDOVER_WEB_PLAYING_FILE="$playing" \
  npx playwright test --config=playwright.android-handover.config.js) &
web=$!
for _ in $(seq 1 300); do
  if [ -f "$playing" ] || ! kill -0 "$web" 2>/dev/null; then break; fi
  sleep 1
done
if [ ! -f "$playing" ]; then
  echo "::error::The web side did not start playing; the phone's handover cases were not run."
  kill "$web" 2>/dev/null || true
  wait "$web" || true
  exit 1
fi
phone=0
run_phone PhoneWebHandoverTest || phone=$?
web_status=0
wait "$web" || web_status=$?
cp -r "$root/test-results/playwright-artifacts/android-handover" "$reports/web" 2>/dev/null || true
test "$outage" -eq 0 && test "$controls" -eq 0 && test "$follow" -eq 0 && test "$phone" -eq 0 && test "$web_status" -eq 0
