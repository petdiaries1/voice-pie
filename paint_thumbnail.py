#!/usr/bin/env python3
"""Paint thumbnail artwork on Cloudflare: to_paint/NAME.txt becomes paintings/NAME.png.

Each text file holds the script's "thumbnail_picture:" line, which says who or what
to paint. The oil-painting style around it is STYLE below.
"""
import base64
import io
import json
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path

from PIL import Image

from upload_r2 import setting

MODEL = "@cf/black-forest-labs/flux-2-klein-4b"
STYLE = (
    "A masterpiece 19th century academic oil painting on canvas in the manner of William "
    "Bouguereau and John William Waterhouse. It shows {subject}. Extremely detailed face: clear "
    "luminous eyes with catchlights and individual lashes, soft natural brows, delicate lips, "
    "smooth glowing skin built from thin layered glazes, fine strands of hair catching the light. "
    "Rich fabric with deep folds and sheen. Warm golden candlelight from one side, soft cool "
    "shadows, strong depth, the background softly blurred. Visible bristle brushstrokes, thick "
    "paint on the highlights, canvas weave, fine varnish cracks. The painting fills the whole "
    "picture edge to edge, no frame, no border, no wall. Hand painted, no text, no letters, no "
    "signature.")


def paint(subject):
    """Return a 1280x720 picture."""
    boundary = uuid.uuid4().hex
    fields = {"prompt": STYLE.replace("{subject}", subject.strip().rstrip(".")),
              "width": 1280, "height": 720}
    body = "".join(f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'
                   for k, v in fields.items()) + f"--{boundary}--\r\n"
    url = f"https://api.cloudflare.com/client/v4/accounts/{setting('R2_ACCOUNT_ID')}/ai/run/{MODEL}"
    request = urllib.request.Request(url, data=body.encode("utf-8"), headers={
        "Authorization": f"Bearer {setting('CF_AI_TOKEN')}",
        "Content-Type": f"multipart/form-data; boundary={boundary}"})
    for attempt in range(4):
        try:
            with urllib.request.urlopen(request, timeout=300) as response:
                data = base64.b64decode(json.load(response)["result"]["image"])
            return Image.open(io.BytesIO(data)).convert("RGB")
        except urllib.error.HTTPError as error:
            detail = " ".join(error.read().decode("utf-8", "replace").split())[:300]
            # Only a busy or broken server is worth another try.
            used_up = '"code":3036' in detail or "daily free allocation" in detail
            if used_up or (error.code != 429 and error.code < 500) or attempt == 3:
                raise SystemExit(f"::error::Cloudflare answered {error.code}: {detail}") from None
        except (urllib.error.URLError, TimeoutError, ConnectionError) as error:
            if attempt == 3:
                raise SystemExit(f"::error::Could not reach Cloudflare: {error}") from None
        time.sleep(10 * 2 ** attempt)


def main():
    out = Path("paintings")
    out.mkdir(exist_ok=True)
    for file in sorted(Path("to_paint").glob("*.txt")):
        paint(file.read_text(encoding="utf-8")).save(out / f"{file.stem}.png")
        print(f"::notice::Painted the thumbnail artwork for {file.stem}")


if __name__ == "__main__":
    main()
