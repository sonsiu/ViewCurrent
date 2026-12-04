"""Build out/report.html from out/export.json and report_template.html (offline, no libraries)."""

import os
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
TEMPLATE = Path(__file__).with_name("report_template.html")
PLACEHOLDER = "/*__EXPORT_JSON__*/"


def build(export_text, template_text):
    # "<" escaped so titles like "</script>" cannot end the data block; JSON.parse restores it.
    return template_text.replace(PLACEHOLDER, export_text.replace("<", "\\u003c"), 1)


def main(export=ROOT / "out" / "export.json", out=ROOT / "out" / "report.html"):
    html = build(Path(export).read_text(encoding="utf-8"), TEMPLATE.read_text(encoding="utf-8"))
    tmp = Path(out).with_suffix(".tmp")
    tmp.write_text(html, encoding="utf-8")
    os.replace(tmp, out)
    print(f"Report: {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
