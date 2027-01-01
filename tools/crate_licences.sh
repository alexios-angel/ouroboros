#!/usr/bin/env bash
# Writes the licences of all crates whose code is in the compiled module of a wheel, each text
# once.
set -euo pipefail
cd "$(dirname "$0")/.."
crates=$(mktemp -d)
trap 'rm -rf "$crates"' EXIT

cargo vendor --locked --quiet --versioned-dirs "$crates" > /dev/null
# Each crate with its version. Where it comes from a repository, its address and commit follow.
used=$(cargo tree --locked --package ouro-python --edges normal --prefix none --format '{p}' |
  sed -n 's/ (proc-macro)//; s/ (\*)//; /(\//d; s/ v/ /p' | sort -u)
declare -A whose text

while read -r name version address; do
  folder=$crates/$name-$version
  if [[ $address == *#* ]]; then
    # Its licence stands at the root of the repository.
    commit=${address##*#}
    folder=$(echo "${CARGO_HOME:-$HOME/.cargo}"/git/checkouts/*/"${commit:0:7}")
  fi
  # The code of another project inside of a crate has its licence beside it.
  files=$(find "$folder" -maxdepth 4 -type f \
    -iregex '.*/\(un\)?licen[cs]e[^/]*\|.*/copying[^/]*\|.*/notice[^/]*' | sort)
  # A crate without a text names its licence.
  while read -r file; do
    sum=$(sha256sum < "$file")
    whose[$sum]+="$name $version: ${file#"$folder"/}"$'\n'
    text[$sum]=$file
  done <<< "${files:-$folder/Cargo.toml}"
done <<< "$used"

printf '\n\nCrates in the compiled module of a wheel, and their licences\n'
for sum in $(printf '%s\n' "${!whose[@]}" | cut -d' ' -f1 | sort); do
  printf '\n\n%s\n%s\n' "$(printf '=%.0s' {1..72})" "${whose[$sum  -]}"
  cat "${text[$sum  -]}"
done
