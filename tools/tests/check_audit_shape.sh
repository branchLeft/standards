#!/usr/bin/env bash
# Checks the audit script can only read: every gh api call in it is a GET with no request
# body. Usage: check_audit_shape.sh <audit-script>. Prints one line per violation, exits
# non-zero on any; unrecognised constructs fail closed. Portable: no regex intervals or
# GNU-only features.
set -uo pipefail

AUDIT="${1:-}"

violations=0
report() { # message
  printf '%s\n' "$1"
  violations=$((violations + 1))
}

strip_comments() { # file
  grep -vE '^[[:space:]]*#' "$1"
}

join_continuations() { # file: a line ending in a backslash joins the next line
  strip_comments "$1" | sed -e ':a' -e '/\\$/N' -e 's/\\\n//' -e 'ta'
}

is_get() { # word
  case "$1" in
    [Gg][Ee][Tt]) return 0 ;;
    *) return 1 ;;
  esac
}

unquote() { # word
  local stripped="${1//\"/}"
  printf '%s' "${stripped//\'/}"
}

# A word without the shell punctuation and quotes around it, so "gh", $(gh and
# gh; all read as gh.
bare_word() { # word
  local word="${1##*[;&|(\`\{]}"
  unquote "${word%%[;&|)]*}"
}

# Refuses any gh api call whose words could write: a non-GET method, or a flag
# that sends a request body. The api word may follow gh after other words, as
# in gh --hostname example.com api. Words run to the next | || && ; or ).
check_gh_api_reads() { # file message
  local file="$1" message="$2" line i word value state
  local -a words
  while IFS= read -r line; do
    read -r -a words <<< "$line"
    state=seek_gh
    for ((i = 0; i < ${#words[@]}; i++)); do
      case "$state" in
        seek_gh) [ "$(bare_word "${words[i]}")" = gh ] && state=seek_api ;;
        seek_api) [ "$(bare_word "${words[i]}")" = api ] && state=in_call ;;
        in_call)
          word="$(unquote "${words[i]}")"
          case "$word" in
            '|'|'||'|'&&'|';'|')') state=seek_gh ;;
            -X|--method)
              i=$((i + 1))
              value="$(unquote "${words[i]:-}")"
              is_get "$value" || report "$message" ;;
            -X*) is_get "${word#-X}" || report "$message" ;;
            --method=*) is_get "${word#--method=}" || report "$message" ;;
            -f|-F|--field|--raw-field|--input|-f*|-F*|--field=*|--raw-field=*|--input=*)
              report "$message" ;;
          esac ;;
      esac
    done
  done < <(join_continuations "$file")
}

# Tests that only look at the path come first, so a FIFO is never opened.
check_input_file() { # file
  if [ ! -e "$1" ]; then
    report "cannot read $1"
  elif [ ! -f "$1" ]; then
    report "not a regular file: $1"
  elif [ ! -r "$1" ]; then
    report "cannot read $1"
  fi
}

[ "$#" -eq 1 ] || { echo 'usage: check_audit_shape.sh <audit-script>' >&2; exit 2; }
check_input_file "$AUDIT"
if [ "$violations" -eq 0 ]; then
  check_gh_api_reads "$AUDIT" 'audit script runs gh api with a non-GET method or a request-body flag'
fi
[ "$violations" -eq 0 ]
