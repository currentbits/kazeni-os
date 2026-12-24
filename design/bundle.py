"""Bundle the offline Kazeni study with its local artwork and font licence."""
import base64
import re
from pathlib import Path

root = Path(__file__).resolve().parent


def embed(match):
    asset = root / match[1]
    mime = {".webp": "image/webp", ".woff2": "font/woff2"}[asset.suffix]
    encoded = base64.b64encode(asset.read_bytes()).decode("ascii")
    return f"url(data:{mime};base64,{encoded})"


source = (root / "index.html").read_text(encoding="utf-8")
page = re.sub(r"url\((assets/[^)]+)\)", embed, source)
licence = (root / "assets/Manrope-OFL.txt").read_text(encoding="utf-8")
page = page.replace(
    "</head>",
    f'<script type="text/plain" id="manrope-licence">{licence}</script>\n</head>',
)
(root / "Kazeni.html").write_text(page, encoding="utf-8")
