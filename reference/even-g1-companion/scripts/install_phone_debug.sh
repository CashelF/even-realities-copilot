#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
APP_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
REPO_ROOT="$(cd "$APP_DIR/../.." && pwd)"

: "${ADB:=adb}"
: "${BACKEND_HOST:=127.0.0.1}"
: "${BACKEND_PORT:=8765}"
: "${AUTH_TOKEN:=change-me}"
: "${PACKAGE_ID:=com.eddie.evencompanion}"
: "${RESET_APP_DATA:=false}"
: "${BUILD_APK:=true}"

health_url="http://${BACKEND_HOST}:${BACKEND_PORT}/health"
apk_path="$APP_DIR/build/app/outputs/flutter-apk/app-debug.apk"

if ! command -v "$ADB" >/dev/null 2>&1; then
  echo "adb is not on PATH. Install Android platform-tools or set ADB=/path/to/adb." >&2
  exit 1
fi

if ! curl -fsS --max-time 5 -H "Authorization: Bearer ${AUTH_TOKEN}" "$health_url" >/dev/null; then
  echo "backend health check failed at $health_url" >&2
  echo "start it from desktop_context_assistant with: ./scripts/run_local_stack.sh" >&2
  exit 1
fi

devices="$("$ADB" devices | awk 'NR > 1 && $2 == "device" { print $1 }')"
if [[ -z "$devices" ]]; then
  "$ADB" devices -l || true
  cat >&2 <<'EOF'
No authorized Android device is visible to adb.

On the phone:
  1. Enable Developer options.
  2. Enable USB debugging.
  3. Replug USB and accept the RSA debugging prompt.

If this is WSL and the phone is attached to Windows, attach the USB device to
WSL with usbipd from an elevated Windows terminal, or run this script from the
environment whose adb can see the phone.
EOF
  exit 1
fi

device_count="$(printf '%s\n' "$devices" | sed '/^$/d' | wc -l)"
if [[ "$device_count" -gt 1 && -z "${ANDROID_SERIAL:-}" ]]; then
  echo "multiple devices are connected; set ANDROID_SERIAL to one of:" >&2
  printf '%s\n' "$devices" >&2
  exit 1
fi

if [[ "$BUILD_APK" == "true" ]]; then
  (cd "$APP_DIR" && flutter build apk --debug)
fi

if [[ ! -f "$apk_path" ]]; then
  echo "APK not found: $apk_path" >&2
  exit 1
fi

"$ADB" reverse "tcp:${BACKEND_PORT}" "tcp:${BACKEND_PORT}" >/dev/null
echo "adb reverse is set: phone http://127.0.0.1:${BACKEND_PORT} -> desktop ${BACKEND_HOST}:${BACKEND_PORT}"

"$ADB" install -r "$apk_path"

if [[ "$RESET_APP_DATA" == "true" ]]; then
  "$ADB" shell pm clear "$PACKAGE_ID" >/dev/null
  echo "cleared app data for $PACKAGE_ID"
fi

"$ADB" shell monkey -p "$PACKAGE_ID" -c android.intent.category.LAUNCHER 1 >/dev/null

cat <<EOF

Phone debug install is done.

In the app:
  Settings -> Context Scout -> Use USB defaults -> Test connection

USB backend URL in the app:
  http://127.0.0.1:${BACKEND_PORT}

Tailscale backend URL still works when unplugged:
  http://100.76.206.71:${BACKEND_PORT}

To preserve this USB route after unplug/replug, rerun:
  adb reverse tcp:${BACKEND_PORT} tcp:${BACKEND_PORT}
EOF
