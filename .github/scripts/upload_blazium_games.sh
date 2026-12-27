#!/usr/bin/env bash
# Stage and upload Blazium Engine editors, export templates, and Blazium Hub
# installers to the blazium.games storefront (engine/blazium-engine) via
# chauffeur. Never prints secrets and never changes listing visibility.
set -euo pipefail

SCRIPT_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
CHAUFFEUR_BIN="${CHAUFFEUR_BIN:-chauffeur}"
ENGINE_DIR="${ENGINE_DIR:-}"
HUB_DIR="${HUB_DIR:-}"
ENGINE_VERSION="${ENGINE_VERSION:-}"
ENGINE_REFERENCE="${ENGINE_REFERENCE:-}"
GODOT_LINE="${GODOT_LINE:-}"
DEPLOY_CHANNEL="${DEPLOY_CHANNEL:-release}"
HUB_VERSION="${HUB_VERSION:-}"
HUB_CHANNEL="${HUB_CHANNEL:-stable}"
INCLUDE_EDITORS="${INCLUDE_EDITORS:-true}"
INCLUDE_TEMPLATES="${INCLUDE_TEMPLATES:-true}"
INCLUDE_HUB="${INCLUDE_HUB:-true}"
DRY_RUN="${DRY_RUN:-false}"
BUILD_TYPE="${BUILD_TYPE:-application}"
SUMMARY_FILE="${GITHUB_STEP_SUMMARY:-/dev/null}"

map_channel() {
  case "$1" in
    release) echo "stable" ;;
    prerelease) echo "beta" ;;
    nightly) echo "nightly" ;;
    *)
      echo "Error: unsupported deploy channel '$1' (expected release, prerelease, or nightly)." >&2
      exit 1
      ;;
  esac
}

if ! command -v "$CHAUFFEUR_BIN" >/dev/null 2>&1 && [ ! -x "$CHAUFFEUR_BIN" ]; then
  echo "Error: chauffeur executable not found: $CHAUFFEUR_BIN" >&2
  exit 1
fi

if [ "$DRY_RUN" != "true" ]; then
  if [ -z "${BLAZIUM_ACCESS_TOKEN:-}" ] || [ -z "${BLAZIUM_SECRET_KEY:-}" ]; then
    echo "Error: BLAZIUM_ACCESS_TOKEN and BLAZIUM_SECRET_KEY must be set in the environment." >&2
    exit 1
  fi
fi

WORK_ROOT=$(mktemp -d)
trap 'rm -rf "$WORK_ROOT"' EXIT

UPLOADED_COUNT=0

upload_staged_dir() {
  local staging_dir="$1"
  local version="$2"
  local os_name="$3"
  local arch="$4"
  local channel="$5"
  local title="$6"
  local description="$7"
  local app_id="${8:-}"
  local app_name="${9:-}"

  local external_id=""
  # Only packages that stamp the editor identity. Templates and Hub are
  # separate products. Android headset packages reuse the standard binary.
  case "$app_id" in
    ""|web-editor) external_id="${EDITOR_BUILD_ID:?missing editor commit}" ;;
    editor-mono) external_id="${EDITOR_BUILD_ID:?missing editor commit}.mono" ;;
  esac
  python3 "$SCRIPT_DIR/check_editor_identity.py" "$staging_dir" "$app_id" "$external_id"

  local meta_dir="${WORK_ROOT}/meta"
  rm -rf "$meta_dir"
  mkdir -p "$meta_dir"

  {
    echo "version: v1"
    echo "spec: build"
    echo "asset:"
    printf '  title: %s\n' "$(printf '%s' "$title" | jq -Rs .)"
    printf '  type: %s\n' "$(printf '%s' "$BUILD_TYPE" | jq -Rs .)"
    printf '  description: %s\n' "$(printf '%s' "$description" | jq -Rs .)"
    printf '  version: %s\n' "$(printf '%s' "$version" | jq -Rs .)"
    if [ -n "$app_id" ]; then
      echo "  app:"
      printf '    id: %s\n' "$(printf '%s' "$app_id" | jq -Rs .)"
      if [ -n "$app_name" ]; then
        printf '    name: %s\n' "$(printf '%s' "$app_name" | jq -Rs .)"
      fi
    fi
    echo "  platforms:"
    printf '    - os: %s\n' "$os_name"
    printf '      arch: %s\n' "$arch"
    printf '      channel: %s\n' "$channel"
  } > "${meta_dir}/build.yml"

  rm -f "${staging_dir}/addfiles.yml"

  local setfiles_args=(
    setfiles
    --files .
    --version "$version"
    --type "$BUILD_TYPE"
    --os "$os_name"
    --arch "$arch"
    --channel "$channel"
  )
  if [ -n "$app_id" ]; then
    setfiles_args+=(--app "$app_id")
    if [ -n "$app_name" ]; then
      setfiles_args+=(--app-name "$app_name")
    fi
  fi

  (cd "$staging_dir" && "$CHAUFFEUR_BIN" "${setfiles_args[@]}")

  local label="${app_id:-main} ${os_name}/${arch} (${channel}) v${version}"
  if [ "$DRY_RUN" = "true" ]; then
    echo "[dry-run] Validated specs for ${label}"
    echo "- [dry-run] **${app_id:-main}** (${os_name}/${arch}, channel \`${channel}\`, v\`${version}\`)" >> "$SUMMARY_FILE"
    UPLOADED_COUNT=$((UPLOADED_COUNT + 1))
    return 0
  fi

  # The files of a build are sent last, so a build that has files is complete.
  # A list that cannot be read stops the upload: a second copy is worse than none.
  local listed present
  listed=$("$CHAUFFEUR_BIN" builds list --version "$version" --os "$os_name" --arch "$arch" --channel "$channel" --page-size 100 --json)
  present=$(printf '%s' "$listed" | jq -rn --arg app "$app_id" \
    'input | if (.builds | type) != "array" then error("no list of builds") else . end
     | [.builds[] | select((.app // "") == $app and ((.files // []) | length) > 0)][0].build_id // empty')
  if [[ -n "$present" ]]; then
    echo "Already on blazium.games, not uploaded again: ${label}"
    echo "- **${app_id:-main}** (${os_name}/${arch}, channel \`${channel}\`, v\`${version}\`): already there, not uploaded again" >> "$SUMMARY_FILE"
    UPLOADED_COUNT=$((UPLOADED_COUNT + 1))
    return 0
  fi

  echo "Registering build for ${label}..."
  local build_json
  local -a args=(build --asset "${meta_dir}/build.yml" --json)
  if [[ -n "$external_id" ]]; then args+=(--external-id "$external_id"); fi
  build_json=$("$CHAUFFEUR_BIN" "${args[@]}")
  local build_id
  build_id=$(printf '%s' "$build_json" | jq -r '.builds[0].build_id // empty')
  if [ -z "$build_id" ]; then
    echo "Error: chauffeur build did not return a build_id for ${label}" >&2
    exit 1
  fi

  # The private symbol association always uses the existing registered build UID.
  # A standalone template archive can contain multiple OSes and architectures.
  case "${app_id}:${os_name}" in
    :windows|:linux|:macos|editor-mono:windows|editor-mono:linux|editor-mono:macos|export-templates:any|export-templates-mono:any)
      BLAZIUM_GAMES_BUILD_ID="$build_id" python3 .github/actions/official-symbols/official_symbols.py publish \
        --binary "$staging_dir" --bundles "${NATIVE_SYMBOL_BUNDLES:?missing native symbol bundles}"
      ;;
  esac
  if [[ -n "$external_id" ]]; then
    # No events are written. A fallback match would hide a broken upload.
    local response status
    response=$(curl -fsS --max-time 30 -w '\n%{http_code}' \
      -H "X-App-Id: 5372c6e5-68ec-4251-938b-16b21258f34c" -H "X-Build-Id: $external_id" \
      -H "Content-Type: application/json" --data-binary "$(jq -cn --arg os "$os_name" --arg arch "$arch" --arg channel "$channel" \
        '{events:[], os:$os, arch:$arch, channel:$channel}')" \
      https://api.blazium.online/api/v1/public/events)
    status="${response##*$'\n'}"
    if [[ "$status" != 202 ]] || ! jq -e --arg expected "$build_id" \
      '.ok == true and .count == 0 and .unregistered == false and .build_id == $expected' \
      <<<"${response%$'\n'*}" >/dev/null; then
      echo "::error::Build identity check failed for $os_name/$arch on $channel (HTTP $status)" >&2
      exit 1
    fi
    echo "Verified telemetry build for $os_name/$arch on $channel"
  fi

  echo "Uploading files for ${label}..."
  local files_json
  files_json=$(cd "$staging_dir" && "$CHAUFFEUR_BIN" addfiles --asset addfiles.yml --json)
  local file_uid checksum
  file_uid=$(printf '%s' "$files_json" | jq -r '.builds[0].file_uid // empty')
  checksum=$(printf '%s' "$files_json" | jq -r '.builds[0].checksum // empty')

  if [[ -z "$file_uid" || ! "$checksum" =~ ^[[:xdigit:]]{64}$ ]]; then
    echo "::error::Missing file receipt for $os_name/$arch" >&2
    exit 1
  fi
  rm -f "${staging_dir}/addfiles.yml"

  echo "- **${app_id:-main}** (${os_name}/${arch}, channel \`${channel}\`, v\`${version}\`): verified build and file, sha256 \`${checksum}\`" >> "$SUMMARY_FILE"
  UPLOADED_COUNT=$((UPLOADED_COUNT + 1))
}

upload_zip_extracted() {
  local zip_path="$1"
  local version="$2"
  local os_name="$3"
  local arch="$4"
  local channel="$5"
  local title="$6"
  local description="$7"
  local app_id="${8:-}"
  local app_name="${9:-}"

  if [ ! -f "$zip_path" ]; then
    echo "Notice: artifact not present, skipping: $(basename "$zip_path")"
    return 0
  fi

  local stage="${WORK_ROOT}/stage_$(basename "$zip_path" .zip)"
  rm -rf "$stage"
  mkdir -p "$stage"
  unzip -q "$zip_path" -d "$stage"

  upload_staged_dir "$stage" "$version" "$os_name" "$arch" "$channel" "$title" "$description" "$app_id" "$app_name"
  rm -rf "$stage"
}

upload_raw_files() {
  local stage_name="$1"
  local version="$2"
  local os_name="$3"
  local arch="$4"
  local channel="$5"
  local title="$6"
  local description="$7"
  local app_id="$8"
  local app_name="$9"
  shift 9

  local stage="${WORK_ROOT}/stage_${stage_name}"
  rm -rf "$stage"
  mkdir -p "$stage"

  local copied=0
  for src in "$@"; do
    if [ -f "$src" ]; then
      cp "$src" "$stage/"
      copied=$((copied + 1))
    fi
  done

  if [ "$copied" -eq 0 ]; then
    echo "Notice: no files present for ${stage_name}, skipping."
    return 0
  fi

  upload_staged_dir "$stage" "$version" "$os_name" "$arch" "$channel" "$title" "$description" "$app_id" "$app_name"
  rm -rf "$stage"
}

STORE_CHANNEL=$(map_channel "$DEPLOY_CHANNEL")
LINE_LABEL=""
if [ -n "$GODOT_LINE" ]; then
  LINE_LABEL=" (Godot ${GODOT_LINE} line)"
elif [ -n "$ENGINE_REFERENCE" ]; then
  LINE_LABEL=" (${ENGINE_REFERENCE})"
fi

echo "### blazium.games Storefront Upload Summary${LINE_LABEL}" >> "$SUMMARY_FILE"

if [ "$INCLUDE_EDITORS" = "true" ]; then
  if [ -z "$ENGINE_DIR" ] || [ -z "$ENGINE_VERSION" ]; then
    echo "Error: ENGINE_DIR and ENGINE_VERSION are required when INCLUDE_EDITORS=true." >&2
    exit 1
  fi

  BASE="BlaziumEditor_v${ENGINE_VERSION}"
  EDITOR_TITLE="Blazium Engine v${ENGINE_VERSION}"
  EDITOR_DESC="Blazium Engine v${ENGINE_VERSION}${LINE_LABEL} (${STORE_CHANNEL}) editor build."
  MONO_DESC="Blazium Engine v${ENGINE_VERSION}${LINE_LABEL} (${STORE_CHANNEL}) .NET editor build."
  BEFORE_EDITORS="$UPLOADED_COUNT"

  # Main app: standard Blazium Engine Editor builds
  upload_zip_extracted "${ENGINE_DIR}/${BASE}_windows.64bit.zip" "$ENGINE_VERSION" windows x86_64 "$STORE_CHANNEL" "$EDITOR_TITLE" "$EDITOR_DESC" "" ""
  upload_zip_extracted "${ENGINE_DIR}/${BASE}_windows.32bit.zip" "$ENGINE_VERSION" windows x86 "$STORE_CHANNEL" "$EDITOR_TITLE" "$EDITOR_DESC" "" ""
  upload_zip_extracted "${ENGINE_DIR}/${BASE}_windows.arm64.zip" "$ENGINE_VERSION" windows arm64 "$STORE_CHANNEL" "$EDITOR_TITLE" "$EDITOR_DESC" "" ""
  upload_zip_extracted "${ENGINE_DIR}/${BASE}_linux.x86_64.zip" "$ENGINE_VERSION" linux x86_64 "$STORE_CHANNEL" "$EDITOR_TITLE" "$EDITOR_DESC" "" ""
  upload_zip_extracted "${ENGINE_DIR}/${BASE}_linux.x86_32.zip" "$ENGINE_VERSION" linux x86 "$STORE_CHANNEL" "$EDITOR_TITLE" "$EDITOR_DESC" "" ""
  upload_zip_extracted "${ENGINE_DIR}/${BASE}_macos.zip" "$ENGINE_VERSION" macos universal "$STORE_CHANNEL" "$EDITOR_TITLE" "$EDITOR_DESC" "" ""
  upload_zip_extracted "${ENGINE_DIR}/${BASE}_android.zip" "$ENGINE_VERSION" android universal "$STORE_CHANNEL" "$EDITOR_TITLE" "$EDITOR_DESC" "" ""

  # .NET (Mono) Editor builds
  upload_zip_extracted "${ENGINE_DIR}/${BASE}_windows.mono.64bit.zip" "$ENGINE_VERSION" windows x86_64 "$STORE_CHANNEL" "$EDITOR_TITLE (.NET)" "$MONO_DESC" "editor-mono" "Blazium Engine Editor (.NET)"
  upload_zip_extracted "${ENGINE_DIR}/${BASE}_windows.mono.32bit.zip" "$ENGINE_VERSION" windows x86 "$STORE_CHANNEL" "$EDITOR_TITLE (.NET)" "$MONO_DESC" "editor-mono" "Blazium Engine Editor (.NET)"
  upload_zip_extracted "${ENGINE_DIR}/${BASE}_windows.mono.arm64.zip" "$ENGINE_VERSION" windows arm64 "$STORE_CHANNEL" "$EDITOR_TITLE (.NET)" "$MONO_DESC" "editor-mono" "Blazium Engine Editor (.NET)"
  upload_zip_extracted "${ENGINE_DIR}/${BASE}_linux.mono.x86_64.zip" "$ENGINE_VERSION" linux x86_64 "$STORE_CHANNEL" "$EDITOR_TITLE (.NET)" "$MONO_DESC" "editor-mono" "Blazium Engine Editor (.NET)"
  upload_zip_extracted "${ENGINE_DIR}/${BASE}_linux.mono.x86_32.zip" "$ENGINE_VERSION" linux x86 "$STORE_CHANNEL" "$EDITOR_TITLE (.NET)" "$MONO_DESC" "editor-mono" "Blazium Engine Editor (.NET)"
  upload_zip_extracted "${ENGINE_DIR}/${BASE}_macos.mono.zip" "$ENGINE_VERSION" macos universal "$STORE_CHANNEL" "$EDITOR_TITLE (.NET)" "$MONO_DESC" "editor-mono" "Blazium Engine Editor (.NET)"

  # XR Android Editor builds
  upload_zip_extracted "${ENGINE_DIR}/${BASE}_android.meta.zip" "$ENGINE_VERSION" android universal "$STORE_CHANNEL" "$EDITOR_TITLE (Meta Quest)" "Blazium Engine v${ENGINE_VERSION} (${STORE_CHANNEL}) editor build for Meta Quest." "editor-meta" "Blazium Engine Editor (Meta Quest)"
  upload_zip_extracted "${ENGINE_DIR}/${BASE}_android.pico.zip" "$ENGINE_VERSION" android universal "$STORE_CHANNEL" "$EDITOR_TITLE (PICO)" "Blazium Engine v${ENGINE_VERSION} (${STORE_CHANNEL}) editor build for PICO." "editor-pico" "Blazium Engine Editor (PICO)"

  # Self-hostable Web Editor archive (os=any so it is downloadable as an application archive)
  upload_zip_extracted "${ENGINE_DIR}/${BASE}_web.zip" "$ENGINE_VERSION" any wasm32 "$STORE_CHANNEL" "$EDITOR_TITLE (Web Editor)" "Blazium Engine v${ENGINE_VERSION} (${STORE_CHANNEL}) self-hostable web editor archive." "web-editor" "Blazium Engine Web Editor"

  if [ "$UPLOADED_COUNT" -eq "$BEFORE_EDITORS" ]; then
    echo "Error: INCLUDE_EDITORS=true but no editor archives were found in ${ENGINE_DIR} for v${ENGINE_VERSION}." >&2
    exit 1
  fi
fi

if [ "$INCLUDE_TEMPLATES" = "true" ]; then
  if [ -z "$ENGINE_DIR" ] || [ -z "$ENGINE_VERSION" ]; then
    echo "Error: ENGINE_DIR and ENGINE_VERSION are required when INCLUDE_TEMPLATES=true." >&2
    exit 1
  fi

  TPL_BASE="Blazium_v${ENGINE_VERSION}"
  BEFORE_TEMPLATES="$UPLOADED_COUNT"

  upload_raw_files "export_templates" "$ENGINE_VERSION" any universal "$STORE_CHANNEL" \
    "Blazium Engine v${ENGINE_VERSION} Export Templates" \
    "Blazium Engine v${ENGINE_VERSION} (${STORE_CHANNEL}) export templates (.tpz)." \
    "export-templates" "Blazium Engine Export Templates" \
    "${ENGINE_DIR}/${TPL_BASE}_export_templates.tpz"

  upload_raw_files "export_templates_mono" "$ENGINE_VERSION" any universal "$STORE_CHANNEL" \
    "Blazium Engine v${ENGINE_VERSION} Export Templates (.NET)" \
    "Blazium Engine v${ENGINE_VERSION} (${STORE_CHANNEL}) .NET export templates (.tpz)." \
    "export-templates-mono" "Blazium Engine Export Templates (.NET)" \
    "${ENGINE_DIR}/${TPL_BASE}_mono_export_templates.tpz"

  if [ "$UPLOADED_COUNT" -eq "$BEFORE_TEMPLATES" ]; then
    echo "Error: INCLUDE_TEMPLATES=true but no export template .tpz files were found in ${ENGINE_DIR} for v${ENGINE_VERSION}." >&2
    exit 1
  fi
fi

if [ "$INCLUDE_HUB" = "true" ]; then
  if [ -z "$HUB_DIR" ] || [ -z "$HUB_VERSION" ]; then
    echo "Error: HUB_DIR and HUB_VERSION are required when INCLUDE_HUB=true." >&2
    exit 1
  fi

  HUB_TITLE="Blazium Hub v${HUB_VERSION}"
  HUB_DESC="Blazium Hub v${HUB_VERSION} desktop installer for managing Blazium Engine installations and projects."
  BEFORE_HUB="$UPLOADED_COUNT"

  upload_raw_files "hub_win_x64" "$HUB_VERSION" windows x86_64 "$HUB_CHANNEL" \
    "$HUB_TITLE" "$HUB_DESC" "hub" "Blazium Hub Installer" \
    "${HUB_DIR}/BlaziumHub-Setup-${HUB_VERSION}-x86_64.exe"

  upload_raw_files "hub_win_x86" "$HUB_VERSION" windows x86 "$HUB_CHANNEL" \
    "$HUB_TITLE" "$HUB_DESC" "hub" "Blazium Hub Installer" \
    "${HUB_DIR}/BlaziumHub-Setup-${HUB_VERSION}-x86_32.exe"

  upload_raw_files "hub_linux_x64" "$HUB_VERSION" linux x86_64 "$HUB_CHANNEL" \
    "$HUB_TITLE" "$HUB_DESC" "hub" "Blazium Hub Installer" \
    "${HUB_DIR}/blazium-hub_${HUB_VERSION}_amd64.deb" \
    "${HUB_DIR}/blazium-hub_${HUB_VERSION}_amd64.deb.sig"

  upload_raw_files "hub_linux_x86" "$HUB_VERSION" linux x86 "$HUB_CHANNEL" \
    "$HUB_TITLE" "$HUB_DESC" "hub" "Blazium Hub Installer" \
    "${HUB_DIR}/blazium-hub_${HUB_VERSION}_i386.deb" \
    "${HUB_DIR}/blazium-hub_${HUB_VERSION}_i386.deb.sig"

  if [ "$UPLOADED_COUNT" -eq "$BEFORE_HUB" ]; then
    echo "Error: INCLUDE_HUB=true but no Blazium Hub installer artifacts were found in ${HUB_DIR} for v${HUB_VERSION}." >&2
    exit 1
  fi
fi

echo "Completed blazium.games deploy: ${UPLOADED_COUNT} build(s) processed."
