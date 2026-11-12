"""Syntax-checks the inline <script> blocks of Jinja templates with node.

Jinja expressions are swapped for placeholders first, so what node sees is
valid JavaScript with the template tags stripped rather than a parse error at
the first {{ }}.
"""
import io
import os
import re
import subprocess
import sys
import tempfile

BACKEND = sys.argv[1]
TEMPLATES = sys.argv[2:]

out = tempfile.mkdtemp()
failures = 0
for rel in TEMPLATES:
    path = os.path.join(BACKEND, rel)
    source = io.open(path, encoding="utf-8").read()
    blocks = re.findall(r"<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>", source, re.S)
    js = "\n;\n".join(blocks)
    js = re.sub(r"\{\{.*?\}\}", '"jinja"', js, flags=re.S)
    js = re.sub(r"\{%.*?%\}", "", js, flags=re.S)
    tmp = os.path.join(out, os.path.basename(rel) + ".js")
    io.open(tmp, "w", encoding="utf-8").write(js)
    result = subprocess.run(["node", "--check", tmp], capture_output=True, text=True)
    print(("  OK    " if result.returncode == 0 else "  FAIL  ") + rel)
    if result.returncode:
        failures += 1
        print(result.stderr[:500])

print("failures:", failures)
sys.exit(1 if failures else 0)
