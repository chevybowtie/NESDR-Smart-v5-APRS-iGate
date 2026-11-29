#!/usr/bin/env bash
# Remove a Neo-RX installation made by install.sh.
#
# The program files are removed. Logs, recorded data, and configuration are
# kept unless you agree to delete them or pass --purge.

if [ -z "${BASH_VERSION:-}" ]; then
  if [ -f "$0" ] && command -v bash >/dev/null 2>&1; then
    exec bash "$0" "$@"
  fi
  echo "Please run this script with bash." >&2
  exit 1
fi

set -euo pipefail

TARGET_DIR=${TARGET_DIR:-$HOME/.local/share/neo-rx}
DRY_RUN=0
PURGE=0

usage() {
  cat <<EOF
Usage: uninstall.sh [--target-dir PATH] [--purge] [--dry-run]

Options:
  --target-dir PATH  Where Neo-RX was installed
                     (default: ~/.local/share/neo-rx).
  --purge            Also delete logs, recorded data, and configuration
                     without asking.
  --dry-run          Show what would be deleted without deleting anything.
EOF
}

remove() {
  if [ "$DRY_RUN" -eq 1 ]; then
    echo "DRY RUN: would remove $1"
    return 0
  fi
  rm -rf -- "$1"
  echo "Removed $1"
}

# Ask a yes/no question on the terminal; the default, also used when there is
# no terminal, is no.
ask() {
  local question=$1 reply=""
  [ "$PURGE" -eq 0 ] || return 0
  if ! { : </dev/tty >/dev/tty; } 2>/dev/null; then
    echo "$question [y/N]: no (no terminal to ask on)"
    return 1
  fi
  printf '%s [y/N]: ' "$question" >/dev/tty
  IFS= read -r reply </dev/tty || reply=""
  case "$reply" in
    [Yy] | [Yy][Ee][Ss]) return 0 ;;
    *) return 1 ;;
  esac
}

parse_args() {
  while [ "$#" -gt 0 ]; do
    case "$1" in
      --dry-run) DRY_RUN=1 ;;
      --purge) PURGE=1 ;;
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

remove_program() {
  [[ $TARGET_DIR == /* ]] || TARGET_DIR=$PWD/$TARGET_DIR
  if ! is_neo_rx_source "$TARGET_DIR/extracted"; then
    echo "No installation found in $TARGET_DIR; no program files removed."
    return 0
  fi
  local item
  # "extracted" goes last: it is what identifies the installation.
  for item in .venv extracted.new extracted; do
    if [ -e "$TARGET_DIR/$item" ]; then
      remove "$TARGET_DIR/$item"
    fi
  done
}

remove_data() {
  local data_dir=${NEO_RX_DATA_DIR:-${XDG_DATA_HOME:-$HOME/.local/share}/neo-rx}
  local name found=()
  for name in logs instances aprs wspr adsb; do
    if [ -e "$data_dir/$name" ]; then
      found+=("$data_dir/$name")
    fi
  done
  [ "${#found[@]}" -gt 0 ] || return 0
  echo "Logs and recorded data:"
  printf '  %s\n' "${found[@]}"
  if ask "Delete these?"; then
    for name in "${found[@]}"; do
      remove "$name"
    done
  else
    echo "Keeping logs and recorded data."
  fi
}

remove_config() {
  local config_dir=${XDG_CONFIG_HOME:-$HOME/.config}/neo-rx
  [ -d "$config_dir" ] || return 0
  if ask "Delete the configuration in $config_dir?"; then
    remove "$config_dir"
  else
    echo "Keeping the configuration in $config_dir."
  fi
}

main() {
  parse_args "$@"
  remove_program
  remove_data
  remove_config
  # Remove the install directory itself only if nothing is left in it.
  if [ "$DRY_RUN" -eq 0 ] && [ -d "$TARGET_DIR" ]; then
    rmdir -- "$TARGET_DIR" 2>/dev/null || true
  fi
  if [ -n "${VIRTUAL_ENV:-}" ] && [ "$VIRTUAL_ENV" = "$TARGET_DIR/.venv" ]; then
    echo "Run 'deactivate' to leave the removed virtualenv."
  fi
}

# One line, so bash has read the whole script before it deletes its own folder.
main "$@"; exit
