#!/bin/sh
# Install the vms.chutes.ai client, the `vms` command, with its own Python: no system packages
# and no sudo. https://vms.chutes.ai/install.sh serves this file, which is install.sh of
# https://github.com/chutesai/chutes-vm-client at the release it installs.
#
#   curl -fsSL https://vms.chutes.ai/install.sh | sh
#   curl -fsSL https://vms.chutes.ai/install.sh | sh -s -- --uninstall
#
# It downloads this platform's archive of the release below from GitHub, checks its SHA-256
# against the value pinned here before anything in it runs, unpacks it into ~/.chutes-vms and
# links ~/.local/bin/vms (and ~/.local/bin/chutes, the client's earlier name, unless another
# program has it). Run again, it keeps an installed release and repairs the links.
#
# Options: --uninstall, --force (download and unpack again), --no-modify-path (leave the shell
# startup files alone), --help.
# Environment: CHUTES_VMS_INSTALL_DIR (default ~/.chutes-vms), CHUTES_VMS_BIN_DIR (default
# ~/.local/bin), CHUTES_VMS_NO_MODIFY_PATH=1, and CHUTES_VMS_DOWNLOAD: an https:// URL or a local
# directory that holds the archive, in place of the GitHub release (the pinned SHA-256 is checked
# all the same).
set -eu

VERSION=0.7.1-vms.15
GLIBC_MIN=2.34
SHA256_linux_x86_64=38e0a212dd553d819e45d9339293392eae31352a24ba19a695aaef22b22f4e3a
SHA256_linux_aarch64=6d665230a90297fe4a9765d65fb86c685b2acc115eb629c3ce9d95bfea851520
SHA256_macos_arm64=523fd09fe462ff0dd511e997ecdb3b6947c11e464b058d8f3b2cd91361d725c8
RELEASES=https://github.com/chutesai/chutes-vm-client/releases/download
MARKER='# added by the vms.chutes.ai installer'

say() { printf '%s\n' "$*"; }
die() { printf 'install.sh: %s\n' "$*" >&2; exit 1; }
has() { command -v "$1" >/dev/null 2>&1; }

usage() {
  say "Install the vms.chutes.ai client (chutes-vms $VERSION), the vms command."
  say ""
  say "  curl -fsSL https://vms.chutes.ai/install.sh | sh"
  say "  curl -fsSL https://vms.chutes.ai/install.sh | sh -s -- [--uninstall] [--force] [--no-modify-path]"
  say ""
  say "It installs into ${CHUTES_VMS_INSTALL_DIR:-~/.chutes-vms} and links ${CHUTES_VMS_BIN_DIR:-~/.local/bin}/vms."
}

is_musl() {
  for loader in /lib/ld-musl-*; do
    if [ -e "$loader" ]; then return 0; fi
  done
  ldd --version 2>&1 | grep -qi musl
}

# Whether this system's glibc is at least $GLIBC_MIN (getconf prints "glibc 2.39").
glibc_ok() {
  found=$(getconf GNU_LIBC_VERSION 2>/dev/null | sed -n 's/^glibc \([0-9][0-9]*\)\.\([0-9][0-9]*\).*/\1 \2/p')
  if [ -z "$found" ]; then return 0; fi
  # shellcheck disable=SC2086 # split "2 39" into its two numbers
  set -- $found
  want_major=${GLIBC_MIN%%.*}
  want_minor=${GLIBC_MIN#*.}
  [ "$1" -gt "$want_major" ] || { [ "$1" -eq "$want_major" ] && [ "$2" -ge "$want_minor" ]; }
}

detect_target() {
  os=$(uname -s)
  arch=$(uname -m)
  case $os in
    Linux)
      case $arch in
        x86_64 | amd64) target=linux-x86_64 ;;
        aarch64 | arm64) target=linux-aarch64 ;;
        *) die "there is no vms client for Linux on $arch yet" ;;
      esac
      if is_musl; then
        die "the vms client needs glibc; systems with musl, such as Alpine, are not supported yet"
      fi
      if ! glibc_ok; then
        die "the vms client needs glibc $GLIBC_MIN or later; this system has $(getconf GNU_LIBC_VERSION)"
      fi
      ;;
    Darwin)
      case $arch in
        arm64) target=macos-arm64 ;;
        x86_64)
          if [ "$(sysctl -n sysctl.proc_translated 2>/dev/null || true)" = 1 ]; then
            target=macos-arm64
          else
            die "there is no vms client for Intel Macs yet; it runs on Apple silicon"
          fi
          ;;
        *) die "there is no vms client for macOS on $arch yet" ;;
      esac
      ;;
    *) die "there is no vms client for $os yet; on Windows, run this in WSL" ;;
  esac
  case $target in
    linux-x86_64) want=$SHA256_linux_x86_64 ;;
    linux-aarch64) want=$SHA256_linux_aarch64 ;;
    macos-arm64) want=$SHA256_macos_arm64 ;;
  esac
  if [ -z "$want" ]; then die "release $VERSION has no archive for $target yet"; fi
}

download() {
  if has curl; then
    curl --proto '=https' --tlsv1.2 -fsSL --retry 3 -o "$2" "$1"
  elif has wget; then
    wget -q -O "$2" "$1"
  else
    die "downloading needs curl or wget"
  fi
}

sha256_of() {
  if has sha256sum; then
    sha256sum "$1" | cut -d ' ' -f 1
  elif has shasum; then
    shasum -a 256 "$1" | cut -d ' ' -f 1
  elif has openssl; then
    openssl dgst -sha256 -r "$1" | cut -d ' ' -f 1
  else
    die "checking the download needs sha256sum, shasum or openssl"
  fi
}

cleanup() {
  if [ -n "${tmp:-}" ] && [ -d "$tmp" ]; then rm -rf "$tmp"; fi
  rmdir "$INSTALL_DIR" 2>/dev/null || true
}

# What an interrupted earlier run left: its download directories.
remove_partial() {
  for partial in "$INSTALL_DIR"/.install.*; do
    if [ -d "$partial" ]; then rm -rf "$partial"; fi
  done
}

fetch_and_unpack() {
  archive=$name.tar.gz
  source=${CHUTES_VMS_DOWNLOAD:-$RELEASES/v$VERSION}
  tmp=$(mktemp -d "$INSTALL_DIR/.install.XXXXXX")
  case $source in
    https://*)
      say "Downloading $source/$archive"
      download "$source/$archive" "$tmp/$archive" || die "the download failed; nothing was installed"
      ;;
    /*)
      say "Copying $source/$archive"
      cp "$source/$archive" "$tmp/$archive" || die "$source/$archive could not be read; nothing was installed"
      ;;
    *) die "CHUTES_VMS_DOWNLOAD must be an https:// URL or an absolute directory" ;;
  esac
  got=$(sha256_of "$tmp/$archive")
  if [ "$got" != "$want" ]; then
    die "the archive's SHA-256 is $got, not the pinned $want; nothing was installed"
  fi
  say "SHA-256 checked: $want"
  (cd "$tmp" && tar -xzf "$archive") || die "the archive could not be unpacked; nothing was installed"
  if [ ! -x "$tmp/$name/bin/vms" ]; then die "the archive has no bin/vms; nothing was installed"; fi
  printf '%s\n' "$want" >"$tmp/$name/.archive-sha256"
  if [ -e "$dest" ]; then mv "$dest" "$tmp/previous"; fi
  mv "$tmp/$name" "$dest"
}

# The startup file that puts $BIN_DIR on PATH for the user's login shell.
startup_file() {
  shell=${SHELL:-sh}
  case ${shell##*/} in
    zsh) say "${ZDOTDIR:-$HOME}/.zshrc" ;;
    bash)
      if [ "$(uname -s)" = Darwin ]; then say "$HOME/.bash_profile"; else say "$HOME/.bashrc"; fi
      ;;
    fish) say "" ;;
    *) say "$HOME/.profile" ;;
  esac
}

add_to_path() {
  case ":$PATH:" in
    *":$BIN_DIR:"*) return 0 ;;
  esac
  rc=$(startup_file)
  case $BIN_DIR in
    *[\"\$\`\\]*) rc="" ;;
  esac
  if [ "$modify_path" = 1 ] && [ -n "$rc" ]; then
    if ! grep -qF "$MARKER" "$rc" 2>/dev/null; then
      # shellcheck disable=SC2016 # $PATH is expanded by the shell that reads the file
      printf '\nexport PATH="%s:$PATH" %s\n' "$BIN_DIR" "$MARKER" >>"$rc"
      say "Added $BIN_DIR to PATH in $rc"
    fi
  fi
  say ""
  say "$BIN_DIR is not on this shell's PATH. To use vms in this shell now:"
  shell=${SHELL:-sh}
  if [ "${shell##*/}" = fish ]; then
    say "  fish_add_path $BIN_DIR"
  else
    say "  export PATH=\"$BIN_DIR:\$PATH\""
  fi
}

# Whether $1 is a link this installer made (into $INSTALL_DIR), or a path free for one.
ours() {
  if [ -h "$1" ]; then
    case $(readlink "$1") in
      "$INSTALL_DIR"/*) return 0 ;;
    esac
    return 1
  fi
  [ ! -e "$1" ]
}

install_client() {
  detect_target
  if ! has tar; then die "unpacking needs tar"; fi
  if ! has sha256sum && ! has shasum && ! has openssl; then
    die "checking the download needs sha256sum, shasum or openssl"
  fi
  name=chutes-vms-$VERSION-$target
  dest=$INSTALL_DIR/$name
  link=$BIN_DIR/vms
  alias_link=$BIN_DIR/chutes
  if ! ours "$link"; then
    die "$link is another program; remove it or set CHUTES_VMS_BIN_DIR"
  fi
  mkdir -p "$INSTALL_DIR" "$BIN_DIR"
  trap cleanup EXIT
  trap 'exit 1' HUP INT TERM PIPE
  remove_partial
  if [ "$force" = 0 ] && [ -x "$dest/bin/vms" ] && [ "$(cat "$dest/.archive-sha256" 2>/dev/null || true)" = "$want" ]; then
    say "chutes-vms $VERSION ($target) is already installed; nothing was downloaded (--force downloads it again)."
  else
    fetch_and_unpack
  fi
  rm -f "$INSTALL_DIR/current" "$link"
  ln -s "$name" "$INSTALL_DIR/current"
  ln -s "$INSTALL_DIR/current/bin/vms" "$link"
  for other in "$INSTALL_DIR"/chutes-vms-*; do
    if [ -d "$other" ] && [ "$other" != "$dest" ]; then rm -rf "$other"; fi
  done
  say ""
  say "chutes-vms $VERSION ($target) is installed in $dest"
  say "  vms     $link"
  # The site's pages also show the client's commands as `chutes ...`: the same client under its
  # earlier name, linked where no other program has that name.
  if ours "$alias_link"; then
    rm -f "$alias_link"
    ln -s "$INSTALL_DIR/current/bin/chutes" "$alias_link"
    say "  chutes  $alias_link (the same client under its earlier name)"
  else
    say "  chutes  $INSTALL_DIR/current/bin/chutes (the same client under its earlier name;"
    say "          $alias_link is another program, so type vms where a page shows chutes)"
  fi
  add_to_path
  say ""
  say "Checking this computer (vms doctor):"
  "$INSTALL_DIR/current/bin/vms" doctor </dev/null || true
  say ""
  say "Next: vms auth login"
}

uninstall_client() {
  for link in "$BIN_DIR/vms" "$BIN_DIR/chutes"; do
    if [ -h "$link" ] && ours "$link"; then rm -f "$link" && say "Removed $link"; fi
  done
  for installed in "$INSTALL_DIR"/chutes-vms-*; do
    if [ -d "$installed" ]; then rm -rf "$installed" && say "Removed $installed"; fi
  done
  remove_partial
  if [ -h "$INSTALL_DIR/current" ]; then rm -f "$INSTALL_DIR/current"; fi
  if [ -d "$INSTALL_DIR" ] && rmdir "$INSTALL_DIR" 2>/dev/null; then say "Removed $INSTALL_DIR"; fi
  for rc in "$HOME/.profile" "$HOME/.bashrc" "$HOME/.bash_profile" "${ZDOTDIR:-$HOME}/.zshrc"; do
    if [ -f "$rc" ] && grep -qF "$MARKER" "$rc"; then
      grep -vF "$MARKER" "$rc" >"$rc.chutes-vms.$$" || true
      cat "$rc.chutes-vms.$$" >"$rc"
      rm -f "$rc.chutes-vms.$$"
      say "Removed the PATH line from $rc"
    fi
  done
  say "chutes-vms is uninstalled. Your trust files, keys and sign-in in ~/.chutes are kept."
}

main() {
  action=install
  force=0
  modify_path=1
  if [ "${CHUTES_VMS_NO_MODIFY_PATH:-}" = 1 ]; then modify_path=0; fi
  for arg in "$@"; do
    case $arg in
      --uninstall) action=uninstall ;;
      --force) force=1 ;;
      --no-modify-path) modify_path=0 ;;
      -h | --help) usage; exit 0 ;;
      *) die "unknown option $arg (see --help)" ;;
    esac
  done
  if [ -z "${HOME:-}" ]; then die "HOME is not set"; fi
  INSTALL_DIR=${CHUTES_VMS_INSTALL_DIR:-$HOME/.chutes-vms}
  BIN_DIR=${CHUTES_VMS_BIN_DIR:-$HOME/.local/bin}
  case $INSTALL_DIR in /*) ;; *) die "CHUTES_VMS_INSTALL_DIR must be an absolute path" ;; esac
  case $BIN_DIR in /*) ;; *) die "CHUTES_VMS_BIN_DIR must be an absolute path" ;; esac
  INSTALL_DIR=${INSTALL_DIR%/}
  BIN_DIR=${BIN_DIR%/}
  if [ "$action" = uninstall ]; then uninstall_client; else install_client; fi
}

main "$@"
