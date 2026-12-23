#!/usr/bin/env bash
# Neo-RX installer (written for Debian 13).
#
# Downloads the repository archive (no git needed), creates a virtualenv, and
# installs the packages from the extracted source in editable mode. System
# packages are installed with apt only after asking. ADS-B reception (a decoder
# and live map) is set up only if asked for.
#
# Works both from a file and piped: curl -fsSL <url>/install.sh | bash

# Re-run under bash if started with another shell. This must come before any
# bash-only syntax, including "set -o pipefail".
if [ -z "${BASH_VERSION:-}" ]; then
  if [ -f "$0" ] && command -v bash >/dev/null 2>&1; then
    exec bash "$0" "$@"
  fi
  echo "Please run this installer with bash." >&2
  exit 1
fi

set -euo pipefail

REPO_URL=https://github.com/chevybowtie/NESDR-Smart-v5-APRS-iGate
# Release asset published by CI, with the master branch archive as a fallback.
RELEASE_ASSET_URL=$REPO_URL/releases/download/master-latest/repo-master.tar.gz
BRANCH_ARCHIVE_URL=$REPO_URL/archive/refs/heads/master.tar.gz

# wiedehopf's script builds readsb with RTL-SDR support and installs tar1090.
READSB_SCRIPT_URL=https://raw.githubusercontent.com/wiedehopf/adsb-scripts/master/readsb-install.sh
READSB_CONFIG=${READSB_CONFIG:-/etc/default/readsb}
TAR1090_DIR=${TAR1090_DIR:-/usr/local/share/tar1090}
MAP_URL=http://localhost/tar1090/

TARGET_DIR=${TARGET_DIR:-$HOME/.local/share/neo-rx}
DRY_RUN=0
ASSUME_YES=0
WORK_DIR=""
ADSB=0         # 1 if --adsb or --adsb-device asked for ADS-B reception
ADSB_DEVICE="" # the --adsb-device value
ADSB_SDR=""    # the SDR readsb will be told to open, if one was chosen
ADSB_RESULT="" # "ready" or "incomplete" once ADS-B setup has been attempted
ARCHIVE=""     # the --archive value: a file or URL to install instead of the release

usage() {
  cat <<EOF
Usage: install.sh [--dry-run] [--yes] [--adsb] [--adsb-device SERIAL]
                  [--target-dir PATH] [--archive FILE|URL]

Options:
  --dry-run          Show what would be done without changing anything.
  --yes              Answer yes to every question (installs packages with sudo).
                     This does not include ADS-B reception; add --adsb.
  --adsb             Set up ADS-B reception: the readsb decoder and the
                     tar1090 map. Runs a third-party script as root.
  --adsb-device SERIAL
                     RTL-SDR for ADS-B (serial number or index). Implies --adsb.
  --target-dir PATH  Directory to install into
                     (default: ~/.local/share/neo-rx).
  --archive FILE|URL
                     Install this .tar.gz of the project (a file, or an http or
                     https URL) instead of the current release. Use it only to
                     install a version other than the current release, such as
                     an older one; it is never needed otherwise. It must be an
                     archive you trust. If it cannot be read, Neo-RX is not
                     installed or changed; there is no fallback to the current
                     release.

When piping from curl, pass options after "bash -s --".
EOF
}

# -- Output and commands ------------------------------------------------------

paint() { # colour-code text
  if [ -t 1 ] && [ -z "${NO_COLOR:-}" ] && [ "${TERM:-dumb}" != "dumb" ]; then
    printf '\033[%sm%s\033[0m\n' "$1" "$2"
  else
    printf '%s\n' "$2"
  fi
}

info() { paint 36 "$*"; }
success() { paint 32 "$*"; }
warn() { paint 33 "$*" >&2; }
die() {
  paint 31 "Error: $*" >&2
  exit 1
}

# Print a command, then run it unless this is a dry run. Arguments are passed
# through exactly, so paths containing spaces work.
run() {
  local shown
  printf -v shown '%q ' "$@"
  if [ "$DRY_RUN" -eq 1 ]; then
    paint 33 "DRY RUN: ${shown% }"
    return 0
  fi
  paint 32 "+ ${shown% }"
  "$@"
}

have() { command -v "$1" >/dev/null 2>&1; }

has_terminal() { { : </dev/tty >/dev/tty; } 2>/dev/null; }

# A serial number or index that is safe to write into a configuration file.
valid_sdr() { [[ $1 =~ ^[A-Za-z0-9._-]+$ ]]; }

# Ask a yes/no question; the default is no. The answer is read from the
# terminal, never from standard input, which holds this script when piped.
ask() {
  local question=$1 reply=""
  if [ "$ASSUME_YES" -eq 1 ]; then
    info "$question [y/N]: yes (--yes)"
    return 0
  fi
  if ! has_terminal; then
    info "$question [y/N]: no (no terminal to ask on)"
    return 1
  fi
  printf '%s [y/N]: ' "$question" >/dev/tty
  IFS= read -r reply </dev/tty || reply=""
  case "$reply" in
    [Yy] | [Yy][Ee][Ss]) return 0 ;;
    *) return 1 ;;
  esac
}

# -- Steps ----------------------------------------------------------------------

parse_args() {
  while [ "$#" -gt 0 ]; do
    case "$1" in
      --dry-run) DRY_RUN=1 ;;
      --yes) ASSUME_YES=1 ;;
      --adsb) ADSB=1 ;;
      --adsb-device)
        if [ "$#" -lt 2 ] || [[ $2 == -* ]] || ! valid_sdr "$2"; then
          echo "--adsb-device needs a serial number or index" >&2
          exit 2
        fi
        ADSB=1
        ADSB_DEVICE=$2
        shift
        ;;
      --archive)
        if [ "$#" -lt 2 ] || [ -z "$2" ] || [[ $2 == --* ]]; then
          echo "--archive needs a file or URL" >&2
          exit 2
        fi
        ARCHIVE=$2
        shift
        ;;
      --target-dir)
        if [ "$#" -lt 2 ] || [ -z "$2" ] || [[ $2 == --* ]]; then
          echo "--target-dir needs a path" >&2
          exit 2
        fi
        TARGET_DIR=$2
        shift
        ;;
      -h | --help)
        usage
        exit 0
        ;;
      *)
        echo "Unknown argument: $1" >&2
        usage >&2
        exit 2
        ;;
    esac
    shift
  done
}

# True if the directory holds an extracted copy of this project.
is_neo_rx_source() {
  [ -d "$1/src/neo_core" ] ||
    grep -qs '^name *= *"neo-rx"' "$1/pyproject.toml"
}

# True if the --archive value is a web address rather than a file.
archive_is_url() { [[ $ARCHIVE == http://* || $ARCHIVE == https://* ]]; }

# Stop before changing anything if --archive names a file that is not there.
check_archive() {
  [ -n "$ARCHIVE" ] || return 0
  if ! archive_is_url && [ ! -f "$ARCHIVE" ]; then
    echo "--archive: no such file: $ARCHIVE" >&2
    exit 2
  fi
}

# Make the target absolute, and refuse one holding files we did not create.
check_target() {
  [[ $TARGET_DIR == /* ]] || TARGET_DIR=$PWD/$TARGET_DIR
  [ "$TARGET_DIR" != "/" ] || die "refusing to install into /"
  local source_dir=$TARGET_DIR/extracted
  if is_neo_rx_source "$source_dir"; then
    return 0
  fi
  if [ -e "$source_dir" ] && [ -n "$(ls -A "$source_dir" 2>/dev/null)" ]; then
    die "$source_dir exists and is not a Neo-RX source tree; choose another --target-dir"
  fi
  if [ -e "$TARGET_DIR/.venv" ]; then
    die "$TARGET_DIR already has a .venv this installer did not create; choose another --target-dir"
  fi
}

apt_install() {
  if ! have apt-get; then
    warn "apt-get not found. Install these packages yourself: $*"
    return 1
  fi
  if ! have sudo; then
    warn "sudo not found. As root, run: apt-get update && apt-get install -y $*"
    return 1
  fi
  run sudo apt-get update </dev/null &&
    run sudo apt-get install -y "$@" </dev/null
}

install_required_packages() {
  local missing=()
  if ! have python3; then
    missing+=(python3 python3-venv)
  elif ! python3 -c 'import ensurepip, venv' >/dev/null 2>&1; then
    missing+=(python3-venv)
  fi
  have curl || missing+=(curl)
  have tar || missing+=(tar)
  [ "${#missing[@]}" -gt 0 ] || return 0

  info "Required system packages are missing: ${missing[*]}"
  if ask "Install them with sudo apt-get?" && apt_install "${missing[@]}"; then
    return 0
  fi
  if [ "$DRY_RUN" -eq 1 ]; then
    warn "A real run would stop here without: ${missing[*]}"
    return 0
  fi
  die "install ${missing[*]} and run this installer again"
}

check_python_version() {
  have python3 || return 0 # only possible in a dry run
  python3 -c 'import sys; sys.exit(sys.version_info < (3, 11))' ||
    die "Neo-RX needs Python 3.11 or newer"
}

offer_radio_tools() {
  local missing=()
  have rtl_fm || missing+=(rtl-sdr)
  have direwolf || missing+=(direwolf)
  if [ "${#missing[@]}" -eq 0 ]; then
    info "Radio tools (rtl-sdr, direwolf) are already installed."
    return 0
  fi
  if ask "Install radio tools (${missing[*]}) with sudo apt-get?"; then
    apt_install "${missing[@]}" ||
      warn "Radio tools were not installed; continuing without them."
  else
    warn "Skipping radio tools. To install later: sudo apt-get install ${missing[*]}"
  fi
}

# Download and unpack the archive, leaving the project root in SOURCE_ROOT.
fetch_source() {
  if [ "$DRY_RUN" -eq 1 ]; then
    if [ -z "$ARCHIVE" ]; then
      run curl -fL -o '<temporary file>' "$RELEASE_ASSET_URL"
      info "(falling back to $BRANCH_ARCHIVE_URL)"
    elif archive_is_url; then
      run curl -fL -o '<temporary file>' "$ARCHIVE"
    else
      run cp -- "$ARCHIVE" '<temporary file>'
    fi
    SOURCE_ROOT='<extracted archive>'
    return 0
  fi
  WORK_DIR=$(mktemp -d)
  trap 'rm -rf "$WORK_DIR"' EXIT
  local archive=$WORK_DIR/archive.tar.gz unpacked=$WORK_DIR/unpacked candidate
  if [ -n "$ARCHIVE" ]; then
    info "Installing from $ARCHIVE, not the current release."
    if archive_is_url; then
      run curl -fL -o "$archive" "$ARCHIVE" || die "could not download $ARCHIVE"
    else
      run cp -- "$ARCHIVE" "$archive" || die "could not read $ARCHIVE"
    fi
  elif ! run curl -fL -o "$archive" "$RELEASE_ASSET_URL"; then
    warn "Release asset not available; using the branch archive."
    run curl -fL -o "$archive" "$BRANCH_ARCHIVE_URL" ||
      die "could not download Neo-RX"
  fi
  mkdir -p "$unpacked"
  run tar -xzf "$archive" -C "$unpacked"
  # The release asset has no top-level folder; the branch archive has one.
  for candidate in "$unpacked" "$unpacked"/*; do
    if [ -f "$candidate/pyproject.toml" ] && is_neo_rx_source "$candidate"; then
      SOURCE_ROOT=$candidate
      return 0
    fi
  done
  die "the downloaded archive does not contain Neo-RX"
}

# Replace the installed source completely, so removed files do not linger.
install_source() {
  local destination=$TARGET_DIR/extracted staged=$TARGET_DIR/extracted.new
  run mkdir -p "$TARGET_DIR"
  run rm -rf "$staged"
  run cp -a "$SOURCE_ROOT/." "$staged"
  run rm -rf "$destination"
  run mv "$staged" "$destination"
}

install_packages() {
  local venv=$TARGET_DIR/.venv source_dir=$TARGET_DIR/extracted
  local python=$venv/bin/python package requirements=()
  run python3 -m venv "$venv"
  run "$python" -m pip install --upgrade pip setuptools wheel </dev/null
  if [ "$DRY_RUN" -eq 1 ]; then
    run "$python" -m pip install -e "$source_dir/src/<each package>" -e "$source_dir"
    return 0
  fi
  # Installed in one command so pip resolves the local packages together.
  for package in "$source_dir"/src/*/; do
    if [ -f "${package}pyproject.toml" ]; then
      requirements+=(-e "${package%/}")
    fi
  done
  run "$python" -m pip install "${requirements[@]}" -e "$source_dir" </dev/null
  run "$venv/bin/neo-rx" --version
}

# -- ADS-B reception ------------------------------------------------------------
# These functions are called where "set -e" does not apply, so each command
# that matters is checked explicitly.

describe_adsb() {
  cat <<EOF

ADS-B reception needs a decoder. Setting one up runs a third-party script as
root, from $READSB_SCRIPT_URL
The script:
  - installs build tools and builds readsb with RTL-SDR support
  - installs the tar1090 map and, unless nginx is present, the lighttpd web server
  - removes any dump1090 packages
  - points fr24feed and rbfeeder, if installed, at readsb
This installer first removes the distribution's readsb package, if present, and
afterwards sets readsb to use your SDR.
EOF
}

# True if the installed readsb can use an RTL-SDR. --help only prints text.
readsb_has_rtlsdr() {
  local help pattern='--device-type[ =]rtlsdr'
  have readsb || return 1
  help=$(readsb --help 2>&1 </dev/null) || true
  [[ $help =~ $pattern ]]
}

distro_readsb_installed() {
  have dpkg-query || return 1
  [[ $(dpkg-query -W -f='${Status}' readsb 2>/dev/null) == "install ok installed" ]]
}

# True if something other than lighttpd is listening on port 80.
other_web_server() {
  have ss || return 1
  [ -n "$(ss -H -l -t -n 'sport = :80' 2>/dev/null)" ] || return 1
  ! { have systemctl && systemctl is-active --quiet lighttpd; }
}

install_decoder() {
  if readsb_has_rtlsdr && [ -d "$TAR1090_DIR" ]; then
    info "readsb with RTL-SDR support and the tar1090 map are already installed."
    return 0
  fi
  if ! have apt-get || ! have sudo; then
    warn "ADS-B setup needs apt-get and sudo."
    return 1
  fi
  if other_web_server; then
    warn "Another web server is using port 80, so the map's web server could not start."
    warn "If you do not need Apache: sudo systemctl disable --now apache2"
    warn "Then run the installer again with --adsb."
    return 1
  fi
  if have nginx; then
    warn "nginx is installed, so you will need to add the map to it; the script shows how."
  fi

  local script='<temporary file>'
  [ "$DRY_RUN" -eq 1 ] || script=$WORK_DIR/readsb-install.sh
  if ! run curl -fL -o "$script" "$READSB_SCRIPT_URL"; then
    warn "Could not download the readsb install script."
    return 1
  fi
  # The script downloads the map's installer with wget.
  have wget || apt_install wget || return 1
  # Left installed, a later package upgrade would overwrite the new build.
  if distro_readsb_installed; then
    run sudo apt-get remove -y readsb </dev/null || return 1
  fi
  if ! run sudo bash "$script" </dev/null; then
    warn "The readsb install script failed."
    return 1
  fi
  if [ "$DRY_RUN" -eq 0 ] && ! readsb_has_rtlsdr; then
    warn "readsb still has no RTL-SDR support."
    return 1
  fi
}

# Set ADSB_SDR to the SDR readsb should open, or leave it empty to keep
# readsb's current choice.
choose_adsb_sdr() {
  ADSB_SDR=$ADSB_DEVICE
  [ -z "$ADSB_SDR" ] || return 0

  local listing="" line serials=() pattern='^[[:space:]]*[0-9]+:.*SN: ([^[:space:]]+)'
  if have rtl_test; then
    # Naming a device that does not exist lists them all without opening any.
    listing=$(rtl_test -d neo-rx-list 2>&1 </dev/null) || true
  fi
  while IFS= read -r line; do
    if [[ $line =~ $pattern ]]; then
      serials+=("${BASH_REMATCH[1]}")
    fi
  done <<<"$listing"

  if [ "${#serials[@]}" -eq 1 ]; then
    ADSB_SDR=${serials[0]}
    info "Using the only RTL-SDR found for ADS-B: $ADSB_SDR"
  elif [ "$ASSUME_YES" -eq 0 ] && has_terminal; then
    printf '%s\n' "$listing" >/dev/tty
    printf 'Serial number of the SDR for ADS-B (Enter to leave unchanged): ' >/dev/tty
    IFS= read -r ADSB_SDR </dev/tty || ADSB_SDR=""
  else
    info "No single RTL-SDR to choose for ADS-B; name one with --adsb-device."
  fi
  if [ -n "$ADSB_SDR" ] && ! valid_sdr "$ADSB_SDR"; then
    warn "Not a serial number or index: $ADSB_SDR"
    ADSB_SDR=""
  fi
}

# Print RECEIVER_OPTIONS ($2) with --device-type rtlsdr first, replacing any
# device type and, if a device ($1) is given, any device.
receiver_options() {
  local device=$1 words=() result=(--device-type rtlsdr) i
  [ -z "$device" ] || result+=(--device "$device")
  read -r -a words <<<"$2"
  for ((i = 0; i < ${#words[@]}; i++)); do
    case "${words[i]}" in
      --device-type) i=$((i + 1)) ;;
      --device-type=*) ;;
      --device)
        if [ -n "$device" ]; then
          i=$((i + 1))
        else
          result+=("${words[i]}")
        fi
        ;;
      --device=*) [ -n "$device" ] || result+=("${words[i]}") ;;
      *) result+=("${words[i]}") ;;
    esac
  done
  printf '%s\n' "${result[*]}"
}

set_readsb_options() {
  local wanted="--device-type rtlsdr${ADSB_SDR:+ --device $ADSB_SDR}"
  if [ "$DRY_RUN" -eq 1 ]; then
    paint 33 "DRY RUN: set $wanted in RECEIVER_OPTIONS in $READSB_CONFIG"
    return 0
  fi
  local line replacement found=0 changed=0 updated=$WORK_DIR/readsb.default
  local pattern='^RECEIVER_OPTIONS="([^"]*)"[[:space:]]*$'
  if [ -r "$READSB_CONFIG" ]; then
    : >"$updated"
    while IFS= read -r line || [ -n "$line" ]; do
      if [[ $line =~ $pattern ]]; then
        found=1
        replacement="RECEIVER_OPTIONS=\"$(receiver_options "$ADSB_SDR" "${BASH_REMATCH[1]}")\""
        [ "$replacement" = "$line" ] || changed=1
        line=$replacement
      fi
      printf '%s\n' "$line" >>"$updated"
    done <"$READSB_CONFIG"
  fi
  if [ "$found" -eq 0 ]; then
    warn "Could not edit $READSB_CONFIG; set $wanted in RECEIVER_OPTIONS yourself."
    return 1
  fi
  [ "$changed" -eq 1 ] || return 0
  # Keep the first backup, which holds the settings from before any change.
  if [ ! -e "$READSB_CONFIG.neo-rx.bak" ]; then
    run sudo cp -p "$READSB_CONFIG" "$READSB_CONFIG.neo-rx.bak" </dev/null || return 1
  fi
  run sudo cp "$updated" "$READSB_CONFIG" </dev/null
}

# Record the choice for "neo-rx adsb diagnostics" to check against.
save_adsb_sdr() {
  [ -n "$ADSB_SDR" ] || return 0
  run "$TARGET_DIR/.venv/bin/neo-rx" adsb setup --non-interactive \
    --device-id "$ADSB_SDR" </dev/null ||
    warn "Could not save the SDR for Neo-RX; run: neo-rx adsb setup --device-id $ADSB_SDR"
}

start_decoder() {
  if ! run sudo systemctl restart readsb </dev/null; then
    warn "Could not restart readsb."
    return 1
  fi
  [ "$DRY_RUN" -eq 0 ] || return 0
  sleep 5 # long enough for readsb to exit if it cannot open the SDR
  if ! systemctl is-active --quiet readsb; then
    warn "readsb is not running; see: journalctl -u readsb"
    warn "The first time an RTL-SDR is used, a reboot may be needed."
    return 1
  fi
  if ! curl -fsS -o /dev/null "$MAP_URL"; then
    warn "The map is not answering at $MAP_URL"
    return 1
  fi
  success "readsb is running; live map: $MAP_URL"
}

set_up_adsb() {
  install_decoder || return 1
  choose_adsb_sdr
  set_readsb_options || return 1
  save_adsb_sdr
  start_decoder
}

offer_adsb() {
  local later="To set it up later, run the installer with --adsb."
  if [ "$ADSB" -eq 1 ]; then
    describe_adsb
  elif [ "$ASSUME_YES" -eq 1 ] || ! has_terminal; then
    info "Skipping ADS-B reception. $later"
    return 0
  else
    describe_adsb
    if ! ask "Set up ADS-B reception (decoder and live map)?"; then
      info "Skipping ADS-B reception. $later"
      return 0
    fi
  fi
  if set_up_adsb; then
    ADSB_RESULT=ready
  else
    ADSB_RESULT=incomplete
  fi
}

# -- Finish ---------------------------------------------------------------------

print_next_steps() {
  local data_dir=${NEO_RX_DATA_DIR:-${XDG_DATA_HOME:-$HOME/.local/share}/neo-rx}
  local activate uninstall target log guide
  printf -v activate '%q' "$TARGET_DIR/.venv/bin/activate"
  printf -v uninstall '%q' "$TARGET_DIR/extracted/uninstall.sh"
  printf -v target '%q' "$TARGET_DIR"
  printf -v guide '%q' "$TARGET_DIR/extracted/docs/INSTALL.md"
  printf -v log '%q' "$data_dir/logs/aprs/neo-rx.log"
  if [ "$DRY_RUN" -eq 1 ]; then
    success "Dry run complete; nothing was changed."
    return 0
  fi
  success "Neo-RX installation complete."
  cat <<EOF

First steps:

  . $activate
EOF
  if [ "$ADSB_RESULT" = ready ]; then
    cat <<EOF

ADS-B (set up and ready):
  neo-rx adsb diagnostics --no-adsbexchange  # check the decoder and SDR
  neo-rx adsb listen                         # watch aircraft; q quits
  Live map: $MAP_URL
EOF
  fi
  cat <<EOF

APRS iGate (these steps are needed only for APRS):
  neo-rx aprs setup                      # configure your station
  neo-rx aprs diagnostics --verbose      # check tools and hardware
  neo-rx aprs listen --once --no-aprsis  # receive-only test
  neo-rx aprs listen                     # normal operation, uploads to APRS-IS

Watch the APRS log while it runs:
  tail -f $log

These commands run in a terminal. To run unattended, set up a service; see
"Running as a systemd service" in:
  $guide

To uninstall:
  bash $uninstall --target-dir $target
EOF
  if [ "$ADSB_RESULT" = incomplete ]; then
    warn "ADS-B setup did not finish; see the messages above, then run the installer with --adsb."
  fi
}

main() {
  parse_args "$@"
  check_archive
  check_target
  info "Installing Neo-RX into: $TARGET_DIR"
  install_required_packages
  check_python_version
  offer_radio_tools
  fetch_source
  install_source
  install_packages
  offer_adsb
  print_next_steps
}

# Kept on one line: bash must have read the whole script before anything runs,
# and must not read further from a pipe afterwards.
main "$@"; exit
