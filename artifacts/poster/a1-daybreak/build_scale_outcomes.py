#!/usr/bin/env python3
"""Build fig-scale-outcomes.svg (section 7 outcome bar) from the eval-200 aggregate CSV.

The counts come only from the CSV at one git commit; nothing is typed by hand.

  python3 build_scale_outcomes.py --repo <eval-200 worktree> --commit <sha> \
      [--csv reports/eval/eval-200-aggregate.csv] [--out file.svg]
  python3 build_scale_outcomes.py --placeholder      # grey [[TBD]] bar for layout work

It also prints every aggregate row so the poster numbers can be cross-checked.
"""
import argparse, csv, io, subprocess, sys
from pathlib import Path

OUT = Path(__file__).with_name("fig-scale-outcomes.svg")
W, H = 216.0, 17.0  # mm, same as #s7 img.ob
BAR_H = 8.0
SEG = [  # (csv metric, legend label, colour)
    ("outcome finished", "completed", "#0F7C80"),
    ("outcome system-blocked", "system-blocked", "#0B2545"),
    ("outcome crashed", "crashed", "#C8641E"),
]
FONT = 'font-family="Noto Sans, DejaVu Sans, sans-serif"'
PT = 0.3528  # mm per pt


def svg(parts):
    vals = [p[0] for p in parts]
    total = sum(v for v in vals if v is not None) or 1
    out = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{W}mm" height="{H}mm" viewBox="0 0 {W} {H}">']
    x = 0.0
    for (v, den, label, col) in parts:
        w = W / len(parts) if v is None else W * v / total
        out.append(f'<rect x="{x:.3f}" y="0" width="{w:.3f}" height="{BAR_H}" fill="{col if v is not None else "#c9ced3"}" stroke="#fff" stroke-width="0.4"/>')
        x += w
    # legend row (16 pt text)
    fs = 16 * PT
    lx = 0.0
    for (v, den, label, col) in parts:
        txt = f"{label} {'[[TBD]]' if v is None else v}/{'[[TBD]]' if den is None else den}"
        out.append(f'<rect x="{lx:.2f}" y="{BAR_H + 2.6:.2f}" width="4" height="4" fill="{col}"/>')
        out.append(f'<text x="{lx + 5.5:.2f}" y="{BAR_H + 6.4:.2f}" font-size="{fs:.3f}" {FONT} fill="#1B1F24">{txt}</text>')
        lx += 5.5 + len(txt) * fs * 0.53 + 6
    out.append("</svg>")
    return "\n".join(out) + "\n"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--repo")
    ap.add_argument("--commit")
    ap.add_argument("--csv", default="reports/eval/eval-200-aggregate.csv")
    ap.add_argument("--placeholder", action="store_true")
    ap.add_argument("--out", default=str(OUT))
    a = ap.parse_args()
    out = Path(a.out)
    if a.placeholder:
        out.write_text(svg([(None, None, l, c) for (_, l, c) in SEG]))
        print("wrote placeholder", out)
        return
    if not (a.repo and a.commit):
        sys.exit("need --repo and --commit (or --placeholder)")
    text = subprocess.run(["git", "-C", a.repo, "show", f"{a.commit}:{a.csv}"],
                          check=True, capture_output=True, text=True).stdout
    rows = {r["metric"]: r for r in csv.DictReader(io.StringIO(text))}
    for m, r in rows.items():
        print(f"{m} | {r['value']} | {r['denominator']}")
    parts = []
    for m, label, col in SEG:
        r = rows[m]
        parts.append((int(r["value"]), int(r["denominator"]), label, col))
    out.write_text(svg(parts))
    print("wrote", out, "from", a.commit, a.csv)


if __name__ == "__main__":
    main()
