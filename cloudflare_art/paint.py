#!/usr/bin/env python3
"""Paint test pictures on Cloudflare Workers AI, one per entry in jobs.json."""
import base64
import io
import json
import os
import sys
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont, ImageOps

HERE = Path(__file__).resolve().parent
WIDTH, HEIGHT = 1280, 720


def setting(name):
    value = os.environ.get(name, "").strip()
    if not value:
        sys.exit(f"::error::Missing GitHub secret: {name}")
    return value


def paint(model, prompt, extra):
    url = (f"https://api.cloudflare.com/client/v4/accounts/{setting('R2_ACCOUNT_ID')}"
           f"/ai/run/@cf/black-forest-labs/{model}")
    if model == "flux-1-schnell":  # takes JSON and only paints squares
        content_type = "application/json"
        body = json.dumps({"prompt": prompt[:2048], "steps": 8}).encode()
    else:
        boundary = uuid.uuid4().hex
        fields = {"prompt": prompt, "width": WIDTH, "height": HEIGHT, **extra}
        content_type = f"multipart/form-data; boundary={boundary}"
        body = ("".join(f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'
                        for k, v in fields.items()) + f"--{boundary}--\r\n").encode()
    request = urllib.request.Request(url, data=body, headers={
        "Authorization": f"Bearer {setting('CF_AI_TOKEN')}", "Content-Type": content_type})
    try:
        with urllib.request.urlopen(request, timeout=300) as response:
            return base64.b64decode(json.load(response)["result"]["image"])
    except urllib.error.HTTPError as error:
        detail = " ".join(error.read().decode("utf-8", "replace").split())[:400]
        raise RuntimeError(f"Cloudflare answered {error.code}: {detail}") from None


def main():
    jobs = json.loads((HERE / "jobs.json").read_text(encoding="utf-8"))
    out = Path("paintings")
    out.mkdir(exist_ok=True)
    done = []
    for number, job in enumerate(jobs["pictures"], 1):
        prompt = jobs["styles"][job["style"]].replace("{subject}", jobs["subjects"][job["subject"]])
        name = f"{number:02}_{job['model']}_{job['style']}_{job['subject']}"
        start = time.time()
        try:
            data = paint(job["model"], prompt, job.get("extra", {}))
            picture = Image.open(io.BytesIO(data)).convert("RGB")
        except Exception as error:
            print(f"::warning::{name}: {error}")
            continue
        print(f"::notice::{name}: {time.time() - start:.0f} s, {picture.width}x{picture.height}")
        picture.save(out / f"{name}.jpg", "JPEG", quality=92)
        done.append((number, job, picture))
    if not done:
        sys.exit("::error::No picture was painted.")
    # One sheet with everything, numbered, for a quick look.
    across, cell_w, cell_h = 3, 640, 360
    sheet = Image.new("RGB", (across * cell_w, cell_h * -(-len(done) // across)), "black")
    pen, font = ImageDraw.Draw(sheet), ImageFont.load_default(28)
    for i, (number, job, picture) in enumerate(done):
        x, y = (i % across) * cell_w, (i // across) * cell_h
        fitted = ImageOps.pad(picture, (cell_w, cell_h), Image.LANCZOS, color="black")
        sheet.paste(fitted, (x, y))
        pen.text((x + 10, y + 6), f"{number}  {job['model']}  {job['style']}", font=font,
                 fill="white", stroke_width=3, stroke_fill="black")
    sheet.save(out / "sheet.jpg", "JPEG", quality=88)


if __name__ == "__main__":
    main()
