#!/usr/bin/env python3
"""Fill {{placeholders}} in report templates with generated tables/text.
Usage: python build_reports.py <final_submission_dir> <template.md> <out.md> [key=file ...]"""
import re
import sys
from pathlib import Path

F = Path(sys.argv[1])
tpl = Path(sys.argv[2]).read_text()
extra = dict(a.split("=", 1) for a in sys.argv[4:])


def resolve(key):
    if key in extra:
        return Path(extra[key]).read_text().strip()
    for cand in (F / "tables" / f"{key}.md", F / "tables" / f"{key}.txt"):
        if cand.exists():
            return cand.read_text().strip()
    raise KeyError(f"no content for placeholder {key}")


out = re.sub(r"\{\{(\w+)\}\}", lambda m: resolve(m.group(1)), tpl)
Path(sys.argv[3]).write_text(out)
left = re.findall(r"\{\{\w+\}\}", out)
print(f"wrote {sys.argv[3]}; unresolved placeholders: {left}")
