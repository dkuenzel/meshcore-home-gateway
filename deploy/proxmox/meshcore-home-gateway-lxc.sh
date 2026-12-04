#!/usr/bin/env bash
# meshcore-home-gateway installer for Proxmox VE 8 (current updates) and 9.
#
# Creates an unprivileged Debian 13 container, passes the radio's USB serial device through,
# installs python3 and python3-paho-mqtt from Debian and meshcore-home-gateway inside the
# container, reads the radio's channels and contacts, writes the configuration and starts the
# service. Run as root on the Proxmox host, straight from a release; nothing is stored on the
# host, the program is downloaded and checked inside the container:
#
#   bash -c "$(wget -qO- https://github.com/dkuenzel/meshcore-home-gateway/releases/latest/download/meshcore-home-gateway-lxc.sh)"
#
# Run from a checkout, it installs that checkout. Options: --help. Documentation:
# docs/deployment.md. Design decision: docs/decisions/0006-*.md.
set -Eeuo pipefail

REPOSITORY=dkuenzel/meshcore-home-gateway
RELEASES=https://github.com/$REPOSITORY/releases
RELEASE=""     # the copy published with a release names its version here (make release)
# and the SHA-256 of that release's zipapp and unit (make release): this copy installs only those
# files of its release, so verifying its attestation verifies the program too (OPS-002)
RELEASE_PYZ_SHA256=""
RELEASE_UNIT_SHA256=""
SCRIPT=${BASH_SOURCE[0]-}   # unset when the script comes from a URL: bash -c "$(wget ...)"
SOURCE=""      # where the program comes from: checkout, release or ref (detect_source)
REPO_DIR=""    # SOURCE=checkout: the checkout
REF=main       # SOURCE=ref: the branch, tag or commit whose source is built in the container
PICKED=""      # SOURCE=release: the release to install, this copy's or the one --release names
VERSION=""     # known in advance for a checkout and a release, else after the installation
OWN_PROGRAM=0  # 1: the program to configure is this checkout's own (not on --reconfigure)
TITLE="meshcore-home-gateway"
BROKER_LOGIN=""   # check_broker's result for the final message: accepted, unchecked, failed
SELF_TEST=""      # self_test's result for the final message: passed, problems, unchecked, skipped
UPDATE_CHECK=0    # 1: the started service switched the daily update check on (ADR 0039)
SELF_TEST_TRIES=8   # the gateway reports its radio some seconds after the start: about a minute
SELF_TEST_WAIT_S=${MESHCORE_HOME_GATEWAY_SELF_TEST_WAIT_S:-5}   # tests shorten it
SERIAL_DIR=${MESHCORE_HOME_GATEWAY_SERIAL_DIR:-/dev/serial/by-id}   # tests point this elsewhere
DIALOUT_GID=20            # static in Debian's base-passwd; checked inside the container
MIN_PVE_CONTAINER=5.3.1   # first pve-container that accepts every Debian 13 point release
# Paths in the container. The scripts sent into it (in_ct ... bash -c "...") are built by
# interpolation: only these constants (no spaces, no shell characters) and values checked first
# ($SOURCE, a version against ^[0-9][0-9A-Za-z.+-]*$) may be written into them. Everything else,
# answers, names and passwords above all, reaches a script as an argument or through its input.
LIB=/usr/local/lib/meshcore-home-gateway
CONFIG=/etc/meshcore-home-gateway/config.toml
PASSWORD_FILE=/etc/meshcore-home-gateway/mqtt-password  # the broker password (SEC-009)
STATE_DIR=/var/lib/meshcore-home-gateway   # the service's state (StateDirectory=)
STAGE=/root/meshcore-home-gateway-src      # the program before its installation, in the container
NEW=$LIB/.meshcore-home-gateway.pyz.new    # the staged program, until the switch
ANSWERS_FILE=/root/meshcore-home-gateway-answers
JOURNALD_CONF=/etc/systemd/journald.conf.d/meshcore-home-gateway.conf   # the journal's limit
# whiptail cuts what does not fit its box without a mark (tests/test_dialog_texts.py): a menu item
# runs over the box's border beyond 72 columns
ITEM_COLUMNS=72
# pct exec passes the host's environment into the container; commands start from a clean one
CT_ENV=(env -i PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin LANG=C.UTF-8)

# answers that steer the installer; every other key in --answers FILE is a configuration setting
INSTALLER_KEYS=" setup ct.id ct.hostname ct.storage ct.disk_gb ct.memory_mb ct.bridge ct.ip \
ct.gateway ct.template_storage radio.choice targets.channels targets.contacts review "
# --- language packs: written by `make translations` from deploy/proxmox/locale/*.po; do not edit
L10N_ORDER=(en de)
declare -A L10N_NAME=([en]=English [de]=Deutsch)
declare -A L10N_SHA256=([de]=ba43f1a43cd4789e5622c73412864e254bdc347e2a0fe325f983f687f8a9d711)
# --- end of language packs
L10N_MENU=()   # code, name, code, name, ...: the items of the language menus
for code in "${L10N_ORDER[@]}"; do L10N_MENU+=("$code" "${L10N_NAME[$code]}"); done
HA_LANGUAGE=""   # the language menu's choice: the default of homeassistant.language
declare -A ANSWERS=()   # from --answers FILE
declare -A CURRENT=()   # settings of the installation being reconfigured
declare -A OUT=()       # answers for `meshcore-home-gateway config render`
declare -A CT=()        # container settings
declare -a PROBE=()     # the radio connection as arguments of `probe` (probe_args)
INTERACTIVE=1
ADVANCED=0
CREATED=""              # container created by this run, named in error messages
STOPPED=""              # container whose service this run stopped, started again on errors
STAGED=""               # container with a staged program (and review), removed on errors
RESTORE=""              # container whose configuration before die puts back (--reconfigure)
FROM=""                 # --update: the installed version, which the review compares with
KEEP=""                 # where the configuration before goes when the review wrote a new one
WORK=""                 # an empty directory on the host: marks errors already reported

# --- messages (docs/development.md, Translations): tests cut this block out and run it on its own
# A text is its English words (the msgid) with {name} fields. A language pack is plain text, read
# without eval: "msg<TAB>KEY<TAB>TEXT" lines, KEY the msgid or CONTEXT<EOT>msgid, with printf %b's
# escapes. Without a pack, every text is English.
declare -A L10N=()      # msgid, or CONTEXT<EOT>msgid -> translation, from the loaded pack
L10N_LANG=en            # the dialogs' language; never exported (host tools keep the caller's)
declare -a BUTTONS=()   # whiptail's button labels, only while a pack is loaded

load_messages() {  # load_messages TEXT SHA256: check the digest, then read "msg<TAB>KEY<TAB>TEXT"
  local text=$1 want=$2 got kind key message
  L10N=()   # first: a refused pack leaves no entries behind
  [[ $want =~ ^[0-9a-f]{64}$ ]] || return 1
  got=$(printf '%s\n' "$text" | sha256sum) || return 1   # $(...) dropped the final newline
  [[ ${got%% *} == "$want" ]] || return 1
  while IFS=$'\t' read -r kind key message; do
    case $kind in
      msg)
        if [[ -z $key || -z $message ]]; then L10N=(); return 1; fi
        printf -v key '%b' "$key"
        printf -v message '%b' "$message"
        L10N[$key]=$message ;;
      '#'*) ;;
      *) L10N=(); return 1 ;;   # an empty or unknown line refuses the whole pack
    esac
  done < <(printf '%s\n' "$text")   # not a here-string: bash writes a long one to a file
}

_fill() {  # _fill TEXT [NAME VALUE]...: {NAME} replaced in one pass; values are never read again
  local text=$1 out='' name
  shift
  local -A values=()
  while (( $# >= 2 )); do values[$1]=$2; shift 2; done
  while [[ $text == *'{'* ]]; do
    out+=${text%%'{'*}
    text=${text#*'{'}
    name=${text%%'}'*}
    if [[ $text == *'}'* && -v "values[$name]" ]]; then
      out+=${values[$name]}
      text=${text#*'}'}
    else
      out+='{'
    fi
  done
  printf '%s' "$out$text"
}

t() {  # t MSGID [NAME VALUE]...: the text in the dialogs' language, the values filled in
  local msgid=$1
  shift
  _fill "${L10N[$msgid]-$msgid}" "$@"
}

tp() { local key=$1$'\x04'$2; printf '%s' "${L10N[$key]-$2}"; }  # tp CONTEXT MSGID: a label
# --- end of messages

# --- output and errors ----------------------------------------------------------------------

# after a hangup the terminal refuses writes: die must still restart the service
log() { printf '%s\n' "meshcore-home-gateway: $*" >&2 || true; }

die() {  # die MSGID [NAME VALUE]...: the English text in the log, the dialogs' language in a box
  local english before=" with its previous configuration"
  english=$(_fill "$@")
  if [[ -n $WORK ]]; then : >"$WORK/failed"; fi   # a parent shell's ERR trap stays quiet
  log "error: $english"
  if [[ -n $STAGED ]]; then
    in_ct "$STAGED" rm -rf "$STAGE" "$STAGE.tar.gz" "$NEW" "$CONFIG.new" >&2 || true
  fi
  if [[ -n $RESTORE ]]; then   # the files configure wrote, back as they were
    in_ct "$RESTORE" bash -c "set -e
      mv -f $CONFIG.reconfigure $CONFIG
      if [ -e $PASSWORD_FILE.reconfigure ]; then mv -f $PASSWORD_FILE.reconfigure $PASSWORD_FILE
      else rm -f $PASSWORD_FILE; fi" >&2 \
      || before=", but its previous configuration could not be put back (see above)"
  fi
  if [[ -n $STOPPED ]]; then
    in_ct "$STOPPED" systemctl start meshcore-home-gateway >&2 \
      && log "the service in container $STOPPED runs again$before"
  fi
  if [[ -n $CREATED ]]; then
    log "container $CREATED was created but is not finished; remove it with" \
      "'pct stop $CREATED; pct destroy $CREATED' and run the installer again"
  fi
  if (( INTERACTIVE )) && [[ $1 != cancelled* ]] && type -P whiptail >/dev/null; then
    # Translators: {message} is one of the errors, translated too.
    whiptail --title "$TITLE" --msgbox -- "$(t 'Error: {message}' message "$(t "$@")")" 12 72 \
      >&2 || true
  fi
  exit 1
}

on_error() {  # ERR trap: a command failed; errors die() reported in a subshell are not repeated
  if [[ -n $WORK && -e $WORK/failed ]]; then exit 1; fi
  die 'command failed at line {line}' line "$1"
}

cleanup() {
  if [[ -n $WORK ]]; then rm -rf -- "$WORK"; fi
}

trap cleanup EXIT
trap 'on_error $LINENO' ERR
# Ctrl-C, kill or a closed SSH session: die restarts a stopped service and names a new container
# PIPE too: after `... | tee log` and Ctrl-C the reader is gone, and the first message of die
# would end the script before it starts the service again (caught, not ignored, so that the
# commands it runs get the default SIGPIPE back)
trap 'trap "" INT TERM HUP PIPE; die "cancelled (interrupted)"' INT TERM HUP PIPE

# --- dialogs --------------------------------------------------------------------------------

# In the caller's locale, one setting the host lacks (LANG=de_DE.UTF-8 passed on by ssh, or
# LC_CTYPE=UTF-8 from macOS) is enough for the C locale, and whiptail then drops every non-ASCII
# character typed, passwords included, without a word. C.UTF-8 is built into Debian's C library.
# The button labels come from the language pack: in English none are passed (whiptail's own).
whiptail() { LC_ALL=C.UTF-8 command whiptail "${BUTTONS[@]}" "$@"; }

# ask KEY KIND TEXT DEFAULT [CHOICE DESCRIPTION [on|off] ...]
#   KIND: input | password | yesno | menu | checklist. The answer comes from --answers, else from
#   a dialog; without dialogs it is the default. When reconfiguring, the current setting is the
#   default. whiptail draws on stdout and writes the answer to stderr, so `3>&1 1>&2 2>&3`
#   swaps them: the screen goes to the terminal, the answer into $(...). `--` ends whiptail's
#   options, so names from the radio that start with '-' are not taken for options.
ask() {
  local key=$1 kind=$2 text=$3 default=${4-}
  shift 4 || shift $#
  if [[ -v "CURRENT[$key]" ]]; then default=${CURRENT[$key]}; fi
  if [[ -v "ANSWERS[$key]" ]]; then
    printf '%s' "${ANSWERS[$key]}"
    return
  fi
  if (( ! INTERACTIVE )); then
    printf '%s' "$default"
    return
  fi
  show_dialog "$kind" "$text" "$default" "$@"
}

show_dialog() {  # show_dialog KIND TEXT DEFAULT [CHOICE ...]: a dialog, whatever is stored
  local kind=$1 text=$2 default=$3 result
  shift 3
  case $kind in
    input)
      result=$(whiptail --title "$TITLE" --inputbox -- "$text" 12 72 "$default" 3>&1 1>&2 2>&3) ;;
    password)
      result=$(whiptail --title "$TITLE" --passwordbox -- "$text" 12 72 3>&1 1>&2 2>&3) ;;
    yesno)  # the answer is the exit status; the screen goes to stderr, not into $(...)
      local -a options=()
      if [[ $default == false ]]; then options+=(--defaultno); fi
      # 14 rows show 8 lines: the question before a radio over TCP takes 7 in German, and whiptail
      # cuts what does not fit without a mark (tests/test_dialog_texts.py)
      if whiptail --title "$TITLE" "${options[@]}" --yesno -- "$text" 14 72 >&2; then
        result=true
      else
        result=false
      fi ;;
    menu)  # the items alone: a tag (the answer's value) would take half of each row
      result=$(whiptail --title "$TITLE" --notags --default-item "$default" --menu -- "$text" \
        20 78 10 "$@" 3>&1 1>&2 2>&3) ;;
    checklist)
      result=$(whiptail --title "$TITLE" --separate-output --checklist -- "$text" 20 78 10 \
        "$@" 3>&1 1>&2 2>&3 | paste -sd, -) ;;
    *) die 'unknown dialog kind {kind}' kind "$kind" ;;
  esac || die 'cancelled'
  printf '%s' "$result"
}

ask_advanced() {  # like ask, but the default setup takes the default without a dialog
  if (( INTERACTIVE && ! ADVANCED )); then
    local default=${4-}
    if [[ -v "CURRENT[$1]" ]]; then default=${CURRENT[$1]}; fi
    printf '%s' "$default"
    return
  fi
  ask "$@"
}

ask_required() {  # ask_required KEY TEXT DEFAULT: an input that must not stay empty
  local value
  while :; do
    value=$(ask "$1" input "$2" "${3-}")
    if [[ -n $value ]]; then break; fi
    (( INTERACTIVE )) || die 'no answer for {key} ({text})' key "$1" text "$2"
  done
  printf '%s' "$value"
}

load_answers() {
  local file=$1 line key number=0 invalid
  [[ -r $file ]] || die 'cannot read answers file {file}' file "$file"
  # in a UTF-8 locale '.' matches no invalid byte: such a line does not match as a whole
  invalid=$(LC_ALL=C.UTF-8 grep -naxv '.*' -- "$file" | head -n 1 | cut -d: -f1) || true
  [[ -z $invalid ]] \
    || die 'answers file line {line}: not valid UTF-8 (save the file as UTF-8)' line "$invalid"
  while IFS= read -r line || [[ -n $line ]]; do
    number=$(( number + 1 ))
    line=${line%$'\r'}   # files edited on Windows
    [[ -z $line || $line == \#* ]] && continue
    key=${line%%=*}
    # the line number only: the line may hold the broker password (also after a ':' or ' '
    # typed instead of '=', when the password itself contains a '=')
    [[ $line == *=* && $key =~ ^[A-Za-z0-9_.-]+$ ]] \
      || die 'answers file line {line}: expected key=value' line "$number"
    case $key in
      setup|ct.*|radio.choice|targets.*)
        [[ $INSTALLER_KEYS == *" $key "* ]] || die 'answers file: unknown answer {key}' key "$key" ;;
      review|review.*)  # the settings review (ADR 0036); config review checks the keys
        [[ ${line#*=} =~ ^(recommended|keep|later|export)$ ]] \
          || die 'answers file: {key}: expected recommended, keep, later or export' key "$key" ;;
    esac
    ANSWERS[$key]=${line#*=}
  done <"$file"
  check_target_answers
}

check_target_answers() {  # they are used only after the container is created: check them now
  local channel='(0|[1-9][0-9]{0,2})' key='[0-9a-f]{64}' item
  if [[ -v "ANSWERS[targets.channels]" ]]; then
    ANSWERS[targets.channels]=${ANSWERS[targets.channels]// /}
    [[ ${ANSWERS[targets.channels]} =~ ^($channel(,$channel)*)?$ ]] \
      || die 'answers file: targets.channels: expected channel indices, comma-separated'
    for item in ${ANSWERS[targets.channels]//,/ }; do
      (( item <= 255 )) \
        || die 'answers file: targets.channels: no channel {channel} (0-255)' channel "$item"
    done
  fi
  if [[ -v "ANSWERS[targets.contacts]" ]]; then
    ANSWERS[targets.contacts]=${ANSWERS[targets.contacts]// /}
    ANSWERS[targets.contacts]=${ANSWERS[targets.contacts],,}   # as the radio lists them
    [[ ${ANSWERS[targets.contacts]} =~ ^($key(,$key)*)?$ ]] \
      || die 'answers file: targets.contacts: expected public keys (64 hex digits), comma-separated'
  fi
}

pass_settings() {  # configuration settings from --answers go to the configuration as given
  local key
  for key in "${!ANSWERS[@]}"; do
    if [[ $INSTALLER_KEYS != *" $key "* && $key != review.* ]]; then OUT[$key]=${ANSWERS[$key]}; fi
  done
}

choose_setup() {  # each item starts with the setup's name, as the docs and an answers file name it
  local setup
  setup=$(ask setup menu "$(t 'Setup')" "default" \
    default "$(t 'default (recommended): asks only for the radio, broker and targets')" \
    advanced "$(t 'advanced (all settings): container, network, topics, Home Assistant')")
  if [[ $setup == advanced ]]; then ADVANCED=1; fi
}

# --- language -------------------------------------------------------------------------------

env_language() {  # the caller's language as the command line reads it, if offered; else en
  local name value="" item code
  local -a items=()
  for name in LANGUAGE LC_ALL LC_MESSAGES LANG; do  # Python's order: LANGUAGE also under C
    value=${!name-}
    if [[ -n $value ]]; then break; fi
  done
  IFS=: read -r -a items <<<"$value"   # LANGUAGE may name several: pt_BR:de
  for item in "${items[@]}"; do
    code=${item%%[.@]*}   # de_AT.UTF-8@euro: de_AT
    if [[ $code == C || $code == POSIX ]]; then break; fi
    code=${code%%_*}
    code=${code,,}
    # checked before it becomes a subscript, which some versions of bash expand once more
    if [[ $code =~ ^[a-z]{2}$ && -v "L10N_NAME[$code]" ]]; then printf '%s' "$code"; return; fi
  done
  printf en
}

pack_text() {  # pack_text LANG: the pack of this script's texts, at most 256 KiB, on stdout: its
  # release's, else the one next to it in a checkout, else main's; never what --release installs
  local name=meshcore-home-gateway-lxc.$1.messages here=""
  if [[ -z $RELEASE && -n $SCRIPT && -f $SCRIPT ]]; then
    here=$(dirname -- "$SCRIPT")/locale/$1.messages
  fi
  if [[ -n $here && -f $here ]]; then head -c 262144 -- "$here"; return; fi
  command -v wget >/dev/null || return 1
  if [[ -n $RELEASE ]]; then
    wget -qO- --timeout=20 "$RELEASES/download/v$RELEASE/$name" | head -c 262144
  else
    wget -qO- --timeout=20 \
      "https://raw.githubusercontent.com/$REPOSITORY/main/deploy/proxmox/locale/$1.messages" \
      | head -c 262144
  fi
}

choose_language() {  # choose_language MODE: the dialogs' language, the first dialog; on a new
  # installation also the default of homeassistant.language (a reconfiguration keeps its own)
  local lang
  if (( ${#L10N_ORDER[@]} < 2 )); then return 0; fi   # only English is offered
  lang=$(show_dialog menu "Language / Sprache / Taal / Język / Langue" "$(env_language)" \
    "${L10N_MENU[@]}")
  if [[ $1 == install ]]; then HA_LANGUAGE=$lang; fi
  use_language "$lang"
}

use_language() {  # use_language LANG: the dialogs in LANG from here on
  local lang=$1 text
  if [[ $lang == en ]]; then return 0; fi
  # in memory only, and checked against its digest above before a line of it is read
  if text=$(pack_text "$lang") && load_messages "$text" "${L10N_SHA256[$lang]-}"; then
    L10N_LANG=$lang
    CT_ENV+=("LANGUAGE=$lang")   # the program's messages in the dialogs' language
    # Translators: a button of every dialog; at most 12 characters.
    BUTTONS=(--yes-button "$(tp button Yes)" --no-button "$(tp button No)")
    # Translators: a button of every dialog; at most 12 characters.
    BUTTONS+=(--ok-button "$(tp button Ok)" --cancel-button "$(tp button Cancel)")
  else  # in English: the pack's texts are what failed
    log "the language pack $lang was not loaded: the dialogs stay in English"
    whiptail --title "$TITLE" --msgbox -- "${L10N_NAME[$lang]}: the language pack could not be \
loaded; the installer continues in English." 12 72 >&2 || true
  fi
}

# --- checks ---------------------------------------------------------------------------------

usage() {
  cat <<EOF
Usage: meshcore-home-gateway-lxc.sh [OPTION...]   (as root on the Proxmox VE host)

  (no option)          install, asking in dialogs
  --answers FILE       install without dialogs (docs/deployment.md, unattended installation)
  --update CTID        install the current version into container CTID and restart the service;
                       in a terminal it asks about settings this version changed or recommends
  --review CTID        ask about those settings with the version installed in container CTID
  --reconfigure CTID   ask again, keeping the other settings
  --release VERSION    install this release (its files are checked against its SHA256SUMS)
  --ref REF            install the source of a branch, tag or commit, built in the container
  -h, --help           show this text

Run from a checkout, the script installs that checkout. Run from a URL
  bash -c "\$(wget -qO- URL)" -- OPTION...
it downloads the program inside the container: the release it was published with, or the
source of main before the first release. Nothing is stored on the host.
EOF
}

detect_source() {  # where meshcore-home-gateway comes from, unless --release or --ref chose
  local dir
  if [[ -z $SOURCE && -n $SCRIPT && -f $SCRIPT ]]; then
    dir=$(cd -- "$(dirname -- "$SCRIPT")/../.." && pwd)
    if [[ -f $dir/src/meshcore_home_gateway/__init__.py && -f $dir/tools/build_pyz.py ]]; then
      SOURCE=checkout REPO_DIR=$dir OWN_PROGRAM=1
      VERSION=$(sed -n 's/^__version__ = "\(.*\)"$/\1/p' \
        "$dir/src/meshcore_home_gateway/__init__.py")
    fi
  fi
  if [[ -z $SOURCE && -n $RELEASE ]]; then SOURCE=release PICKED=$RELEASE VERSION=$RELEASE; fi
  SOURCE=${SOURCE:-ref}
  TITLE="meshcore-home-gateway ${VERSION:-($REF)}"
}

prerelease() { [[ $PICKED =~ (a|b|rc|dev)[0-9]+$ ]]; }   # as the release workflow marks them

knows_language() {  # does the program that renders the configuration read homeassistant.language?
  # a checkout's own does, whatever version it names; else every version but the ones before it,
  # an unknown one too (--ref before the installation: write_answers drops it if it is older)
  (( OWN_PROGRAM )) || ! [[ $VERSION =~ ^(0\.|1\.0\.|1\.1\.0a[1-3]$) ]]
}

invocation() {  # how to run this installer again, for the final message
  local address
  case $SOURCE in
    checkout) printf '%s' "$SCRIPT"; return ;;
    release)  # releases/latest skips pre-releases: for one of them, its own installer
      if prerelease; then address=$RELEASES/download/v$PICKED/meshcore-home-gateway-lxc.sh
      else address=$RELEASES/latest/download/meshcore-home-gateway-lxc.sh; fi ;;
    ref)  # main's installer: the one at an older ref may not run from an address
      address=https://raw.githubusercontent.com/$REPOSITORY/main/deploy/proxmox
      address+=/meshcore-home-gateway-lxc.sh ;;
  esac
  # shellcheck disable=SC2016 # the $(...) is for the user to run, not to expand here
  printf 'bash -c "$(wget -qO- %s)" --' "$address"
  if [[ $SOURCE == ref && $REF != main ]]; then printf ' --ref %s' "$REF"; fi
}

preflight() {  # preflight MODE
  [[ $(id -u) -eq 0 ]] || die 'run as root on the Proxmox host'
  local tool
  local -a tools=(pct pveam pvesm pvesh pveversion dpkg-query)
  if [[ $SOURCE == checkout ]]; then tools+=(python3 tar); fi   # to check and pack the checkout
  for tool in "${tools[@]}"; do
    command -v "$tool" >/dev/null 2>&1 \
      || die "'{tool}' not found: this must run on a Proxmox VE host" tool "$tool"
  done
  if (( INTERACTIVE )) && [[ $1 != update && $1 != review ]]; then   # these need no whiptail
    type -P whiptail >/dev/null \
      || die 'whiptail not found: install it ({command}) or use --answers FILE' \
        command 'apt install whiptail'
    # `wget -qO- URL | bash`: the input is the rest of the script, the dialogs would read it
    if [[ -p /dev/stdin ]]; then
      INTERACTIVE=0   # no message box either
      # shellcheck disable=SC2016 # the $(...) is for the user to run
      die 'the dialogs need the terminal as input: run {command} instead of piping into bash, or use --answers FILE' \
        command 'bash -c "$(wget -qO- URL)"'
    fi
  fi
  local version major container
  version=$(pveversion | sed -n 's|^pve-manager/\([^/]*\)/.*|\1|p')   # 8.4.14, or 7.4-3
  major=${version%%.*}
  [[ $major =~ ^[0-9]+$ ]] || die 'cannot read the Proxmox VE version'
  (( major >= 8 )) \
    || die 'Proxmox VE {version} is too old: 8 with current updates, or 9, is needed' \
      version "$version"
  # shellcheck disable=SC2016 # ${Version} is a dpkg-query field, not a shell variable
  container=$(dpkg-query -W -f '${Version}' pve-container 2>/dev/null) \
    || die 'package pve-container not found'
  if [[ $(printf '%s\n' "$MIN_PVE_CONTAINER" "$container" | sort -V | sed -n 1p) \
        != "$MIN_PVE_CONTAINER" ]]; then
    die 'pve-container {version} cannot create Debian 13 containers; update the host first ({command})' \
      version "$container" command 'apt update && apt full-upgrade'
  fi
  if [[ $SOURCE == checkout ]]; then
    [[ -n $VERSION ]] || die 'cannot read the version of the checkout {path}' path "$REPO_DIR"
  fi
}

# the checkout's settings check, its reason in the language LANGUAGE names (the dialogs')
CHECK_SETTINGS_PY='import os, sys
sys.path.insert(0, sys.argv[1])
from meshcore_home_gateway import i18n
from meshcore_home_gateway.config import ConfigError, render_config
try:
    render_config(sys.stdin.buffer.read().decode("utf-8"))
except ConfigError as exc:
    sys.exit(i18n.translator(i18n.choose(os.environ)).render(exc.text))'

check_settings() {  # from a checkout: with its configuration code, before anything is created
  [[ $SOURCE == checkout ]] || return 0   # otherwise in the new container (check_settings_in)
  local reason
  # -B: no __pycache__ in the checkout, which may belong to a user who could not remove it; the
  # answers go through a pipe, not a file; the reason in the dialogs' language, not the caller's
  reason=$(write_answers | LANGUAGE=$L10N_LANG python3 -I -B -c "$CHECK_SETTINGS_PY" \
    "$REPO_DIR/src" 2>&1) || die 'invalid settings: {reason}' reason "$reason"
}

check_settings_in() {  # check_settings_in CTID: with the program installed in the container
  write_answers | in_ct_input "$1" bash -c "set -e
    umask 077
    dir=\$(mktemp -d)
    trap 'rm -rf \$dir' EXIT
    cat >\$dir/answers
    meshcore-home-gateway config render --answers \$dir/answers --output \$dir/config.toml \
      >/dev/null" >&2 \
    || die 'invalid settings (see above)'
}

check_broker() {  # check_broker CTID: log in as the service will, before the radio is read
  local ctid=$1 reason status
  while :; do
    # with the program in the container, another client id than the service's; its messages go
    # to stdout, into $reason. Exit 3: that version has no login check; 4: settings refused
    status=0
    reason=$(write_answers | in_ct_input "$ctid" bash -c "set -e
        umask 077
        dir=\$(mktemp -d)
        trap 'rm -rf \$dir' EXIT
        cat >\$dir/answers
        meshcore-home-gateway check-config --help | grep -e --broker >/dev/null || exit 3
        meshcore-home-gateway config render --answers \$dir/answers \
          --output \$dir/login.toml 2>&1 >/dev/null || exit 4
        meshcore-home-gateway check-config --config \$dir/login.toml --broker 2>&1 >/dev/null") \
      || status=$?
    reason=${reason//meshcore-home-gateway: /}
    case $status in
      0) BROKER_LOGIN=accepted; return 0 ;;
      3)  # --reconfigure keeps the installed version
        log "meshcore-home-gateway $VERSION in container $ctid cannot check the broker login"
        BROKER_LOGIN=unchecked
        return 0 ;;
      4)  # a value typed again: no login was tried
        (( INTERACTIVE )) \
          || die 'the broker settings were not accepted: {reason}' reason "$reason"
        # Translators: {reason} is the program's message, in this language too.
        whiptail --title "$TITLE" --msgbox -- "$(t 'The broker settings were not accepted:

{reason}' reason "$reason")" 16 78 >&2 || true
        ask_broker_again
        continue ;;
    esac
    # the program's message may be longer than the box shows: logged first, and after the question
    log "warning: the broker login failed: $reason"
    # Translators: {reason} is the program's message, in this language too.
    if (( ! INTERACTIVE )) || ! whiptail --title "$TITLE" --yesno -- "$(t 'The broker login failed. Enter the broker settings again? (No: continue; the service keeps trying, --reconfigure fixes the settings later.)

{reason}' reason "$reason")" 24 78 >&2; then
      log "the service keeps trying; change the broker settings with --reconfigure $ctid"
      BROKER_LOGIN=failed
      return 0
    fi
    ask_broker_again
  done
}

self_test() {  # self_test CTID: the running gateway's own check (doctor), retried until it passes
  local ctid=$1 report status attempt
  if [[ $BROKER_LOGIN == failed ]]; then SELF_TEST=skipped; return 0; fi
  for (( attempt = 1; ; attempt++ )); do
    status=0
    # exit 3: a version without doctor. 2>&1 out here: lxc-attach gives the command a terminal when
    # one of its own descriptors is one, and hangs it up once it leaves it (SIGHUP, nothing printed)
    report=$(in_ct "$ctid" bash -c 'meshcore-home-gateway doctor --help >/dev/null 2>&1 || exit 3
      exec meshcore-home-gateway doctor' 2>&1) || status=$?
    if (( status == 3 )); then
      log "meshcore-home-gateway $VERSION in container $ctid has no self-test (doctor)"
      SELF_TEST=unchecked
      return 0
    fi
    if (( status == 0 || attempt >= SELF_TEST_TRIES )); then break; fi
    sleep "$SELF_TEST_WAIT_S"
  done
  if (( status == 0 )); then
    SELF_TEST=passed
    # its warnings too, which doctor passes with: an ignored code secret (#80), a broker without
    # login. doctor words them in the dialogs' language, so the whole report
    log "self-test passed (meshcore-home-gateway doctor in container $ctid):"
    printf '%s\n' "$report" >&2 || true
  else
    SELF_TEST=problems
    log "warning: the self-test found problems (meshcore-home-gateway doctor in container $ctid):"
    printf '%s\n' "${report:-(doctor printed nothing, exit status $status)}" >&2 || true
  fi
}

# --- container ------------------------------------------------------------------------------

ct_running() { [[ $(pct status "$1" 2>/dev/null) == "status: running" ]]; }

in_ct() {  # in_ct CTID COMMAND...: run a command in the container, clean environment, no input
  local ctid=$1
  shift
  pct exec "$ctid" -- "${CT_ENV[@]}" "$@" </dev/null
}

in_ct_input() {  # like in_ct, the command reads this function's input (files for the container)
  local ctid=$1
  shift
  pct exec "$ctid" -- "${CT_ENV[@]}" "$@"
}

first_storage() {  # first active storage for a content type (skips the header line)
  pvesm status --content "$1" | awk 'NR > 1 && $3 == "active" && !found {print $1; found = 1}'
}

ask_container() {
  # queried in assignments of their own: a failure inside a dialog's argument would not stop
  local next_id storage template_storage
  next_id=$(pvesh get /cluster/nextid) || die 'cannot get the next free container ID (pvesh)'
  storage=$(first_storage rootdir) \
    || die 'cannot list the storages ({command})' command 'pvesm status'
  template_storage=$(first_storage vztmpl) \
    || die 'cannot list the storages ({command})' command 'pvesm status'
  CT[id]=$(ask_advanced ct.id input "$(t 'Container ID')" "$next_id")
  [[ ${CT[id]} =~ ^[1-9][0-9]{2,8}$ ]] || die 'container ID must be a number of at least 100'
  pvesh get /cluster/nextid --vmid "${CT[id]}" >/dev/null 2>&1 \
    || die 'ID {id} is already used by a container or virtual machine' id "${CT[id]}"
  CT[hostname]=$(ask_advanced ct.hostname input "$(t 'Container host name')" \
    "meshcore-home-gateway")
  CT[storage]=$(ask_advanced ct.storage input "$(t 'Storage for the container disk')" "$storage")
  CT[disk]=$(ask_advanced ct.disk_gb input "$(t 'Disk size in GB')" "2")
  CT[memory]=$(ask_advanced ct.memory_mb input "$(t 'Memory in MB')" "256")
  CT[bridge]=$(ask_advanced ct.bridge input "$(t 'Network bridge')" "vmbr0")
  CT[ip]=$(ask_advanced ct.ip input \
    "$(t 'IPv4 address with prefix (e.g. 192.0.2.20/24), or dhcp')" "dhcp")
  CT[gateway]=""
  if [[ ${CT[ip]} != dhcp ]]; then
    CT[gateway]=$(ask_required ct.gateway "$(t 'IPv4 gateway')" "")
  fi
  CT[template_storage]=$(ask_advanced ct.template_storage input "$(t 'Storage for templates')" \
    "$template_storage")
  [[ ${CT[disk]} =~ ^[1-9][0-9]*$ && ${CT[memory]} =~ ^[1-9][0-9]*$ ]] \
    || die 'disk size and memory must be whole numbers'
  [[ -n ${CT[storage]} ]] || die 'no active storage for container disks'
  [[ -n ${CT[template_storage]} ]] || die 'no active storage for templates'
}

login_text() {  # the broker login, for the confirmation; never the password
  local user=${OUT[mqtt.username]-}
  if [[ -z $user ]]; then
    # Translators: security text (docs/translations.md).
    t 'none (no user name)'
  elif [[ -n ${OUT[mqtt.password]-} || -n ${OUT[mqtt.password_file]-} ]]; then
    # Translators: security text (docs/translations.md).
    t "user '{user}' with a password" user "$user"
  else
    # Translators: security text (docs/translations.md).
    t "user '{user}' without a password" user "$user"
  fi
}

confirm_install() {
  if (( ! INTERACTIVE )); then return 0; fi
  local radio=${OUT[radio.device]:-${OUT[radio.host]-}:${OUT[radio.port]-}} text
  local network="${CT[bridge]}, ${CT[ip]}"   # no words: not a text to translate
  if [[ -n ${CT[gateway]} ]]; then
    network=$(t '{bridge}, {ip}, gateway {gateway}' bridge "${CT[bridge]}" ip "${CT[ip]}" \
      gateway "${CT[gateway]}")
  fi
  # Translators: security text (docs/translations.md): the values start in one column; {tls} is
  # true or false.
  text=$(t 'Create container {id} ({hostname}) now?

Disk:     {storage}, {disk} GB
Memory:   {memory} MB
Network:  {network}
Radio:    {radio}
Broker:   {host}:{port}, TLS {tls}
Login:    {login}

Afterwards the channels and contacts are read from the radio.' \
    id "${CT[id]}" hostname "${CT[hostname]}" storage "${CT[storage]}" disk "${CT[disk]}" \
    memory "${CT[memory]}" network "$network" radio "$radio" host "${OUT[mqtt.host]}" \
    port "${OUT[mqtt.port]}" tls "${OUT[mqtt.tls]}" login "$(login_text)")
  whiptail --title "$TITLE" --yesno -- "$text" 18 78 >&2 || die 'cancelled'
}

choose_template() {  # newest Debian 13 template, downloaded if needed; prints its volume ID
  local storage=$1 output template
  output=$(pveam update 2>&1) || true   # exits 0 even when it fails: check the text
  if [[ $output != *"update successful"* ]]; then
    log "warning: template list update failed (${output:-no output}); using the cached list"
  fi
  template=$(pveam available --section system \
    | awk '$2 ~ /^debian-13-standard_.*_amd64\.tar\.(zst|xz|gz)$/ {print $2}' | sort -V | tail -n 1)
  [[ -n $template ]] \
    || die "pveam offers no Debian 13 template (check the host's internet access)"
  if ! has_template "$storage" "$template"; then
    log "downloading $template to $storage"
    pveam download "$storage" "$template" >&2 || true   # the exit status is not reliable either
    has_template "$storage" "$template" \
      || die 'could not download {template} to {storage}' template "$template" storage "$storage"
  fi
  printf '%s:vztmpl/%s' "$storage" "$template"
}

has_template() {
  local listing
  listing=$(pveam list "$1" 2>/dev/null) || return 1
  [[ $listing == *"$1:vztmpl/$2"* ]]
}

create_container() {
  local template=$1 net
  net="name=eth0,bridge=${CT[bridge]},ip=${CT[ip]}"
  if [[ -n ${CT[gateway]} ]]; then net+=",gw=${CT[gateway]}"; fi
  log "creating container ${CT[id]}"
  pct create "${CT[id]}" "$template" \
    --hostname "${CT[hostname]}" --cores 1 --memory "${CT[memory]}" --swap "${CT[memory]}" \
    --rootfs "${CT[storage]}:${CT[disk]}" --net0 "$net" --timezone host \
    --unprivileged 1 --features nesting=1 --onboot 1 --ostype debian \
    --tags meshcore-home-gateway \
    --description "meshcore-home-gateway ${VERSION:-$REF}: MeshCore radio to MQTT and Home Assistant" \
    >&2 \
    || die 'creating container {ctid} failed (see above)' ctid "${CT[id]}"
  CREATED=${CT[id]}
  if [[ ${OUT[radio.transport]} == serial ]]; then
    pct set "${CT[id]}" --dev0 "path=${OUT[radio.device]},gid=$DIALOUT_GID,mode=0660" >&2 \
      || die 'passing {device} to container {ctid} failed (see above)' \
        device "${OUT[radio.device]}" ctid "${CT[id]}"
  fi
}

start_container() {
  pct start "$1" >&2 || die 'container {ctid} did not start (see above)' ctid "$1"
  wait_ready "$1"
}

wait_ready() {  # until systemd has booted and DNS works
  local ctid=$1 attempt
  in_ct "$ctid" timeout 120 systemctl is-system-running --wait >/dev/null 2>&1 || true
  for (( attempt = 0; attempt < 60; attempt++ )); do
    if in_ct "$ctid" getent hosts deb.debian.org >/dev/null 2>&1; then return 0; fi
    sleep 1
  done
  die 'container {ctid} has no network (DNS lookup of {host} failed)' ctid "$ctid" \
    host deb.debian.org
}

check_device_group() {  # dev0 used Debian's dialout GID; pass the device again if it differs
  local ctid=$1 gid
  gid=$(in_ct "$ctid" getent group dialout | cut -d: -f3) || gid=""
  [[ $gid =~ ^[0-9]+$ ]] || die 'container {ctid} has no dialout group' ctid "$ctid"
  if [[ $gid != "$DIALOUT_GID" ]]; then
    log "dialout has GID $gid in container $ctid; passing the radio through again"
    pct set "$ctid" --dev0 "path=${OUT[radio.device]},gid=$gid,mode=0660" >&2
    pct reboot "$ctid" >&2
    wait_ready "$ctid"
  fi
}

# Runs in the container: downloads the program into a directory, given last on the command line.
#   release URL VERSION PYZ_SHA256 UNIT_SHA256 DIR: the zipapp and the unit of a release, checked
#     against its SHA256SUMS and the digests this copy of the installer pins (- for none)
#   source URL DIR: the source archive of a branch, tag or commit (HTTPS only, nothing to check)
FETCH_PY='import hashlib, io, os, shutil, sys, tarfile, urllib.request

UNIT = "deploy/systemd/meshcore-home-gateway.service"
SOURCE = ("src/meshcore_home_gateway/", "tools/build_pyz.py", UNIT)


def get(url):
    request = urllib.request.Request(url, headers={"User-Agent": "meshcore-home-gateway-lxc"})
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            return response.read()
    except OSError as exc:  # HTTP errors too
        sys.exit(f"cannot download {url}: {exc}")


def put(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as file:
        file.write(data)


mode, url, target = sys.argv[1], sys.argv[2], sys.argv[-1]
shutil.rmtree(target, ignore_errors=True)
if mode == "release":
    version, pins, sums, checked = sys.argv[3], sys.argv[4:6], {}, {}
    for line in get(url + "SHA256SUMS").decode("utf-8").splitlines():
        digest, _, name = line.partition(" ")
        sums[name.strip().lstrip("*")] = digest
    files = {
        f"meshcore-home-gateway-{version}.pyz": ("meshcore-home-gateway.pyz", pins[0]),
        os.path.basename(UNIT): (UNIT, pins[1]),
    }
    for name, (path, pin) in files.items():  # every file checked before any is written
        data = get(url + name)
        digest = hashlib.sha256(data).hexdigest()
        if sums.get(name) != digest:
            sys.exit(f"{name} does not match the SHA256SUMS of the release: not installed")
        if pin not in ("-", digest):
            sys.exit(f"{name} is not the file this installer was published with: not installed")
        checked[path] = data
    for path, data in checked.items():
        put(os.path.join(target, path), data)
else:
    try:
        with tarfile.open(fileobj=io.BytesIO(get(url)), mode="r:gz") as archive:
            members = []
            for member in archive.getmembers():
                inner = member.name.partition("/")[2]  # below the top directory of the archive
                if inner.startswith(SOURCE[0]) or inner in SOURCE[1:]:
                    member.name = inner
                    members.append(member)
            if not any(member.name == SOURCE[1] for member in members):
                sys.exit(f"{url} holds no meshcore-home-gateway source")
            archive.extractall(target, members=members, filter="data")  # no links out, no devices
    except tarfile.TarError as exc:
        sys.exit(f"{url}: not a usable source archive ({exc})")'

stage_program() {  # stage_program CTID: the program to install, in $STAGE in the container
  local ctid=$1 base pins
  case $SOURCE in
    checkout)  # packed on the fly: no file on the host
      tar -C "$REPO_DIR" -cz --exclude=__pycache__ src/meshcore_home_gateway tools/build_pyz.py \
        deploy/systemd/meshcore-home-gateway.service \
        | in_ct_input "$ctid" bash -c "umask 077 && cat >$STAGE.tar.gz" \
        || die 'copying meshcore-home-gateway into container {ctid} failed (see above)' \
          ctid "$ctid" ;;
    release)
      base=$RELEASES/download/v$PICKED/
      pins=(- -)   # another release than this copy's: its SHA256SUMS alone
      if [[ $PICKED == "$RELEASE" ]]; then
        pins=("${RELEASE_PYZ_SHA256:--}" "${RELEASE_UNIT_SHA256:--}")
      fi
      in_ct "$ctid" python3 -I -c "$FETCH_PY" release "$base" "$PICKED" "${pins[@]}" "$STAGE" >&2 \
        || die 'cannot download release {version} into container {ctid} (see above)' \
          version "$PICKED" ctid "$ctid" ;;
    ref)
      in_ct "$ctid" python3 -I -c "$FETCH_PY" source \
        "https://github.com/$REPOSITORY/archive/$REF.tar.gz" "$STAGE" >&2 \
        || die 'cannot download the source of {ref} into container {ctid} (see above)' \
          ref "$REF" ctid "$ctid" ;;
  esac
}

install_service() {  # packages, user, zipapp and unit; the version switches only if it is usable
  local ctid=$1 version
  log "installing python3, python3-paho-mqtt, unattended-upgrades and meshcore-home-gateway" \
    "${VERSION:-from $REF} in container $ctid"
  # unattended-upgrades installs Debian's security updates every day: it enables itself (its
  # debconf default; docs/platform-notes.md). The downloaded packages are not kept (OPS-013)
  in_ct "$ctid" bash -c 'apt-get update -qq && DEBIAN_FRONTEND=noninteractive \
    apt-get install -y -qq --no-install-recommends python3 python3-paho-mqtt ca-certificates \
    unattended-upgrades && apt-get clean' \
    >&2 || die 'installing packages in container {ctid} failed (see above)' ctid "$ctid"
  limit_journal "$ctid"
  in_ct "$ctid" bash -c 'id meshcore-home-gateway >/dev/null 2>&1 || useradd --system \
    --user-group --groups dialout --no-create-home --home-dir /nonexistent \
    --shell /usr/sbin/nologin meshcore-home-gateway' >&2 || die 'creating the service user failed'
  STAGED=$ctid   # die removes what is staged
  stage_program "$ctid"
  # prints the staged version on stdout, everything else goes to stderr
  version=$(in_ct "$ctid" bash -c "set -e
    exec 3>&1 1>&2
    umask 022   # not the host's: the service user must read the program
    src=$STAGE new=$NEW ok=''
    trap '[ -n \"\$ok\" ] || rm -rf \$src \$src.tar.gz \$new' EXIT   # kept for the switch
    mkdir -p $LIB
    source=$SOURCE   # not by which files are there: a leftover archive must not replace a release
    if [ \$source = checkout ]; then
      rm -rf \$src && mkdir -p \$src && tar -C \$src -xzf \$src.tar.gz
    fi
    if [ \$source = release ]; then   # the release file, checked against SHA256SUMS
      install -m 0755 \$src/meshcore-home-gateway.pyz \$new
    else
      python3 \$src/tools/build_pyz.py --source \$src/src --output \$new \
        --interpreter '/usr/bin/python3 -I' >/dev/null
    fi
    version=\$(python3 -I \$new --version) && version=\${version##* }
    case \$version in ''|*[!0-9A-Za-z.+-]*) echo \"unexpected version '\$version'\"; exit 1 ;; esac
    if [ -f $CONFIG ]; then /usr/bin/python3 -I \$new check-config --config $CONFIG; fi
    ok=1
    echo \$version >&3") || {
      if [[ -n $VERSION ]]; then
        die 'meshcore-home-gateway {version} was not installed in container {ctid} (see above)' \
          version "$VERSION" ctid "$ctid"
      fi
      die 'meshcore-home-gateway from {ref} was not installed in container {ctid} (see above)' \
        ref "$REF" ctid "$ctid"
    }
  VERSION=$version TITLE="meshcore-home-gateway $version"
  if [[ -n $FROM ]]; then
    review "$ctid" "$NEW" "$FROM" "$CONFIG.$FROM" \
      "$(t 'Update container {ctid} from {old} to {new}.' ctid "$ctid" old "$FROM" new "$version")" \
      "$(t 'Update now')"
  fi
  # the program's switch needs root, as pct exec runs it; a version before 2.3 has none (ADR 0036)
  in_ct "$ctid" bash -c "set -e
    umask 022
    src=$STAGE new=$NEW
    trap 'rm -rf \$src \$src.tar.gz' EXIT
    if [ \$(id -u) = 0 ] && /usr/bin/python3 -I \$new install switch --help >/dev/null 2>&1; then
      keep=()
      if [ -n \"\$2\" ]; then keep=(--config-new $CONFIG.new --keep \"\$2\"); fi
      /usr/bin/python3 -I \$new install switch \"\${keep[@]}\" \
        --unit \$src/deploy/systemd/meshcore-home-gateway.service >/dev/null
      exit 0
    fi
    mv -f \$new $LIB/meshcore-home-gateway-\$1.pyz   # only now: it may be the active one
    ln -sfn meshcore-home-gateway-\$1.pyz $LIB/current.pyz
    ln -sfn $LIB/current.pyz /usr/local/bin/meshcore-home-gateway
    install -m 0644 \$src/deploy/systemd/meshcore-home-gateway.service /etc/systemd/system/
    systemctl daemon-reload" - "$version" "$KEEP" >&2 || {
      if [[ -n $CREATED ]]; then   # a new container has no configuration for --update yet
        die 'meshcore-home-gateway {version} was not installed in container {ctid} (see above)' \
          version "$version" ctid "$ctid"
      fi
      die 'switching container {ctid} to meshcore-home-gateway {version} stopped part way (see above); run --update again before the service restarts' \
        version "$version" ctid "$ctid"
    }
  STAGED=""
}

limit_journal() {  # limit_journal CTID: the journal keeps at most 100 MB of the disk (OPS-009)
  # Debian's default is a tenth of the file system; the history and the state file share it
  in_ct "$1" bash -c "set -e
    umask 022
    mkdir -p ${JOURNALD_CONF%/*}
    printf '%s\n' '# written by the meshcore-home-gateway installer' '[Journal]' \
      'SystemMaxUse=100M' >$JOURNALD_CONF
    systemctl try-restart systemd-journald" >&2 \
    || die 'limiting the journal in container {ctid} failed (see above)' ctid "$1"
}

# --- configuration --------------------------------------------------------------------------

ask_radio() {
  local -a choices=() paths=() names=()
  local -A shortened=()
  local path name index radio
  shopt -s nullglob
  for path in "$SERIAL_DIR"/*; do
    name=$(basename -- "$path")
    if (( ${#name} > ITEM_COLUMNS )); then   # its start and its end: the vendor, the serial number
      name="${name:0:ITEM_COLUMNS/2-2}...${name: -(ITEM_COLUMNS/2-1)}"
      shortened[$name]=$(( ${shortened[$name]:-0} + 1 ))
    fi
    paths+=("$path") names+=("$name")
  done
  shopt -u nullglob
  for index in "${!paths[@]}"; do   # names that read the same: each more of its end, the serial
    name=${names[index]}
    if (( ${shortened[$name]:-0} > 1 )); then
      name=$(basename -- "${paths[index]}")
      name="...${name: -(ITEM_COLUMNS-3)}"
    fi
    choices+=("${paths[index]}" "$name")
  done
  # Translators: security text (docs/translations.md): translate all of it, add nothing.
  choices+=("tcp" "$(t 'radio with WiFi firmware (TCP, no authentication)')")
  if (( ! INTERACTIVE )) && [[ ! -v "ANSWERS[radio.choice]" ]]; then
    die "no answer for radio.choice: name the radio's device path, or tcp"  # never guess one
  fi
  radio=$(ask radio.choice menu "$(t 'Radio connection')" "${choices[0]}" "${choices[@]}")
  while :; do
    if [[ $radio == tcp ]]; then
      OUT[radio.transport]=tcp
      OUT[radio.host]=$(ask_required radio.host "$(t 'Radio address (host name or IP address)')" "")
      OUT[radio.port]=$(ask radio.port input "$(t 'Radio TCP port')" "5000")
      if accept_tcp; then return; fi
      unset 'OUT[radio.transport]' 'OUT[radio.host]' 'OUT[radio.port]'   # declined
    else
      [[ -e $radio ]] || die 'serial device {device} not found' device "$radio"
      if device_free "$radio"; then break; fi
    fi
    radio=$(show_dialog menu "$(t 'Radio connection')" "${choices[0]}" "${choices[@]}")
  done
  OUT[radio.transport]=serial
  OUT[radio.device]=$radio
}

device_users() {  # device_users DEVICE: the containers that pass DEVICE through, one ID a line
  local own id line path
  own=$(readlink -f -- "$1") || own=$1
  while read -r id _; do
    [[ $id =~ ^[0-9]+$ ]] || continue   # the header line
    while IFS= read -r line; do   # devN: [path=]PATH,... or a bind mount of the device node
      if [[ $line =~ ^dev[0-9]+:\ (path=)?([^,]+) ]]; then path=${BASH_REMATCH[2]}
      elif [[ $line =~ ^lxc\.mount\.entry:\ *([^ ]+) ]]; then path=${BASH_REMATCH[1]}
      else continue; fi
      if [[ $(readlink -f -- "$path" || printf '%s' "$path") == "$own" ]]; then
        printf '%s\n' "$id"
        break
      fi
    done < <(pct config "$id" 2>/dev/null || true)
  done < <(pct list 2>/dev/null || true)
}

device_free() {  # device_free DEVICE: no other container has it (OPS-021); else said, false
  local users
  users=$(device_users "$1")
  [[ -n $users ]] || return 0
  users=${users//$'\n'/, }
  if (( ! INTERACTIVE )); then
    die '{device} is already passed through to another container (ID {ctids}): a radio takes one client at a time' \
      ctids "$users" device "$1"
  fi
  whiptail --title "$TITLE" --msgbox -- "$(t '{device} is already passed through to another container (ID {ctids}). A radio takes one client at a time: whichever opens it second cannot use it. Choose another radio, or take it out of that container first.' ctids "$users" device "$1")" 12 78 >&2 || true
  return 1
}

knows_tcp_unauthenticated() {  # does the program that renders the configuration read it?
  knows_insecure   # both came with the same release
}

accept_tcp() {  # a radio over TCP: whoever reaches it owns it (SEC-003). False: declined
  knows_tcp_unauthenticated || return 0   # an older program has no such setting
  [[ ${OUT[radio.tcp_unauthenticated]-} != true ]] || return 0
  if (( ! INTERACTIVE )); then   # the answer as given; without it the settings check names it
    if [[ -v "ANSWERS[radio.tcp_unauthenticated]" ]]; then
      OUT[radio.tcp_unauthenticated]=${ANSWERS[radio.tcp_unauthenticated]}
    fi
    return 0
  fi
  # Translators: security text (docs/translations.md): translate all of it, add nothing.
  [[ $(show_dialog yesno "$(t "The radio's TCP interface has no authentication: anyone who reaches it can control the radio and read its private key, which decrypts every direct message of the radio, also earlier ones recorded from the air. Use it only in a network that only the gateway reaches, never the household's WiFi. Use TCP anyway (tcp_unauthenticated = true)? No: choose the radio again.")" false) == true ]] \
    || return 1
  OUT[radio.tcp_unauthenticated]=true
}

no_user_confirmed() {  # without a user name the broker is open to everyone it does not refuse
  (( INTERACTIVE )) || return 0
  # Translators: security text (docs/translations.md): translate all of it, add nothing.
  [[ $(show_dialog yesno "$(t 'No user name: unless the broker refuses clients without one, anyone who reaches it can read the messages and the positions and send commands to the gateway. Continue without a user name?')" false) == true ]]
}

ask_broker() {  # address and login
  local tls password user
  OUT[mqtt.host]=$(ask_required mqtt.host \
    "$(t 'MQTT broker: host name or IP address (no mqtt://)')" "")
  # also in the default setup: without TLS the password and every message cross the network
  # Translators: security text (docs/translations.md): translate all of it, add nothing.
  tls=$(ask mqtt.tls yesno "$(t 'Use TLS for the broker connection? Without it the password, the messages, the positions and the commands cross the network in the clear.')" "false")
  OUT[mqtt.tls]=$tls
  OUT[mqtt.port]=$(ask_advanced mqtt.port input "$(t 'MQTT broker port')" \
    "$(if [[ $tls == true ]]; then echo 8883; else echo 1883; fi)")
  # no suggested name in the field: whiptail adds what is typed to it instead of replacing it
  while :; do
    user=$(ask mqtt.username input \
      "$(t 'MQTT user name as set up on the broker, e.g. meshcore-home-gateway (empty: none)')" "")
    if [[ -n $user ]] || [[ -v "ANSWERS[mqtt.username]" ]] || no_user_confirmed; then break; fi
  done
  OUT[mqtt.username]=$user
  if [[ -z $user ]]; then
    # a password needs a user name: no dialog, and the current one goes (the settings check
    # refuses one given in the answers file)
    [[ -v "ANSWERS[mqtt.password]" ]] || unset 'OUT[mqtt.password]'
    [[ -v "ANSWERS[mqtt.password_file]" ]] || unset 'OUT[mqtt.password_file]'
  elif has_password && [[ $user == "${CURRENT[mqtt.username]-}" ]]; then
    # Translators: security text (docs/translations.md): asks for the broker's password.
    password=$(ask mqtt.password password \
      "$(t "Password of MQTT user '{user}' (empty: keep the current one)" user "$user")" "")
    if [[ -n $password ]]; then new_password "$password"; fi
  else  # a new user name: a current password belongs to the old one
    password=""
    if (( INTERACTIVE )) || [[ -v "ANSWERS[mqtt.password]" ]]; then
      # Translators: security text (docs/translations.md): asks for the broker's password.
      password=$(ask mqtt.password password \
        "$(t "Password of MQTT user '{user}' (empty: none)" user "$user")" "")
    fi
    unset 'OUT[mqtt.password]' 'OUT[mqtt.password_file]'
    if [[ -n $password ]]; then new_password "$password"; fi
  fi
}

has_password() {  # the installation has a broker password, in the configuration or a file
  [[ -v "CURRENT[mqtt.password]" || -v "CURRENT[mqtt.password_file]" ]]
}

new_password() {  # new_password PASSWORD: it replaces the one installed, also its file
  OUT[mqtt.password]=$1
  unset 'OUT[mqtt.password_file]'
}

ask_broker_again() {  # after a refused login, with dialogs: every broker setting
  local host=${OUT[mqtt.host]-} previous=${OUT[mqtt.tls]-false} was=${OUT[mqtt.username]-}
  local tls port user password prompt
  OUT[mqtt.host]=""
  while [[ -z ${OUT[mqtt.host]} ]]; do
    OUT[mqtt.host]=$(show_dialog input \
      "$(t 'MQTT broker: host name or IP address (no mqtt://)')" "$host")
  done
  # Translators: security text (docs/translations.md): translate all of it, add nothing.
  tls=$(show_dialog yesno "$(t 'Use TLS for the broker connection? Without it the password, the messages, the positions and the commands cross the network in the clear.')" "$previous")
  OUT[mqtt.tls]=$tls
  port=${OUT[mqtt.port]-}
  if [[ $tls != "$previous" && ( -z $port || $port == 1883 || $port == 8883 ) ]]; then
    port=$(if [[ $tls == true ]]; then echo 8883; else echo 1883; fi)   # the other default
  fi
  OUT[mqtt.port]=$(show_dialog input "$(t 'MQTT broker port')" "$port")
  # empty, not the refused name: whiptail adds what is typed to a field's content
  if [[ -n $was ]]; then
    prompt=$(t "MQTT user name as set up on the broker (it was '{was}'); empty: none" was "$was")
  else
    prompt=$(t 'MQTT user name as set up on the broker; empty: none')
  fi
  while :; do
    user=$(show_dialog input "$prompt" "")
    if [[ -n $user ]] || no_user_confirmed; then break; fi
  done
  OUT[mqtt.username]=$user
  if [[ -z $user ]]; then
    unset 'OUT[mqtt.password]' 'OUT[mqtt.password_file]'
  elif has_password && [[ $user == "${CURRENT[mqtt.username]-}" ]]; then
    # Translators: security text (docs/translations.md): asks for the broker's password.
    password=$(show_dialog password \
      "$(t "Password of MQTT user '{user}' (empty: keep the installed one)" user "$user")" "")
    unset 'OUT[mqtt.password]' 'OUT[mqtt.password_file]'
    if [[ -n $password ]]; then
      new_password "$password"
    elif [[ -v "CURRENT[mqtt.password_file]" ]]; then
      OUT[mqtt.password_file]=${CURRENT[mqtt.password_file]}
    else
      OUT[mqtt.password]=${CURRENT[mqtt.password]}
    fi
  else
    # Translators: security text (docs/translations.md): asks for the broker's password.
    password=$(show_dialog password \
      "$(t "Password of MQTT user '{user}' (empty: none)" user "$user")" "")
    unset 'OUT[mqtt.password]' 'OUT[mqtt.password_file]'
    if [[ -n $password ]]; then new_password "$password"; fi
  fi
}

ask_bridge() {  # broker, topics, Home Assistant and message settings
  ask_broker
  OUT[mqtt.base_topic]=$(ask_advanced mqtt.base_topic input "$(t 'Base topic')" "meshcore")
  OUT[mqtt.node_id]=$(ask_advanced mqtt.node_id input \
    "$(t 'Node id (in topics and entity IDs)')" "radio1")
  prefer homeassistant.discovery yesno \
    "$(t 'Announce the radio to Home Assistant (MQTT discovery)?')" "true"
  if [[ ${OUT[homeassistant.discovery]-true} == true ]]; then
    prefer homeassistant.device_name input "$(t 'Device name in Home Assistant')" "MeshCore radio"
    if knows_language; then ask_names_language; fi   # unknown version: asked, maybe dropped
  fi
  prefer messages.ascii_only yesno \
    "$(t 'Send ASCII only (for handhelds without Unicode fonts)?')" "false"
}

prefer() {  # prefer KEY KIND TEXT DEFAULT: a preference, written only when the file or the
  # answers set it, or when it was answered otherwise than its default (ADR 0036, rule 7)
  local value
  value=$(ask_advanced "$@")
  if [[ -v "CURRENT[$1]" || -v "ANSWERS[$1]" || $value != "$4" ]]; then
    OUT[$1]=$value
  else
    unset "OUT[$1]"
  fi
}

ask_names_language() {  # homeassistant.language: on a new installation the language menu's
  # choice, on a reconfiguration the configured one; a menu in the advanced setup
  if (( ${#L10N_ORDER[@]} > 1 )); then
    OUT[homeassistant.language]=$(ask_advanced homeassistant.language menu \
      "$(t 'Language of the names in Home Assistant')" "${HA_LANGUAGE:-en}" "${L10N_MENU[@]}")
  else  # only English is offered: nothing to ask; the answers' or the configured one stays
    OUT[homeassistant.language]=${OUT[homeassistant.language]-en}
  fi
}

slug() {  # alias from a name: lower case, a-z 0-9 - _, starts with a letter or digit, max 32
  local value
  value=$(printf '%s' "$1" | tr '[:upper:]' '[:lower:]' | tr -c 'a-z0-9_-' '-' \
    | sed -e 's/-\{2,\}/-/g' -e 's/^[-_]*//' | cut -c1-32 | sed -e 's/-*$//')
  printf '%s' "${value:-target}"
}

unique_alias() {  # unique_alias BASE [RESERVED...]: BASE, or BASE-2, BASE-3, ... if taken
  local base=$1 alias=$1 number=2
  shift
  while [[ -v "OUT[target.$alias]" ]] || [[ " $* " == *" $alias "* ]]; do
    alias="${base:0:29}-$number"
    number=$(( number + 1 ))
  done
  printf '%s' "$alias"
}

onoff() {  # onoff ITEM LIST: "on" if ITEM is in the comma-separated LIST
  if [[ ,$2, == *,"$1",* ]]; then echo on; else echo off; fi
}

probe_args() {  # the radio connection as arguments of `probe`, in PROBE
  local host
  if [[ ${OUT[radio.transport]} == serial ]]; then
    PROBE=(--serial "${OUT[radio.device]}")
  else
    host=${OUT[radio.host]}
    if [[ $host == *:* ]]; then host="[$host]"; fi   # IPv6 address
    PROBE=(--tcp "$host:${OUT[radio.port]:-5000}")
  fi
}

local_broker() {  # local_broker HOST: on the container itself or the link, as the program sees it
  local host=${1,,}
  host=${host#\[}
  host=${host%\]}
  [[ $host == localhost || $host == ::1 || $host =~ ^127\. || $host =~ ^169\.254\. \
     || $host =~ ^fe[89ab][0-9a-f]: ]]
}

knows_insecure() {  # does the program that renders the configuration read mqtt.insecure?
  (( OWN_PROGRAM )) || ! [[ $VERSION =~ ^(0\.|1\.0\.|1\.1\.0a[1-4]$) ]]
}

accept_insecure() {  # commands over a broker connection without a user name or TLS (SEC-004)
  local what
  knows_insecure || return 0   # an older program has no such rule
  [[ ${OUT[mqtt.insecure]-} != true ]] || return 0
  if [[ -z ${OUT[mqtt.username]-} ]]; then
    # Translators: security text (docs/translations.md).
    what=$(t 'no user name')
  elif [[ ${OUT[mqtt.tls]-false} != true ]] && ! local_broker "${OUT[mqtt.host]-}"; then
    # Translators: security text (docs/translations.md).
    what=$(t 'no TLS')
  else
    return 0
  fi
  # without dialogs and without the answer, the settings check names the setting
  if (( ! INTERACTIVE )) && [[ ! -v "ANSWERS[mqtt.insecure]" ]]; then return 0; fi
  # Translators: security text (docs/translations.md): translate all of it, add nothing.
  # {what} is "no user name" or "no TLS".
  if [[ $(ask mqtt.insecure yesno "$(t 'The broker connection has {what}: any client that reaches the broker could publish command events as if an allowed contact had sent them. Accept it (insecure = true)? No: no commands.' what "$what")" false) == true ]]; then
    OUT[mqtt.insecure]=true
  else
    unset 'OUT[commands.senders]' 'OUT[commands.words]' 'OUT[mqtt.insecure]'
    log "no commands: they need a broker connection with a user name and TLS, or insecure = true"
  fi
}

choose_targets() {  # read channels and contacts from the radio and ask which to use
  local ctid=$1 channels contacts index name key type item selected alias
  local current_channels="" current_contacts="" current_senders=${OUT[commands.senders]-}
  local -a channel_items=() contact_items=() sender_items=()
  local -A channel_name=() contact_name=() alias_of=()
  probe_args
  channels=$(in_ct "$ctid" meshcore-home-gateway probe "${PROBE[@]}" --list channels) \
    || die 'cannot read the radio (is it connected and not used by another program?)'
  contacts=$(in_ct "$ctid" meshcore-home-gateway probe "${PROBE[@]}" --list contacts) \
    || die "cannot read the radio's contacts"

  for key in "${!OUT[@]}"; do  # current targets keep their aliases when selected again
    [[ $key == target.* && $key != target.*.* ]] || continue  # not a prefix or suffix
    alias_of[${OUT[$key]}]+="${alias_of[${OUT[$key]}]:+ }${key#target.}"
    case ${OUT[$key]} in
      channel:*) current_channels+=",${OUT[$key]#channel:}" ;;
      contact:*) current_contacts+=",${OUT[$key]#contact:}" ;;
    esac
  done
  while IFS=$'\t' read -r index name; do
    [[ -n $index ]] || continue
    channel_name[$index]=$name
    channel_items+=("$index" "$name" "$(onoff "$index" "$current_channels")")
  done <<<"$channels"
  while IFS=$'\t' read -r key name type; do
    [[ -n $key && $type == chat ]] || continue
    contact_name[$key]=$name
    contact_items+=("$key" "$name" "$(onoff "$key" "$current_contacts")")
    sender_items+=("$key" "$name" "$(onoff "$key" "$current_senders")")
  done <<<"$contacts"

  # answered targets count also when the radio offers none (a new radio, only repeaters)
  if (( ${#channel_items[@]} )) || [[ -v "ANSWERS[targets.channels]" ]]; then
    selected=$(ask targets.channels checklist "$(t 'Channels to send to')" \
      "${current_channels#,}" "${channel_items[@]}")
    drop_offered channel channel_name
    for item in ${selected//,/ }; do
      if [[ -v "alias_of[channel:$item]" ]]; then
        for alias in ${alias_of[channel:$item]}; do OUT[target.$alias]=channel:$item; done
        continue
      fi
      alias=$(unique_alias "$(slug "${channel_name[$item]:-channel-$item}")" "${alias_of[@]}")
      OUT[target.$alias]=channel:$item
      [[ -v "channel_name[$item]" ]] \
        || log "warning: channel $item is not offered by the radio (target $alias)"
    done
  fi
  if (( ${#contact_items[@]} )) || [[ -v "ANSWERS[targets.contacts]" ]]; then
    selected=$(ask targets.contacts checklist "$(t 'Contacts to send to')" \
      "${current_contacts#,}" "${contact_items[@]}")
    drop_offered contact contact_name
    for item in ${selected//,/ }; do
      if [[ -v "alias_of[contact:$item]" ]]; then
        for alias in ${alias_of[contact:$item]}; do OUT[target.$alias]=contact:$item; done
        continue
      fi
      alias=$(unique_alias "$(slug "${contact_name[$item]:-contact}")" "${alias_of[@]}")
      OUT[target.$alias]=contact:$item
      [[ -v "contact_name[$item]" ]] \
        || log "warning: contact $item is not a chat contact on the radio (target $alias)"
    done
    selected=$(ask commands.senders checklist \
      "$(t 'Contacts allowed to send commands (direct messages only)')" "$current_senders" \
      "${sender_items[@]}")
    for key in ${current_senders//,/ }; do  # senders the radio does not offer stay
      if [[ ! -v "contact_name[$key]" ]]; then
        log "kept command sender $key (not offered by the radio as a chat contact)"
        [[ ,$selected, == *,"$key",* ]] || selected+=${selected:+,}$key
      fi
    done
    if [[ -n $selected ]]; then
      OUT[commands.senders]=$selected
      OUT[commands.words]=$(ask commands.words input \
        "$(t 'Command words, comma-separated (e.g. status,arm,disarm)')" "status")
      accept_insecure
    else
      unset 'OUT[commands.senders]' 'OUT[commands.words]'
    fi
  fi
  for key in "${!OUT[@]}"; do  # the prefix and suffix of a target go with it
    if [[ $key == target.*.* && ! -v "OUT[${key%.*}]" ]]; then unset "OUT[$key]"; fi
  done
}

choose_profile() {  # the radio's name, and what the managed profile changes (ADR 0020)
  local ctid=$1 lines kind setting current="" name prompt plan status=0
  prompt=$(t "Name of the radio in the mesh (1-31 bytes; empty: keep the radio's)")
  probe_args
  lines=$(in_ct "$ctid" meshcore-home-gateway probe "${PROBE[@]}" --list profile) || status=$?
  case $status in
    0) ;;
    2)  # a usage error: a version before the managed profile, without this list (--reconfigure)
      log "meshcore-home-gateway in container $ctid does not manage the radio's settings; skipped"
      return ;;
    *) die "cannot read the radio's settings (is it connected and not used by another program?)" ;;
  esac
  while IFS=$'\t' read -r kind setting _; do
    if [[ $kind == name ]]; then current=$setting; fi
  done <<<"$lines"
  name=$(ask_advanced radio.profile.name input "$prompt" "${OUT[radio.profile.name]:-$current}")
  if [[ $name == "$current" && ! -v "OUT[radio.profile.name]" ]]; then
    name=""   # the radio's name as found: not managed, and not checked
  fi
  while [[ -n $name ]] && (( $(printf '%s' "$name" | wc -c) > 31 )); do
    (( INTERACTIVE )) && [[ ! -v "ANSWERS[radio.profile.name]" ]] \
      || die "radio.profile.name: 1 to 31 bytes, got '{name}'" name "$name"
    name=$(show_dialog input "$prompt" "$name")
  done
  if [[ -n $name ]]; then
    OUT[radio.profile.name]=$name
  else
    unset 'OUT[radio.profile.name]'
  fi
  # the service's own plan: the answers as its configuration, with what it stored for the radio
  lines=$(profile_plan "$ctid") || die "cannot read the radio's settings"
  plan=$(plan_text _fill "$lines")
  if [[ -z $plan ]]; then
    log "the radio already has the managed profile"
    return
  fi
  # each line of the plan ends in a line break, which $(...) dropped
  log "${plan//$'\n'/$'\n'  }"$'\n  '
  if (( INTERACTIVE )); then
    # whiptail cuts what its box does not hold without a mark, and with --scrolltext Enter does
    # not close the box and nothing marks the text below: the box counts the contacts and names
    # the radio's name without its values, which the log above shows, so its text has a bound,
    # which a box of 24 rows (18 lines of 74 columns) holds in every language
    # (tests/test_dialog_texts.py)
    whiptail --title "$TITLE" --msgbox -- "$(plan_text t "$lines" count)"$'\n' 24 78 >&2 || true
  fi
}

plan_text() {  # plan_text SAY LINES [count]: what `probe --list profile` LINES plan, or nothing
  # to do; in English (SAY _fill, the log) or in the dialogs' language (SAY t, the box): one set
  # of texts. The log lists each contact (in English, as all the log); count: the box counts
  # them by what the service does, says that the log lists them, and names the radio's name
  # without its values
  local say=$1 kind setting live wanted action contact named sets="" reported="" left="" plan=""
  local -A counted=()
  while IFS=$'\t' read -r kind setting live wanted action; do
    if [[ $kind == change && $setting == name && ${3-} == count ]]; then
      # the box names the radio's name without its values, which the log shows: the radio holds
      # any name of up to 31 bytes, which probe prints in up to 188 columns, and whiptail turns
      # the two characters \n into a line break
      # Translators: the radio's name in the plan's box, in each of its sections; the
      # installer's output before the box shows the radio's name and the one the service wants.
      named="  $($say "{setting}: differs (the installer's output above shows the names)" \
        setting "$setting")"$'\n'
      case $action in
        set) sets+=$named ;;
        reported) reported+=$named ;;
        kept|given_up|unsupported|disabled) left+=$named ;;
      esac
      continue
    fi
    case $kind/$action in
      change/set) sets+="  $setting: $live -> $wanted"$'\n' ;;
      change/reported) reported+="  $setting: $live -> $wanted"$'\n' ;;
      change/kept)
        # Translators: a setting of the radio and its value, as the radio names them.
        left+="  $($say '{setting}: {live} (changed on the radio; kept)' \
          setting "$setting" live "$live")"$'\n' ;;
      change/given_up)
        # Translators: a setting of the radio, its value and the one the service had set.
        left+="  $($say '{setting}: {live}, not {wanted} (did not take effect; no longer set)' \
          setting "$setting" live "$live" wanted "$wanted")"$'\n' ;;
      change/unsupported)
        left+="  $($say '{setting}: {live}, not {wanted} (the firmware does not support it)' \
          setting "$setting" live "$live" wanted "$wanted")"$'\n' ;;
      change/disabled)  # IMP-050
        left+="  $($say "{setting}: {live}, not {wanted} (compiled out of the radio's firmware)" \
          setting "$setting" live "$live" wanted "$wanted")"$'\n' ;;
      contact/*)  # contact KEY ACTION NAME: a contact target or command sender
        case $live in add|favourite|missing|not_favourite) ;; *) continue ;; esac
        if [[ ${3-} == count ]]; then
          counted[$live]=$(( ${counted[$live]:-0} + 1 ))
          continue
        fi
        # the log's own lines, in English as all of it: the start of its key, and its name
        contact="  contact ${setting:0:12}${wanted:+ $wanted}"
        case $live in
          add) sets+="$contact: added as a favourite"$'\n' ;;
          favourite) sets+="$contact: made a favourite"$'\n' ;;
          missing) reported+="$contact: not on the radio"$'\n' ;;
          not_favourite) reported+="$contact: no favourite"$'\n' ;;
        esac ;;
    esac
  done <<<"$2"
  if [[ -v 'counted[add]' ]]; then
    # Translators: {count} is a number of contacts; the installer's output above the box lists
    # each of them.
    sets+="  $($say 'Contacts added as favourites: {count}' count "${counted[add]}")"$'\n'
  fi
  if [[ -v 'counted[favourite]' ]]; then
    sets+="  $($say 'Contacts made favourites: {count}' count "${counted[favourite]}")"$'\n'
  fi
  if [[ -v 'counted[missing]' ]]; then
    reported+="  $($say 'Contacts not on the radio: {count}' count "${counted[missing]}")"$'\n'
  fi
  if [[ -v 'counted[not_favourite]' ]]; then
    reported+="  $($say 'Contacts that are no favourites: {count}' \
      count "${counted[not_favourite]}")"$'\n'
  fi
  if [[ -n $sets ]]; then
    plan+="$($say 'At its next connect the service sets the radio:')"$'\n'$sets
  fi
  if [[ -n $reported && ${OUT[radio.profile.manage]:-auto} == observe ]]; then
    plan+="$($say 'With radio.profile.manage = observe the service only reports what differs:')"
    plan+=$'\n'$reported
  elif [[ -n $reported ]]; then
    plan+="$($say "The radio's firmware is not tested: the service only reports what differs
(radio.profile.manage = always sets it anyway):")"$'\n'$reported
  fi
  if [[ -n $left ]]; then plan+="$($say 'The service leaves alone:')"$'\n'$left; fi
  if (( ${#counted[@]} )); then
    # Translators: the last line of the plan's box, below the counts of contacts: the
    # installer's output before the box lists each contact with the start of its key and its
    # name.
    plan+="$($say "The installer's output above lists every contact.")"$'\n'
  fi
  printf '%s' "$plan"
}

profile_plan() {  # profile_plan CTID: `probe --list profile` with the answers as configuration
  local ctid=$1 args
  args=$(printf ' %q' "${PROBE[@]}")
  # through a pipe and a private directory: the answers hold the broker password
  write_answers | in_ct_input "$ctid" bash -c "set -e
    umask 077
    dir=\$(mktemp -d)
    trap 'rm -rf \$dir' EXIT
    cat >\$dir/answers
    meshcore-home-gateway config render --answers \$dir/answers --output \$dir/profile.toml \
      >/dev/null
    meshcore-home-gateway probe$args --config \$dir/profile.toml --state-dir $STATE_DIR \
      --list profile"
}

drop_offered() {  # drop_offered KIND OFFERED: forget the targets the dialog asked about again
  local kind=$1 key ref
  local -n offered=$2
  for key in "${!OUT[@]}"; do
    [[ $key == target.* && $key != target.*.* && ${OUT[$key]} == "$kind":* ]] || continue
    ref=${OUT[$key]#"$kind":}
    if [[ -v "offered[$ref]" ]]; then
      unset "OUT[$key]"
    else
      log "kept target ${key#target.} ($kind $ref is not offered by the radio)"
    fi
  done
}

write_answers() {  # the answers for `meshcore-home-gateway config render`, one key=value per line
  local key left=""
  if language_dropped; then left=homeassistant.language; fi
  for key in "${!OUT[@]}"; do
    if [[ $key != "$left" ]]; then printf '%s=%s\n' "$key" "${OUT[$key]}"; fi
  done | LC_ALL=C sort
}

language_dropped() {  # the installer's own homeassistant.language, which the version lacks
  # (learned after the installation); an answer goes as given, for the program to judge
  [[ -v "OUT[homeassistant.language]" && ! -v "ANSWERS[homeassistant.language]" ]] \
    && ! knows_language
}

configure() {  # write the configuration into the container
  local ctid=$1
  # through a pipe and a private file in the container: the answers hold the broker password,
  # which a program that can puts into a file of its own (SEC-009)
  write_answers | in_ct_input "$ctid" bash -c "set -e
    umask 022   # not the host's: the service user must reach the configuration
    trap 'rm -f $ANSWERS_FILE' EXIT
    (umask 077 && cat >$ANSWERS_FILE)
    secret=()
    if meshcore-home-gateway config render --help | grep -q -e --password-file; then
      secret=(--password-file $PASSWORD_FILE)
    fi
    meshcore-home-gateway config render --answers $ANSWERS_FILE \
      --output $CONFIG --group meshcore-home-gateway \"\${secret[@]}\"" >&2 \
    || die 'the configuration was not accepted (see above)'
}

load_current() {  # the settings of an existing installation, as answers
  local ctid=$1 text line
  text=$(in_ct "$ctid" meshcore-home-gateway config answers --config "$CONFIG") \
    || die 'cannot read the configuration in container {ctid}' ctid "$ctid"
  while IFS= read -r line; do
    if [[ $line == *=* ]]; then CURRENT[${line%%=*}]=${line#*=}; fi
  done <<<"$text"
  [[ -v "CURRENT[radio.transport]" ]] \
    || die 'container {ctid} has no radio configured' ctid "$ctid"
  # settings missing from the file run with the program's defaults; without these two, ask_bridge
  # would offer the installer's defaults (a user name, port 8883 with TLS) and write them
  [[ -v "CURRENT[mqtt.username]" ]] || CURRENT[mqtt.username]=""
  [[ -v "CURRENT[mqtt.port]" ]] || CURRENT[mqtt.port]=1883
  for line in "${!CURRENT[@]}"; do OUT[$line]=${CURRENT[$line]}; done
}

start_service() {  # Type=notify: "active" means the service has reported readiness
  local ctid=$1 attempt
  in_ct "$ctid" systemctl enable --now meshcore-home-gateway >&2 \
    || die 'the service did not start; see: {command}' \
      command "pct exec $ctid -- journalctl -u meshcore-home-gateway"
  for (( attempt = 0; attempt < 15; attempt++ )); do
    if in_ct "$ctid" systemctl is-active --quiet meshcore-home-gateway; then
      # written at the service's start while [updates] check is on; before 2.3 there is none
      if in_ct "$ctid" test -f "$STATE_DIR/update/check"; then UPDATE_CHECK=1; fi
      return 0
    fi
    sleep 1
  done
  die 'the service did not start; see: {command}' \
    command "pct exec $ctid -- journalctl -u meshcore-home-gateway"
}

summary() {  # summary CTID: the final message, in the log and in a box
  # the note on the update check has a box of its own: the summary's worst case fills its box
  if (( UPDATE_CHECK )); then log "$(update_note _fill)"; fi
  log "$(summary_text _fill "$1")"
  # 24 rows hold it with the wrapped commands; with --scrolltext, Enter would not close the box
  if (( INTERACTIVE )); then
    if (( UPDATE_CHECK )); then
      whiptail --title "$TITLE" --msgbox -- "$(update_note t)" 12 78 >&2 || true
    fi
    whiptail --title "$TITLE" --msgbox -- "$(summary_text t "$1")" 24 78 >&2 || true
  fi
}

update_note() {  # update_note SAY: what the daily update check shows GitHub (ADR 0039), while
  # the started service has switched it on
  local say=$1
  # Translators: what leaves the container (ADR 0039): translate all of it, add nothing.
  $say 'Once a day the container asks GitHub for a new version, which Home Assistant shows; GitHub sees its public address. Off: [updates] check = false in {config}.' \
    config "$CONFIG"
}

summary_text() {  # summary_text SAY CTID: the final message, in English (SAY _fill, the log) or
  # in the dialogs' language (SAY t, the box): one set of texts. Commands for the user: pct exec
  # takes the host's PATH, which may lack /usr/local/bin
  local say=$1 ctid=$2 login posture selftest update head radio rows user=${OUT[mqtt.username]-}
  case $SELF_TEST in  # self_test's result
    passed) selftest=$($say 'passed') ;;
    problems)
      selftest=$($say 'problems found (see above): {command}' \
        command "pct exec $ctid -- /usr/local/bin/meshcore-home-gateway doctor") ;;
    unchecked) selftest=$($say 'not run (version {version} has no doctor command)' version "$VERSION") ;;
    *) selftest=$($say 'not run (the broker login failed)') ;;
  esac
  case $BROKER_LOGIN in  # check_broker's result
    accepted) login=$($say 'login accepted') ;;
    unchecked)
      login=$($say 'not checked (version {version} cannot; check after --update)' \
        version "$VERSION") ;;
    failed) login=$($say 'login failed (see above), the service keeps trying') ;;
    *) login=$($say 'login not checked') ;;
  esac
  # the connection's security as chosen (OPS-010): without TLS everything crosses the network
  # in the clear, and without a user name the broker may let anyone in
  case ${OUT[mqtt.tls]-false}/${user:+user} in
    # Translators: security text (docs/translations.md).
    true/user) posture=$($say "TLS, user '{user}'" user "$user") ;;
    # Translators: security text (docs/translations.md).
    true/) posture=$($say 'TLS, no user name') ;;
    # Translators: security text (docs/translations.md).
    */user) posture=$($say "no TLS, user '{user}'" user "$user") ;;
    # Translators: security text (docs/translations.md).
    *) posture=$($say 'no TLS, no user name') ;;
  esac
  update="$(invocation) --update $ctid"
  if [[ $SOURCE == release ]] && prerelease; then   # its own installer would install it again
    update=$($say 'the installer of a newer release ({releases}) with -- --update {ctid}' \
      releases "$RELEASES" ctid "$ctid")
  fi
  head=$($say 'meshcore-home-gateway {version} runs in container {ctid}.' \
    version "$VERSION" ctid "$ctid")
  if [[ ${OUT[radio.transport]} == serial ]]; then
    radio=$($say 'The container starts only while the radio is plugged in.
After re-plugging the radio: {command}' command "pct reboot $ctid")
  else
    probe_args   # the address as probe takes it: an IPv6 address in brackets
    # Translators: security text (docs/translations.md): translate all of it, add nothing.
    radio=$($say 'The radio is reached over TCP without authentication ({address}): whoever reaches it can control it and read its private key.' \
      address "${PROBE[1]}")
  fi
  # Translators: the values start in one column; they are commands to copy, but {login} and
  # {posture} (how the broker connection is secured) and {selftest} (the result of the
  # gateway's own check after the start).
  rows=$($say 'Broker:       {login} ({posture})
Self-test:    {selftest}
Logs:         {logs}
Check:        {check}
Reconfigure:  {reconfigure}
Update:       {update}' \
    login "$login" posture "$posture" selftest "$selftest" \
    logs "pct exec $ctid -- journalctl -u meshcore-home-gateway -f" \
    check "pct exec $ctid -- /usr/local/bin/meshcore-home-gateway check-config" \
    reconfigure "$(invocation) --reconfigure $ctid" update "$update")
  # the radio right after the first line: whiptail cuts the end of what its box does not hold,
  # and a long user name or command makes the rows longer, not the warning about TCP
  printf '%s' "$head"$'\n'"$radio"$'\n\n'"$rows"
}

# --- modes ----------------------------------------------------------------------------------

# --- the settings review (ADR 0036) -----------------------------------------------------------

installed_version() {  # installed_version CTID: the version of meshcore-home-gateway there
  local version
  version=$(in_ct "$1" meshcore-home-gateway --version) && version=${version##* }
  [[ $version =~ ^[0-9][0-9A-Za-z.+-]*$ ]] \
    || die 'cannot read the version of meshcore-home-gateway in container {ctid}' ctid "$1"
  printf '%s' "$version"
}

review_menu() {  # review_menu HEIGHT TEXT DEFAULT WORD LABEL...: the word chosen, by whiptail or
  # numbered prompts (digits, no translated letters); an empty line takes DEFAULT
  local height=$1 text=$2 default=$3 n i pick=1 reply
  shift 3
  local -a items=("$@")
  n=$(( ${#items[@]} / 2 ))
  if type -P whiptail >/dev/null; then
    whiptail --title "$TITLE" --notags --default-item "$default" --menu -- "$text" "$height" 78 \
      "$n" "${items[@]}" 3>&1 1>&2 2>&3 || die cancelled
    return
  fi
  printf '\n%s\n' "$text" >&2
  for (( i = 0; i < n; i++ )); do
    if [[ ${items[2 * i]} == "$default" ]]; then pick=$(( i + 1 )); fi
    printf '  %d  %s\n' $(( i + 1 )) "${items[2 * i + 1]}" >&2
  done
  while :; do
    printf '%s ' "$(t 'Choice [{number}]:' number "$pick")" >&2
    IFS= read -r reply || die cancelled
    reply=${reply:-$pick}
    if [[ $reply =~ ^[1-9][0-9]?$ ]] && (( reply <= n )); then
      printf '%s' "${items[2 * (reply - 1)]}"
      return
    fi
  done
}

review_item() {  # review_item KEY: one item's menu (from review's tables), its answer word
  local word label
  local -a menu=()
  while IFS=$'\t' read -r word label; do
    if [[ -n $word ]]; then menu+=("$word" "$(printf '%b' "$label")"); fi
  done <<<"${labels[$1]}"
  review_menu 20 "$(printf '%b' "${text[$1]}")" "${pre[$1]}" "${menu[@]}"
}

# review CTID PROGRAM FROM KEEP HEADER NOW: what PROGRAM's version recommends or changed since
# FROM, asked in a terminal, else decided by the answers' review lines. A new configuration goes
# to $CONFIG.new, checked with PROGRAM, and KEEP becomes where the old one goes. The texts come
# from the program, in the file's language; HEADER and NOW (the label of going on) from here.
review() {
  local ctid=$1 program=$2 from=$3 keep=$4 header=$5 now=$6 lines tag a b c d e f plan
  local language=en bulk="" decisions="" answer key err=$WORK/review
  local -a keys=() asked=() bulk_menu=() options=() menu=() rest=()
  local -A effect=() pre=() text=() labels=() decided=()
  in_ct "$ctid" /usr/bin/python3 -I "$program" config review --help >/dev/null 2>&1 || {
    log "meshcore-home-gateway in container $ctid has no settings review"
    return 0
  }
  lines=$(in_ct "$ctid" /usr/bin/python3 -I "$program" config review --config "$CONFIG" \
    --from-version "$from" --state-dir "$STATE_DIR" --list 2>"$err") \
    || { cat -- "$err" >&2; die 'the settings review failed (see above)'; }
  while IFS=$'\t' read -r tag a b c d e f; do
    case $tag in
      header) language=$c ;;
      item)
        [[ $a =~ ^[a-z_.]+$ ]] || continue   # checked before it becomes a subscript
        keys+=("$a"); effect[$a]=$c; pre[$a]=$d; text[$a]=$f
        if [[ $e == yes ]]; then asked+=("$a"); fi ;;
      choice) if [[ $a =~ ^[a-z_.]+$ ]]; then labels[$a]+=$b$'\t'$c$'\n'; fi ;;
      bulk) bulk=$a ;;
      bulk_choice) bulk_menu+=("$a" "$(printf '%b' "$b")") ;;
    esac
  done <<<"$lines"
  (( ${#keys[@]} )) || return 0
  if (( INTERACTIVE )) && [[ -t 0 ]]; then
    if [[ $L10N_LANG == en && $language =~ ^[a-z]{2}$ && -v "L10N_NAME[$language]" ]]; then
      use_language "$language"
    fi
    if [[ -n $bulk ]]; then
      answer=$(review_menu 20 "$(printf '%b' "$bulk")" recommended "${bulk_menu[@]}")
      for key in "${asked[@]}"; do
        if [[ $answer == recommended && ${effect[$key]} == neutral ]]; then
          decided[$key]=recommended
        elif [[ $answer == later && $'\n'${labels[$key]} == *$'\n'later$'\t'* ]]; then
          decided[$key]=later
        fi
      done
    fi
    for key in "${asked[@]}"; do
      [[ -v "decided[$key]" ]] || decided[$key]=$(review_item "$key")
    done
    while :; do  # the final screen
      decisions=$(for key in "${!decided[@]}"; do printf '%s=%s\n' "$key" "${decided[$key]}"; done)
      plan=$(printf '%s\n' "$decisions" | in_ct_input "$ctid" /usr/bin/python3 -I "$program" \
        config review --config "$CONFIG" --from-version "$from" --state-dir "$STATE_DIR" \
        --plan - 2>"$err") \
        || { cat -- "$err" >&2; die 'the settings review failed (see above)'; }
      menu=(now "$now")
      rest=()
      for key in "${keys[@]}"; do [[ -v "decided[$key]" ]] || rest+=("$key"); done
      if (( ${#rest[@]} )); then menu+=(each "$(t 'Go through the changes one by one')"); fi
      menu+=(cancel "$(t 'Cancel')")
      answer=$(review_menu 24 "$header

$plan
$(t 'If anything changes, the configuration before is kept as {file}.' file "${keep##*/}")" \
        now "${menu[@]}")
      case $answer in
        now) break ;;
        each) for key in "${rest[@]}"; do decided[$key]=$(review_item "$key"); done ;;
        *) die cancelled ;;
      esac
    done
  else
    options=(--unattended)
    decisions=$(for key in "${!ANSWERS[@]}"; do
      if [[ $key == review || $key == review.* ]]; then printf '%s=%s\n' "$key" "${ANSWERS[$key]}"; fi
    done)
  fi
  # answers that change nothing write no file: none from an earlier run may stand for one
  in_ct "$ctid" rm -f "$CONFIG.new" >&2
  printf '%s\n' "$decisions" | in_ct_input "$ctid" /usr/bin/python3 -I "$program" config review \
    --config "$CONFIG" --from-version "$from" --state-dir "$STATE_DIR" "${options[@]}" \
    --apply - --output "$CONFIG.new" --group meshcore-home-gateway >&2 \
    || die 'the answers to the settings review were refused (see above)'
  in_ct "$ctid" test -f "$CONFIG.new" || return 0
  in_ct "$ctid" /usr/bin/python3 -I "$program" check-config --config "$CONFIG.new" >&2 \
    || die 'the reviewed configuration was not accepted (see above)'
  KEEP=$keep
}

install() {
  local template
  pass_settings
  choose_setup
  ask_container
  ask_radio
  ask_bridge
  check_settings   # from a checkout; otherwise right after the installation in the container
  confirm_install
  template=$(choose_template "${CT[template_storage]}")
  create_container "$template"
  start_container "${CT[id]}"
  if [[ ${OUT[radio.transport]} == serial ]]; then check_device_group "${CT[id]}"; fi
  install_service "${CT[id]}"
  if language_dropped; then
    log "meshcore-home-gateway $VERSION in container ${CT[id]} has no setting" \
      "homeassistant.language: the names in Home Assistant stay English"
  fi
  if [[ $SOURCE != checkout ]]; then check_settings_in "${CT[id]}"; fi
  check_broker "${CT[id]}"
  choose_targets "${CT[id]}"
  choose_profile "${CT[id]}"
  configure "${CT[id]}"
  start_service "${CT[id]}"
  CREATED=""
  self_test "${CT[id]}"
  summary "${CT[id]}"
}

update() {
  local ctid=$1 key
  ct_running "$ctid" || die 'container {ctid} is not running' ctid "$ctid"
  in_ct "$ctid" test -f "$CONFIG" \
    || die 'container {ctid} has no meshcore-home-gateway installation ({path} is missing)' \
      ctid "$ctid" path "$CONFIG"
  for key in "${!ANSWERS[@]}"; do  # passing an installation's answers again must not reconfigure
    if [[ $INSTALLER_KEYS != *" $key "* && $key != review.* ]]; then
      log "--update ignores the settings in the answers file; --reconfigure $ctid applies them"
      break
    fi
  done
  # the review compares with the version installed (ADR 0036); one it cannot read has none
  FROM=$(in_ct "$ctid" meshcore-home-gateway --version 2>/dev/null) && FROM=${FROM##* } || FROM=""
  [[ $FROM =~ ^[0-9][0-9A-Za-z.+-]*$ ]] || FROM=""
  install_service "$ctid"
  in_ct "$ctid" systemctl restart meshcore-home-gateway >&2 \
    || die 'the service did not restart; see: {command}' \
      command "pct exec $ctid -- journalctl -u meshcore-home-gateway"
  log "container $ctid runs meshcore-home-gateway $VERSION"
  if [[ -n $KEEP ]]; then log "the configuration before is kept as $KEEP"; fi
  self_test "$ctid"
  if [[ $SELF_TEST == problems ]]; then
    log "the service keeps running; to go back to the version before: docs/deployment.md, Roll back"
    if [[ -n $KEEP ]]; then
      log "with that roll back, put the configuration before back first:" \
        "pct exec $ctid -- cp -p $KEEP $CONFIG"
    fi
  fi
}

review_installed() {  # --review CTID: the settings review against the version installed there
  local ctid=$1 version
  ct_running "$ctid" || die 'container {ctid} is not running' ctid "$ctid"
  in_ct "$ctid" test -f "$CONFIG" \
    || die 'container {ctid} has no meshcore-home-gateway installation ({path} is missing)' \
      ctid "$ctid" path "$CONFIG"
  version=$(installed_version "$ctid")
  VERSION=$version TITLE="meshcore-home-gateway $version"
  review_switch "$ctid" "$version"
  if [[ -z $KEEP ]]; then log "container $ctid: the configuration stays as it is"; return 0; fi
  in_ct "$ctid" systemctl restart meshcore-home-gateway >&2 \
    || die 'the service did not restart; see: {command}' \
      command "pct exec $ctid -- journalctl -u meshcore-home-gateway"
  self_test "$ctid"
}

review_switch() {  # review_switch CTID VERSION: the review with the installed program, and the
  # configuration it wrote put in place, the old one kept as config.toml.VERSION.review
  local ctid=$1 version=$2
  STAGED=$ctid   # die removes a configuration the review wrote
  review "$ctid" "$LIB/current.pyz" "$version" "$CONFIG.$version.review" \
    "$(t 'Settings of container {ctid}, meshcore-home-gateway {version}.' ctid "$ctid" \
      version "$version")" "$(t 'Apply now')"
  if [[ -n $KEEP ]]; then
    in_ct "$ctid" /usr/bin/python3 -I "$LIB/current.pyz" install switch \
      --config-new "$CONFIG.new" --keep "$KEEP" >&2 \
      || die 'the reviewed configuration was not put in place in container {ctid} (see above)' \
        ctid "$ctid"
    log "the configuration before is kept as $KEEP"
  fi
  STAGED=""
}

reconfigure() {
  local ctid=$1 key version
  for key in "${!ANSWERS[@]}"; do  # the container and the radio connection stay as installed
    case $key in
      radio.choice|ct.*)
        die '--reconfigure cannot apply the answer {key} (see docs/deployment.md)' key "$key" ;;
    esac
  done
  ct_running "$ctid" || die 'container {ctid} is not running' ctid "$ctid"
  load_current "$ctid"
  version=$(in_ct "$ctid" meshcore-home-gateway --version) && version=${version##* }
  [[ $version =~ ^[0-9][0-9A-Za-z.+-]*$ ]] \
    || die 'cannot read the version of meshcore-home-gateway in container {ctid}' ctid "$ctid"
  # what runs there, not this installer; it also renders the configuration, not a checkout's own
  VERSION=$version TITLE="meshcore-home-gateway $version" OWN_PROGRAM=0
  pass_settings
  choose_setup
  ask_bridge
  if [[ ${OUT[radio.transport]} == tcp ]] && ! accept_tcp; then
    die 'a radio over TCP needs radio.tcp_unauthenticated = true; for USB, install a new container'
  fi
  check_settings_in "$ctid"   # with the version installed there, which renders the configuration
  check_broker "$ctid"   # while the service still runs
  STOPPED=$ctid   # first: an interruption during the stop also starts the service again
  in_ct "$ctid" systemctl stop meshcore-home-gateway >&2   # the radio accepts a single client
  choose_targets "$ctid"
  choose_profile "$ctid"
  # configure writes both files: die puts them back until the review is done
  in_ct "$ctid" bash -c "set -e
    rm -f $CONFIG.reconfigure $PASSWORD_FILE.reconfigure
    cp -p $CONFIG $CONFIG.reconfigure
    if [ -e $PASSWORD_FILE ]; then cp -p $PASSWORD_FILE $PASSWORD_FILE.reconfigure; fi" >&2 \
    || die 'cannot copy the configuration in container {ctid} (see above)' ctid "$ctid"
  RESTORE=$ctid
  configure "$ctid"
  review_switch "$ctid" "$version"   # the file is written again anyway (ADR 0036)
  STOPPED="" RESTORE=""
  in_ct "$ctid" rm -f "$CONFIG.reconfigure" "$PASSWORD_FILE.reconfigure" >&2 || true
  start_service "$ctid"
  self_test "$ctid"
  summary "$ctid"
}

main() {
  local mode=install ctid=""
  while (( $# )); do
    case $1 in
      --answers) [[ $# -ge 2 ]] || die '--answers needs a file'; INTERACTIVE=0; load_answers "$2"; shift 2 ;;
      --update) [[ $# -ge 2 ]] || die '--update needs a container ID'; mode=update; ctid=$2; shift 2 ;;
      --reconfigure) [[ $# -ge 2 ]] || die '--reconfigure needs a container ID'; mode=reconfigure; ctid=$2; shift 2 ;;
      --review) [[ $# -ge 2 ]] || die '--review needs a container ID'; mode=review; ctid=$2; shift 2 ;;
      --release)
        [[ $# -ge 2 && $2 =~ ^[0-9][0-9A-Za-z.+-]*$ ]] || die '--release needs a version, e.g. 0.1.0'
        [[ $SOURCE != ref ]] || die '--release and --ref exclude each other'
        SOURCE=release PICKED=$2 VERSION=$2; shift 2 ;;
      --ref)
        [[ $# -ge 2 && $2 =~ ^[A-Za-z0-9][A-Za-z0-9._/-]*$ ]] \
          || die '--ref needs a branch, tag or commit, e.g. main'
        [[ $SOURCE != release ]] || die '--release and --ref exclude each other'
        SOURCE=ref REF=$2; shift 2 ;;
      -h|--help) usage; exit 0 ;;
      *) die 'unknown option {option} (see --help)' option "$1" ;;
    esac
  done
  detect_source
  preflight "$mode"
  WORK=$(mktemp -d)
  # an update and a review speak the configuration's language, without a menu (ADR 0036)
  if (( INTERACTIVE )) && [[ $mode != update && $mode != review ]]; then choose_language "$mode"; fi
  case $mode in
    install) install ;;
    update) update "$ctid" ;;
    reconfigure) reconfigure "$ctid" ;;
    review) review_installed "$ctid" ;;
  esac
}

main "$@"
