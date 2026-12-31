#!/usr/bin/env python3
"""Put a new thumbnail on videos that are already on YouTube.

Reads live_thumbnails.txt, one video per line: script name, then video ID.
"""
from pathlib import Path

from googleapiclient.http import MediaFileUpload

from narrate import split_front_matter
from thumbnail import find_artwork, make_thumbnail
from youtube_upload import youtube_client

ROOT = Path(__file__).resolve().parent


def main():
    youtube = youtube_client()
    out = ROOT / "out"
    out.mkdir(exist_ok=True)
    for line in (ROOT / "live_thumbnails.txt").read_text(encoding="utf-8").splitlines():
        if not line.strip() or line.startswith("#"):
            continue
        name, video_id = line.split()
        script = ROOT / "video_scripts" / f"{name}.txt"
        details = split_front_matter(script.read_text(encoding="utf-8-sig"))[0]
        painting = find_artwork(script) or ROOT / "paintings" / f"{name}.png"
        if not painting.is_file():
            raise SystemExit(f"::error::{name}: its painting was not found")
        found = youtube.videos().list(part="snippet", id=video_id).execute().get("items")
        # Never put a thumbnail on the wrong video.
        if not found or found[0]["snippet"]["title"] != details["title"]:
            raise SystemExit(f"::error::Video {video_id} is not '{details['title']}'")
        picture = out / f"{name}.jpg"
        make_thumbnail(painting, picture, details.get("thumbnail_text", ""),
                       details.get("thumbnail_style", ""))
        youtube.thumbnails().set(
            videoId=video_id, media_body=MediaFileUpload(str(picture), mimetype="image/jpeg")).execute()
        print(f"::notice::New thumbnail set on '{details['title']}': https://youtu.be/{video_id}")


if __name__ == "__main__":
    main()
