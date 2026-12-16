#!/usr/bin/env bash
# Attaches the packages built so far to a release, with their checksums.
#   packaging/attach_release.sh <run id> <tag> <result of the build jobs>
# Runs even when some packages did not build (a platform without a free runner, a failed
# build): the others are attached at once. The job then fails, so that "Re-run failed jobs"
# builds the missing ones; this script runs again and attaches every package of the run,
# earlier attempts included, with one SHA256SUMS.txt for all of them.
set -euo pipefail
run_id=$1 tag=$2 build_result=$3

work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
cd "$work"
# no artifact at all (every build failed) is not an error here: nothing is attached below
gh run download "$run_id" --dir files || echo "No packages to download"
mkdir -p files
find files -type f -name 'NodeHop-*' -exec mv {} . \;

shopt -s nullglob
packages=(NodeHop-*.AppImage NodeHop-*.zip)
if ((${#packages[@]})); then
    sha256sum "${packages[@]}" > SHA256SUMS.txt
    # --clobber: a package built again replaces the old file, so the checksums always match
    gh release upload "$tag" "${packages[@]}" SHA256SUMS.txt --clobber
    echo "Attached: ${packages[*]}"
fi

if [ "$build_result" != success ]; then
    echo "::error::Not every package was built (${#packages[@]} attached). Re-run the failed jobs of this run to add the others."
    exit 1
fi
if ((${#packages[@]} == 0)); then
    echo "::error::The builds passed but no package was found in run $run_id."
    exit 1
fi
