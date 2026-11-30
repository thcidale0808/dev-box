#!/usr/bin/env python3
"""lazygit diff renderer: show the full NEW or OLD version of each file in a diff.

lazygit pipes the diff on stdin (stdinFilter). Each file's `index <old>..<new>` line
names the old/new blobs; we print that blob's full content, syntax-highlighted by bat.
When the new blob isn't in the object store (uncommitted changes), the working-tree
file is used instead.

Usage: version-view.py new|old [width]
"""

import os
import re
import subprocess
import sys

THEME = "tokyonight_night"
ANSI_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
ZERO_RE = re.compile(r"^0+$")


def parse(diff):
    files, cur = [], None
    for raw in diff.splitlines():
        line = ANSI_RE.sub("", raw)
        m = re.match(r"^diff --git (?:\"?a/)(.*?)\"? (?:\"?b/)(.*?)\"?$", line)
        if m:
            cur = {"old_path": m.group(1), "new_path": m.group(2), "old": None, "new": None}
            files.append(cur)
            continue
        if cur is None:
            continue
        m = re.match(r"^index ([0-9a-f]+)\.\.([0-9a-f]+)", line)
        if m:
            cur["old"], cur["new"] = m.group(1), m.group(2)
        elif line.startswith("new file mode"):
            cur["old"] = "0"
        elif line.startswith("deleted file mode"):
            cur["new"] = "0"
        elif line.startswith("rename from "):
            cur["old_path"] = line[len("rename from "):]
        elif line.startswith("rename to "):
            cur["new_path"] = line[len("rename to "):]
        elif line.startswith("@@"):
            cur = None  # header done; ignore hunk bodies
    return files


def blob_content(blob):
    if not blob or ZERO_RE.match(blob):
        return None
    res = subprocess.run(["git", "cat-file", "-p", blob], capture_output=True)
    return res.stdout if res.returncode == 0 else None


def render(content, path, width):
    cmd = ["bat", "--color=always", "--paging=never", f"--theme={THEME}",
           "--style=numbers", "--decorations=always", f"--file-name={path}"]
    if width:
        cmd.append(f"--terminal-width={width}")
    try:
        res = subprocess.run(cmd, input=content, capture_output=True)
        sys.stdout.buffer.write(res.stdout if res.returncode == 0 else content)
    except FileNotFoundError:  # bat missing: plain text
        sys.stdout.buffer.write(content)


def main():
    mode = sys.argv[1] if len(sys.argv) > 1 else "new"
    width = sys.argv[2] if len(sys.argv) > 2 else None
    diff = sys.stdin.read()
    files = parse(diff)
    if not files:
        sys.stdout.write(diff)  # not a diff (e.g. a commit summary): pass through
        return
    color = "\x1b[38;2;255;158;100m" if mode == "new" else "\x1b[38;2;122;162;247m"
    reset = "\x1b[0m"
    label = "NEW version" if mode == "new" else "ORIGINAL version"
    for i, f in enumerate(files):
        path = f["new_path"] if mode == "new" else f["old_path"]
        if i:
            sys.stdout.write("\n")
        sys.stdout.write(f"{color}━━ {label}: {path}{reset}\n")
        sys.stdout.flush()
        blob = f[mode]
        if blob and ZERO_RE.match(blob):
            msg = "(file is new; there is no original version)" if mode == "old" \
                else "(file was deleted; there is no new version)"
            sys.stdout.write(f"{msg}\n")
            continue
        content = blob_content(blob)
        if content is None and mode == "new" and os.path.isfile(path):
            with open(path, "rb") as fh:
                content = fh.read()
        if content is None:
            sys.stdout.write("(content not available)\n")
            continue
        render(content, path, width)
        sys.stdout.flush()


if __name__ == "__main__":
    try:
        main()
    except BrokenPipeError:
        pass
