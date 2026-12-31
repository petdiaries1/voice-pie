#!/usr/bin/env python3
"""Remake the thumbnail of every video still waiting to be uploaded.

It uses the current look in thumbnail.py and the painting made for that script.
Videos already on YouTube are not touched.
"""
from pathlib import Path

from narrate import split_front_matter
from thumbnail import find_artwork, make_thumbnail
from upload_r2 import connect
from youtube_upload import load_record, stored_keys

ROOT = Path(__file__).resolve().parent


def main():
    r2, bucket = connect()
    record, keys = load_record(r2, bucket), stored_keys(r2, bucket)
    waiting = sorted(k for k in keys
                     if k.endswith(".json") and k[:-5] + ".mp4" in keys and k not in record)
    out = ROOT / "out"
    out.mkdir(exist_ok=True)
    print(f"::notice::{len(waiting)} video(s) waiting to upload")
    for key in waiting:
        name = key.rsplit("/", 1)[1][:-5]
        script = ROOT / "video_scripts" / f"{name}.txt"
        if not script.is_file():
            print(f"::warning::{name}: no script in video_scripts, thumbnail kept")
            continue
        painting = find_artwork(script) or ROOT / "paintings" / f"{name}.png"
        if not painting.is_file():
            print(f"::warning::{name}: its painting was not found, thumbnail kept")
            continue
        details = split_front_matter(script.read_text(encoding="utf-8-sig"))[0]
        picture = out / f"{name}.jpg"
        make_thumbnail(painting, picture, details.get("thumbnail_text", ""),
                       details.get("thumbnail_style", ""))
        r2.upload_file(str(picture), bucket, key[:-5] + ".jpg", ExtraArgs={"ContentType": "image/jpeg"})
        print(f"::notice::{name}: new thumbnail saved, ready for the upload")


if __name__ == "__main__":
    main()
