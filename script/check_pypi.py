"""Stop a release whose build differs from the files PyPI already has.

The upload skips existing files, so the tag and the GitHub release would not match
the published package.
"""

import argparse
import hashlib
import json
import sys
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import urlopen

URL = "https://pypi.org/pypi/pywmswebcontrolpro/{}/json"


def published_digests(version: str) -> dict[str, str]:
    """Return the SHA-256 of each file of the version on PyPI."""
    try:
        with urlopen(URL.format(version), timeout=30) as response:
            release = json.load(response)
    except HTTPError as err:
        if err.code != 404:
            raise
        return {}
    return {file["filename"]: file["digests"]["sha256"] for file in release["urls"]}


def differing_files(dist: Path, published: dict[str, str]) -> list[str]:
    """Return the built files that PyPI has with other content."""
    return [
        path.name
        for path in sorted(dist.iterdir())
        if path.name in published
        and hashlib.sha256(path.read_bytes()).hexdigest() != published[path.name]
    ]


def main() -> None:
    """Compare the build with PyPI."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("version")
    parser.add_argument("dist", type=Path)
    args = parser.parse_args()
    if files := differing_files(args.dist, published_digests(args.version)):
        sys.exit(
            f"::error::PyPI already has other content for {', '.join(files)}. "
            f"Version {args.version} cannot be released from this commit, "
            "release a new version."
        )


if __name__ == "__main__":
    main()
