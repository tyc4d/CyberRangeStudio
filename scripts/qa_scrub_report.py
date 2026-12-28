"""Remove a typed secret from Playwright HTML reports (Playwright records the text of fill() calls).
usage: qa_scrub_report.py <file holding the secret> <index.html>..."""
import base64
import io
import re
import sys
import zipfile
from pathlib import Path

secret = Path(sys.argv[1]).read_text().strip().encode()
for name in sys.argv[2:]:
    html = Path(name).read_text(encoding="utf-8")
    m = re.search(r"data:application/zip;base64,([A-Za-z0-9+/=]+)", html)
    src, out = zipfile.ZipFile(io.BytesIO(base64.b64decode(m.group(1)))), io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for n in src.namelist():
            z.writestr(n, src.read(n).replace(secret, b"[redacted]"))
    Path(name).write_text(html[:m.start(1)] + base64.b64encode(out.getvalue()).decode() + html[m.end(1):], encoding="utf-8")
