"""Draw the two risks directly from risks.csv. No plotting dependencies."""
import csv
from pathlib import Path

ROOT = Path(__file__).resolve().parent / "results"


def chart():
    with (ROOT / "risks.csv").open(encoding="ascii") as f:
        values = {(r["allocation"], r["gate"], r["scenario"]): float(r["promote"])
                  for r in csv.DictReader(f)}
    out = ['<svg xmlns="http://www.w3.org/2000/svg" width="980" height="352" viewBox="0 0 980 352" role="img" aria-labelledby="title desc">',
           '<title id="title">Probability of promoting a faulty candidate under two fault patterns</title>',
           '<desc id="desc">At equal cost the best policy depends on whether the defect is concentrated or spread across configurations.</desc>',
           '<rect width="980" height="352" rx="14" fill="#f4f7fb"/>',
           '<g font-family="DejaVu Sans, sans-serif" fill="#162e46">']

    def label(x, y, s, size=16, weight=400, color="#162e46"):
        out.append(f'<text x="{x}" y="{y}" font-size="{size}" font-weight="{weight}" fill="{color}">{s}</text>')

    label(28, 39, "How often does a faulty candidate pass?", 24, 700)
    label(28, 68, "Exact model   /   1,832 paired probes   /   Lower is better", 16, 400, "#445d73")
    label(28, 112, "Allocation", 16, 700)
    label(148, 112, "Decision", 16, 700)
    for x, title in [(290, "Rare configuration"), (635, "All configurations")]:
        label(x, 112, title, 16, 700)
    for i, (a, g) in enumerate((("traffic", "pooled"), ("traffic", "per_cell"),
                                ("uniform", "pooled"), ("uniform", "per_cell"))):
        y = 154+i*43
        label(28, y, "Traffic" if a == "traffic" else "Equal")
        label(148, y, "Pooled" if g == "pooled" else "Per cell")
        for x, key, color in [(290, "bad_cell_7", "#00786f"), (635, "diffuse_1pct", "#5956a7")]:
            v = values[a, g, key]
            for width, fill in ((222, "#dbe4ee"), (222*v, color)):
                out.append(f'<rect x="{x}" y="{y-14}" width="{width:.3f}" height="15" rx="2" fill="{fill}"/>')
            label(x+232, y, f"{v:.2%}", 16, 700, color)
    label(28, 329, "Rare case     5% mismatch in a 1% traffic slice, 0.5% elsewhere.       All cells     1% mismatch each.", 15, 400, "#445d73")
    return "\n".join(out+["</g>", "</svg>", ""])


if __name__ == "__main__":
    (ROOT / "risks.svg").write_text(chart(), encoding="ascii")
