"""Build the standalone online demo of the Points Predict player page.

    python scripts/build_demo.py            # writes dist/demo/index.html

The demo is the real /play page with its API adapter switched to an in-browser simulation
(sample markets, simulated fans, an operator bar to close and settle markets). It needs no
server, so it can be hosted anywhere static: GitHub Pages, Netlify, an S3 bucket, a claude.ai
artifact.
"""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "points_predict" / "points_predict" / "static" / "play.html"
OUT = ROOT / "dist" / "demo" / "index.html"


def build() -> Path:
    html = SRC.read_text(encoding="utf-8")
    marker = 'window.PP_MODE = "live";'
    if marker not in html:
        raise SystemExit(f"mode marker not found in {SRC}")
    html = html.replace(marker, 'window.PP_MODE = "demo";')
    html = html.replace("<title>Matchday Picks</title>", "<title>Matchday Picks demo</title>")
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(html, encoding="utf-8")
    return OUT


if __name__ == "__main__":
    print(f"wrote {build()}")
