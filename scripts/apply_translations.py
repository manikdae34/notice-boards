"""Fill in missing Bangla translations in the .po file, from a simple list.

Reads lines of "English|Bangla" and writes the Bangla into the matching
msgid's msgstr. A translation already in place is never overwritten, unless
it is marked "fuzzy": a fuzzy entry is gettext's own guess, and gettext
ignores it at runtime, so it counts as needing a real translation.
"""

import ast
import sys
from pathlib import Path

PO = Path("locale/bn/LC_MESSAGES/django.po")


def apply(pairs, path=PO):
    lines = path.read_text(encoding="utf-8").splitlines(keepends=True)
    out = []
    i = 0
    applied = 0
    while i < len(lines):
        line = lines[i]
        if not line.startswith("msgid "):
            out.append(line)
            i += 1
            continue

        # The msgid block, which may wrap over several lines.
        msgid = ast.literal_eval(line[6:].strip())
        block = [line]
        i += 1
        while i < len(lines) and lines[i].startswith('"'):
            msgid += ast.literal_eval(lines[i].strip())
            block.append(lines[i])
            i += 1

        # The msgstr block, which may also wrap.
        if i >= len(lines) or not lines[i].startswith("msgstr "):
            out.extend(block)
            continue
        current = ast.literal_eval(lines[i][7:].strip())
        str_block = [lines[i]]
        i += 1
        while i < len(lines) and lines[i].startswith('"'):
            current += ast.literal_eval(lines[i].strip())
            str_block.append(lines[i])
            i += 1

        # A fuzzy marker sits on the comment lines just above the msgid, so
        # it has to be found by looking back through what we have kept.
        fuzzy = any("fuzzy" in comment for comment in out[-len(block) - 4:])

        out.extend(block)
        bangla = pairs.get(msgid)
        if bangla is None:
            out.extend(str_block)  # nothing to say: leave it as it is
            continue
        if current.strip() and not fuzzy:
            out.extend(str_block)  # already translated: leave it alone
            continue

        # Drop the fuzzy marker, otherwise gettext ignores the new text.
        if fuzzy:
            kept = []
            for comment in out[:-len(block)]:
                if comment.startswith("#,"):
                    flags = [f.strip() for f in comment[2:].strip().split(",")]
                    flags = [f for f in flags if f != "fuzzy"]
                    if flags:
                        kept.append("#, " + ", ".join(flags) + "\n")
                    else:
                        kept.append("#\n")
                else:
                    kept.append(comment)
            out = kept + out[-len(block):]

        out.append(f'msgstr "{bangla}"\n')
        applied += 1

    path.write_text("".join(out), encoding="utf-8")
    return applied


def main():
    pairs = {}
    with open(sys.argv[1], encoding="utf-8") as f:
        for raw in f:
            raw = raw.strip()
            if not raw or "|" not in raw:
                continue
            english, bangla = raw.split("|", 1)
            pairs[english.strip()] = bangla.strip()
    applied = apply(pairs)
    print(f"translated {applied} of {len(pairs)} strings")


if __name__ == "__main__":
    main()
