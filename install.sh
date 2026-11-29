#!/usr/bin/env bash
# Neo-RX installer (written for Debian 13).
#
# Downloads the repository archive (no git needed), creates a virtualenv, and
# installs the packages from the extracted source in editable mode. System
# packages are installed with apt only after asking.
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

TARGET_DIR=${TARGET_DIR:-$HOME/.local/share/neo-rx}
DRY_RUN=0
ASSUME_YES=0
WORK_DIR=""

usage() {
  cat <<EOF
Usage: install.sh [--dry-run] [--yes] [--target-dir PATH]

Options:
  --dry-run          Show what would be done without changing anything.
  --yes              Answer yes to every question (installs packages with sudo).
  --target-dir PATH  Directory to install into
                     (default: ~/.local/share/neo-rx).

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

# Ask a yes/no question; the default is no. The answer is read from the
# terminal, never from standard input, which holds this script when piped.
ask() {
  local question=$1 reply=""
  if [ "$ASSUME_YES" -eq 1 ]; then
    info "$question [y/N]: yes (--yes)"
    return 0
  fi
  if ! { : </dev/tty >/dev/tty; } 2>/dev/null; then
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
    run curl -fL -o '<temporary file>' "$RELEASE_ASSET_URL"
    info "(falling back to $BRANCH_ARCHIVE_URL)"
    SOURCE_ROOT='<extracted archive>'
    return 0
  fi
  WORK_DIR=$(mktemp -d)
  trap 'rm -rf "$WORK_DIR"' EXIT
  local archive=$WORK_DIR/archive.tar.gz unpacked=$WORK_DIR/unpacked candidate
  if ! run curl -fL -o "$archive" "$RELEASE_ASSET_URL"; then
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

print_next_steps() {
  local data_dir=${NEO_RX_DATA_DIR:-${XDG_DATA_HOME:-$HOME/.local/share}/neo-rx}
  local activate uninstall target log
  printf -v activate '%q' "$TARGET_DIR/.venv/bin/activate"
  printf -v uninstall '%q' "$TARGET_DIR/extracted/uninstall.sh"
  printf -v target '%q' "$TARGET_DIR"
  printf -v log '%q' "$data_dir/logs/aprs/neo-rx.log"
  if [ "$DRY_RUN" -eq 1 ]; then
    success "Dry run complete; nothing was changed."
    return 0
  fi
  success "Neo-RX installation complete."
  cat <<EOF

First steps:

  . $activate
  neo-rx aprs setup                      # configure your station
  neo-rx aprs diagnostics --verbose      # check tools and hardware
  neo-rx aprs listen --once --no-aprsis  # receive-only test
  neo-rx aprs listen                     # normal operation, uploads to APRS-IS

Watch the log while it runs:
  tail -f $log

To uninstall:
  bash $uninstall --target-dir $target
EOF
}

main() {
  parse_args "$@"
  check_target
  info "Installing Neo-RX into: $TARGET_DIR"
  install_required_packages
  check_python_version
  offer_radio_tools
  fetch_source
  install_source
  install_packages
  print_next_steps
}

# Kept on one line: bash must have read the whole script before anything runs,
# and must not read further from a pipe afterwards.
main "$@"; exit
