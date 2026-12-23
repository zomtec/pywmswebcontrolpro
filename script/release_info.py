"""Read the version to release and its release notes from the changelog."""

import argparse
import re
import sys
from pathlib import Path

UNRELEASED = "Unreleased"
VERSION = re.compile(r"\d+\.\d+\.\d+(?P<pre>(a|b|rc)\d+)?")
BLOCK_START = re.compile(r"\s*([-*+] |\d+\. |#|\||>)")


def unwrap(text: str) -> str:
    """Join wrapped lines, GitHub shows every line break of a release text."""
    lines: list[str] = []
    fenced = joinable = False
    for line in text.splitlines():
        fence = line.lstrip().startswith("```")
        plain = bool(line.strip()) and not (fenced or fence)
        if joinable and plain and not BLOCK_START.match(line):
            lines[-1] += f" {line.strip()}"
        else:
            lines.append(line)
        fenced ^= fence
        joinable = plain and not line.lstrip().startswith(("#", "|"))
    return "\n".join(lines).strip() + "\n"


def top_section(changelog: str) -> tuple[str, str]:
    """Return heading and text of the newest section."""
    parts = re.split(r"^## +(.*)$", changelog, maxsplit=2, flags=re.MULTILINE)
    if len(parts) < 3:
        raise ValueError("CHANGELOG.md has no '## <version>' section")
    return parts[1].strip(), parts[2].strip()


def release_info(root: Path) -> tuple[str | None, str]:
    """Return version and notes, the version is None while unreleased."""
    heading, text = top_section((root / "CHANGELOG.md").read_text(encoding="utf-8"))
    if heading == UNRELEASED:
        return None, ""
    if not VERSION.fullmatch(heading):
        raise ValueError(f"'## {heading}' is neither a version nor '## {UNRELEASED}'")
    if not text:
        raise ValueError(f"The changelog section of {heading} is empty")
    return heading, unwrap(text)


def main() -> None:
    """Write the notes file and print the step outputs of the release workflow."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--notes", type=Path, required=True)
    args = parser.parse_args()
    version, notes = release_info(Path.cwd())
    args.notes.write_text(notes, encoding="utf-8")
    match = VERSION.fullmatch(version or "")
    sys.stdout.write(f"version={version or ''}\n")
    sys.stdout.write(f"prerelease={'true' if match and match['pre'] else 'false'}\n")


if __name__ == "__main__":
    main()
