#!/usr/bin/env python3

"""
Verify that internal markdown and HTML anchor links in generated MAVLink
message documentation resolve to real files and anchors.

Intended to run as a post-processing check after doc/mavlink_xml_to_markdown.py.
Exits with status 1 if any broken link is found.
"""

import argparse
import os
import re
import sys

CUSTOM_ANCHOR_RE = re.compile(r"\{#([^}]+)\}")
HTML_ID_RE = re.compile(r"<(?:a|span)\s+[^>]*\bid=['\"]([^'\"]+)['\"]")
HEADING_RE = re.compile(r"^#{1,6}\s+(.+?)\s*$")
MARKDOWN_LINK_RE = re.compile(r"(?<!!)\[[^\]]+\]\(([^)]+)\)")
HTML_HREF_RE = re.compile(r"<a\s+[^>]*\bhref=['\"]([^'\"]+)['\"]")
BACKTICK_LINK_RE = re.compile(r"`\[[^\]]+\]\(([^)]+)\)`")


def collect_anchors(md_text):
    """Return the set of anchor IDs rendered on a generated markdown page."""
    anchors = set()
    in_fence = False
    for line in md_text.splitlines():
        if line.lstrip().startswith("```"):
            in_fence = not in_fence
            continue
        if in_fence:
            continue

        for match in CUSTOM_ANCHOR_RE.finditer(line):
            anchors.add(match.group(1))
        for match in HTML_ID_RE.finditer(line):
            anchors.add(match.group(1))

        heading_match = HEADING_RE.match(line)
        if heading_match and "{#" not in heading_match.group(1):
            slug = re.sub(r"[^a-z0-9 -]", "", heading_match.group(1).lower())
            slug = re.sub(r"\s+", "-", slug.strip())
            if slug:
                anchors.add(slug)

    return anchors


def resolve_local_target(file_part):
    """Normalize a link target path within the generated messages directory.

    Returns the target markdown filename if the link targets a page in the
    messages directory, or None if it points outside it (e.g. ../guide/...).
    """
    if not file_part:
        return ""

    normalized = file_part.replace("\\", "/")
    if normalized.startswith("./"):
        normalized = normalized[2:]
    if normalized.startswith("../messages/"):
        normalized = normalized[len("../messages/") :]

    # Links to sibling directories (e.g. ../guide/define_xml_element.md) live in
    # mavlink-devguide and cannot be resolved against the generated output alone.
    if "/" in normalized or normalized.startswith(".."):
        return None

    return normalized


def check_directory(messages_dir):
    """Validate all generated markdown files in messages_dir.

    Returns (file_count, link_count, errors).
    """
    if not os.path.isdir(messages_dir):
        return 0, 0, [f"Directory does not exist: {messages_dir}"]

    pages = {}
    for filename in sorted(os.listdir(messages_dir)):
        if filename.endswith(".md"):
            path = os.path.join(messages_dir, filename)
            with open(path, encoding="utf-8") as handle:
                pages[filename] = handle.read()

    if not pages:
        return 0, 0, [f"No markdown files found in: {messages_dir}"]

    page_anchors = {name: collect_anchors(text) for name, text in pages.items()}
    errors = []
    link_count = 0

    for filename, text in pages.items():
        in_fence = False
        for line_no, line in enumerate(text.splitlines(), 1):
            if line.lstrip().startswith("```"):
                in_fence = not in_fence
                continue
            if in_fence:
                continue

            for bt_match in BACKTICK_LINK_RE.finditer(line):
                errors.append(
                    f"{filename}:{line_no}: literal backtick-wrapped link "
                    f"{bt_match.group(0)}"
                )

            targets = [m.group(1) for m in MARKDOWN_LINK_RE.finditer(line)]
            targets.extend(m.group(1) for m in HTML_HREF_RE.finditer(line))

            for raw_target in targets:
                target = raw_target.strip()
                if not target or target.startswith(("http://", "https://", "mailto:")):
                    continue

                if "#" in target:
                    file_part, anchor = target.split("#", 1)
                else:
                    file_part, anchor = target, ""

                local_file = resolve_local_target(file_part)
                if local_file is None:
                    continue

                link_count += 1
                target_file = filename if local_file == "" else local_file

                if target_file not in page_anchors:
                    errors.append(
                        f"{filename}:{line_no}: broken link '{target}' "
                        f"(target file '{target_file}' not found)"
                    )
                    continue

                if anchor and anchor not in page_anchors[target_file]:
                    errors.append(
                        f"{filename}:{line_no}: broken link '{target}' "
                        f"(anchor '#{anchor}' not found in '{target_file}')"
                    )

    return len(pages), link_count, errors


def main():
    parser = argparse.ArgumentParser(
        description="Verify internal links in generated MAVLink markdown docs."
    )
    parser.add_argument(
        "messages_dir",
        nargs="?",
        default="./messages/",
        help="Path to generated Markdown directory (default: ./messages/)",
    )
    args = parser.parse_args()

    file_count, link_count, errors = check_directory(args.messages_dir)
    if errors:
        for error in errors:
            print(error, file=sys.stderr)
        print(
            f"Checked {file_count} files ({link_count} internal links): "
            f"{len(errors)} broken",
            file=sys.stderr,
        )
        return 1

    print(f"Checked {file_count} files ({link_count} internal links): 0 broken")
    return 0


if __name__ == "__main__":
    sys.exit(main())
