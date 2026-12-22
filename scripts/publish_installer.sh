#!/usr/bin/env bash
# Put finished installers on the GitHub release for this version, replacing an older build of the same file.
set -euo pipefail
version=$(sed -n 's/^__version__ = "\(.*\)"/\1/p' opendive/__init__.py | tr -d '\r')
tag="v$version"
# Two systems can finish at the same moment, so another job may have just created the release.
gh release view "$tag" >/dev/null 2>&1 \
  || gh release create "$tag" --target "$GITHUB_SHA" --title "OpenDive $version" \
       --notes "Installers for OpenDive $version. The README says how to install each one." \
  || gh release view "$tag" >/dev/null
gh release upload "$tag" "$@" --clobber
