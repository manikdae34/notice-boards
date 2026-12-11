"""Compile locale/*/LC_MESSAGES/django.po into .mo files without GNU gettext.

Django's own `compilemessages` needs the gettext tools installed. Use that if
you have them; otherwise run:  python scripts/compile_messages.py
Supports plain msgid/msgstr entries and plurals (msgid_plural/msgstr[n]);
not message contexts, which this project doesn't use.
"""

import ast
import re
import struct
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PLURAL_STR = re.compile(r"msgstr\[(\d+)\] ")


def parse_po(path):
    entries = {}
    msgid = plural = None
    forms = {}       # msgstr index -> text (index 0 only for plain entries)
    section = None   # what a continuation line ("...") belongs to

    def flush():
        if msgid is None or not forms or not all(forms.values()):
            return
        if plural is None:
            entries[msgid] = forms[0]
        else:  # .mo stores plurals as "singular\0plural" -> "form0\0form1..."
            entries[msgid + "\0" + plural] = "\0".join(forms[i] for i in sorted(forms))

    for raw in path.read_text(encoding="utf-8").splitlines() + [""]:
        line = raw.strip()
        if line.startswith("msgid "):
            flush()
            msgid, plural, forms, section = ast.literal_eval(line[6:]), None, {}, "id"
        elif line.startswith("msgid_plural "):
            plural, section = ast.literal_eval(line[13:]), "plural"
        elif line.startswith("msgstr "):
            forms[0], section = ast.literal_eval(line[7:]), 0
        elif PLURAL_STR.match(line):
            n = int(PLURAL_STR.match(line).group(1))
            forms[n], section = ast.literal_eval(line[PLURAL_STR.match(line).end():]), n
        elif line.startswith('"'):
            text = ast.literal_eval(line)
            if section == "id":
                msgid += text
            elif section == "plural":
                plural += text
            elif isinstance(section, int):
                forms[section] += text
        elif not line and msgid is not None:
            flush()
            msgid, plural, forms, section = None, None, {}, None
    return entries


def write_mo(entries, path):
    keys = sorted(entries)
    ids = b"".join(k.encode() + b"\0" for k in keys)
    strs = b"".join(entries[k].encode() + b"\0" for k in keys)
    n = len(keys)
    start = 7 * 4 + n * 16
    offsets, o = [], 0
    for k in keys:
        offsets.append((len(k.encode()), start + o))
        o += len(k.encode()) + 1
    str_offsets, o = [], 0
    for k in keys:
        v = entries[k].encode()
        str_offsets.append((len(v), start + len(ids) + o))
        o += len(v) + 1
    out = struct.pack("Iiiiiii", 0x950412DE, 0, n, 7 * 4, 7 * 4 + n * 8, 0, 0)
    out += b"".join(struct.pack("ii", *x) for x in offsets)
    out += b"".join(struct.pack("ii", *x) for x in str_offsets)
    path.write_bytes(out + ids + strs)


if __name__ == "__main__":
    for po in ROOT.glob("locale/*/LC_MESSAGES/*.po"):
        entries = parse_po(po)
        write_mo(entries, po.with_suffix(".mo"))
        print(f"{po.relative_to(ROOT)}: {len(entries) - ('' in entries)} messages")
