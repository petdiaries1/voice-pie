#!/usr/bin/env python3
"""Paint pictures with two image models on Cloudflare Workers AI."""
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

from PIL import Image, ImageOps

HERE = Path(__file__).resolve().parent


def setting(name):
    value = os.environ.get(name, "").strip()
    if not value:
        sys.exit(f"::error::Missing GitHub secret: {name}")
    return value


def call(model, body, content_type):
    url = (f"https://api.cloudflare.com/client/v4/accounts/{setting('R2_ACCOUNT_ID')}"
           f"/ai/run/@cf/black-forest-labs/{model}")
    request = urllib.request.Request(url, data=body, headers={
        "Authorization": f"Bearer {setting('CF_AI_TOKEN')}", "Content-Type": content_type})
    try:
        with urllib.request.urlopen(request, timeout=300) as response:
            return base64.b64decode(json.load(response)["result"]["image"])
    except urllib.error.HTTPError as error:
        detail = " ".join(error.read().decode("utf-8", "replace").split())[:400]
        raise RuntimeError(f"Cloudflare answered {error.code}: {detail}") from None


def schnell(prompt):
    body = json.dumps({"prompt": prompt[:2048], "steps": 8}).encode()
    return call("flux-1-schnell", body, "application/json")


def klein(prompt):
    boundary = uuid.uuid4().hex
    fields = {"prompt": prompt, "width": "1280", "height": "720"}
    body = "".join(f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'
                   for k, v in fields.items()) + f"--{boundary}--\r\n"
    return call("flux-2-klein-4b", body.encode(), f"multipart/form-data; boundary={boundary}")


def main():
    prompt = os.environ.get("PROMPT", "").strip() or (HERE / "prompt.txt").read_text().strip()
    count = int(os.environ.get("COUNT") or 1)
    out = Path("paintings")
    out.mkdir(exist_ok=True)
    failed = False
    for name, paint in (("schnell", schnell), ("klein", klein)):
        for number in range(1, count + 1):
            start = time.time()
            try:
                picture = Image.open(io.BytesIO(paint(prompt))).convert("RGB")
            except Exception as error:
                print(f"::error::{name}: {error}")
                failed = True
                break
            print(f"::notice::{name} {number}: {time.time() - start:.0f} seconds, "
                  f"painted at {picture.width}x{picture.height}")
            if picture.width * 9 != picture.height * 16:
                # Keep the uncut picture too: trimming to 16:9 can cut off a head.
                picture.save(out / f"{name}_{number}_uncut.png")
            ImageOps.fit(picture, (1280, 720), Image.LANCZOS).save(out / f"{name}_{number}.png")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
