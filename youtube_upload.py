#!/usr/bin/env python3
"""Upload one waiting video from R2 to YouTube, and clean up confirmed ones.

A video is waiting when its folder under videos/ has both NAME.mp4 and NAME.json
(the title, description and tags). NAME.jpg, if present, becomes the thumbnail.
The record of past uploads is kept in R2.
"""
import argparse
import json
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from botocore.exceptions import ClientError
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from googleapiclient.http import MediaFileUpload

from upload_r2 import connect, setting

ROOT = Path(__file__).resolve().parent
RECORD = "youtube/uploaded.json"
SCOPE = "https://www.googleapis.com/auth/youtube.force-ssl"


def youtube_client():
    credentials = Credentials(
        None, refresh_token=setting("YT_REFRESH_TOKEN"), client_id=setting("YT_CLIENT_ID"),
        client_secret=setting("YT_CLIENT_SECRET"),
        token_uri="https://oauth2.googleapis.com/token", scopes=[SCOPE])
    return build("youtube", "v3", credentials=credentials, cache_discovery=False)


def note(level, message):
    print(f"::{level}::{message}", flush=True)


# ---------- R2 ----------

def load_record(r2, bucket):
    try:
        body = r2.get_object(Bucket=bucket, Key=RECORD)["Body"].read()
    except ClientError as error:
        if error.response["Error"]["Code"] in ("NoSuchKey", "404"):
            return {}
        raise  # never treat a failed read as "nothing uploaded yet"
    return json.loads(body)


def save_record(r2, bucket, record):
    r2.put_object(Bucket=bucket, Key=RECORD, ContentType="application/json",
                  Body=json.dumps(record, ensure_ascii=False, indent=2).encode("utf-8"))


def stored_keys(r2, bucket):
    keys = set()
    for page in r2.get_paginator("list_objects_v2").paginate(Bucket=bucket, Prefix="videos/"):
        keys.update(item["Key"] for item in page.get("Contents", []))
    return keys


def delete_video_files(r2, bucket, details_key, keys):
    stem = details_key[: -len(".json")]
    for suffix in (".mp4", ".srt", ".clips.txt", ".jpg", ".json"):
        if stem + suffix in keys:
            r2.delete_object(Bucket=bucket, Key=stem + suffix)


# ---------- YouTube ----------

def channel(youtube):
    items = youtube.channels().list(part="snippet,contentDetails,status", mine=True).execute().get("items")
    if not items:
        sys.exit("This Google account has no YouTube channel. Make the token with the channel's account.")
    return items[0]


def channel_titles(youtube):
    """Title -> video id for everything on the channel, private videos included."""
    playlist = channel(youtube)["contentDetails"]["relatedPlaylists"]["uploads"]
    titles, page = {}, None
    while True:
        try:
            response = youtube.playlistItems().list(
                part="snippet", playlistId=playlist, maxResults=50, pageToken=page).execute()
        except Exception as error:
            # A channel with no uploads yet answers "playlist not found".
            if "playlistNotFound" in str(error):
                return titles
            raise
        for item in response.get("items", []):
            snippet = item["snippet"]
            titles[snippet["title"].strip().lower()] = snippet["resourceId"]["videoId"]
        page = response.get("nextPageToken")
        if not page:
            return titles


def set_thumbnail(youtube, r2, bucket, key, entry):
    """Attach the thumbnail. A failure never undoes or repeats the video upload."""
    try:
        with tempfile.TemporaryDirectory() as tmp:
            image = Path(tmp) / "thumbnail.jpg"
            r2.download_file(bucket, key[:-5] + ".jpg", str(image))
            youtube.thumbnails().set(
                videoId=entry["video_id"],
                media_body=MediaFileUpload(str(image), mimetype="image/jpeg")).execute()
    except Exception as error:
        entry["thumbnail_tries"] = entry.get("thumbnail_tries", 0) + 1
        entry["thumbnail"] = "pending"
        note("warning", f"Thumbnail not set for '{entry['title']}': {str(error)[:300]}")
    else:
        entry["thumbnail"] = "set"
        note("notice", f"Thumbnail set for '{entry['title']}'.")


# ---------- steps ----------

def verify(youtube, r2, bucket, record, privacy):
    """Check earlier uploads. Delete from R2 only once YouTube has finished with them."""
    keys = stored_keys(r2, bucket)
    for key, entry in list(record.items()):
        if entry["status"] not in ("uploaded", "locked", "failed"):
            continue
        items = youtube.videos().list(part="status", id=entry["video_id"]).execute().get("items", [])
        if not items:
            # Removed from YouTube before R2 was cleared, so it may be uploaded again.
            note("notice", f"'{entry['title']}' is no longer on YouTube. It will be uploaded again.")
            del record[key]
        else:
            if entry.get("thumbnail") == "pending" and key[:-5] + ".jpg" in keys:
                set_thumbnail(youtube, r2, bucket, key, entry)
            status = items[0]["status"]
            if status["uploadStatus"] in ("rejected", "failed", "deleted"):
                entry["status"] = "failed"
            elif status["privacyStatus"] == "private" and privacy != "private":
                entry["status"] = "locked"
            elif status["uploadStatus"] == "processed":
                if entry.get("thumbnail") == "pending":
                    if entry.get("thumbnail_tries", 0) < 3:
                        entry["status"] = "uploaded"
                        save_record(r2, bucket, record)
                        continue
                    # Give up, but keep the image so it can be added by hand.
                    note("warning", f"Add the thumbnail for '{entry['title']}' in YouTube Studio. "
                                    f"It is in R2 at {key[:-5]}.jpg")
                    delete_video_files(r2, bucket, key, keys - {key[:-5] + ".jpg"})
                else:
                    delete_video_files(r2, bucket, key, keys)
                entry["status"] = "done"
                note("notice", f"'{entry['title']}' is processed. Removed it from R2.")
            else:
                entry["status"] = "uploaded"
                note("notice", f"'{entry['title']}' is still processing. Keeping it in R2.")
        save_record(r2, bucket, record)


def upload_next(youtube, r2, bucket, record, settings):
    """Upload the oldest waiting video that is not a duplicate."""
    keys = stored_keys(r2, bucket)
    waiting = sorted(k for k in keys if k.endswith(".json") and k[:-5] + ".mp4" in keys
                     and record.get(k, {}).get("status") in (None, "uploading"))
    if not waiting:
        note("notice", "No video is waiting to be uploaded.")
        return
    on_channel = channel_titles(youtube)

    for key in waiting:
        details = json.loads(r2.get_object(Bucket=bucket, Key=key)["Body"].read())
        title, title_id = details["title"], details["title"].strip().lower()
        entry = record.get(key)

        if any(other != key and (old["script_hash"] == details["script_hash"]
                                 or old["title"].strip().lower() == title_id)
               for other, old in record.items()):
            note("warning", f"Skipped '{title}' ({key}): this title or script was already uploaded.")
            continue
        if title_id in on_channel:
            if entry:  # an earlier run uploaded it but stopped before saving the result
                entry.update(status="uploaded", video_id=on_channel[title_id])
                if key[:-5] + ".jpg" in keys:
                    set_thumbnail(youtube, r2, bucket, key, entry)
                save_record(r2, bucket, record)
                note("notice", f"'{title}' had already reached YouTube. Recorded it.")
                return
            note("warning", f"Skipped '{title}' ({key}): the channel already has this title.")
            continue

        record[key] = {"status": "uploading", "title": title, "script_hash": details["script_hash"]}
        save_record(r2, bucket, record)
        with tempfile.TemporaryDirectory() as tmp:
            video = Path(tmp) / "video.mp4"
            r2.download_file(bucket, key[:-5] + ".mp4", str(video))
            request = youtube.videos().insert(
                part="snippet,status",
                body={"snippet": {"title": title, "description": details.get("description", ""),
                                  "tags": details.get("tags", []),
                                  "categoryId": settings["category_id"]},
                      "status": {"privacyStatus": settings["privacy"],
                                 "selfDeclaredMadeForKids": settings["made_for_kids"]}},
                media_body=MediaFileUpload(str(video), mimetype="video/mp4",
                                           chunksize=16 * 1024 * 1024, resumable=True))
            response = None
            while response is None:
                _, response = request.next_chunk(num_retries=8)

        record[key].update(status="uploaded", video_id=response["id"],
                           uploaded_at=datetime.now(timezone.utc).isoformat(timespec="seconds"))
        if response["status"]["privacyStatus"] == "private" and settings["privacy"] != "private":
            record[key]["status"] = "locked"
        save_record(r2, bucket, record)
        note("notice", f"Uploaded '{title}': https://youtu.be/{response['id']}")
        if key[:-5] + ".jpg" in keys:
            set_thumbnail(youtube, r2, bucket, key, record[key])
            save_record(r2, bucket, record)
        return


def problems(record):
    """Things that need a person. Uploading stops while any exist."""
    found = []
    for entry in record.values():
        if entry["status"] == "locked":
            found.append(f"'{entry['title']}' was locked to private by YouTube. This happens until your "
                         "Google project passes the API audit. After it passes, delete that video in "
                         "YouTube Studio and it will be uploaded again. Its file is still in R2.")
        elif entry["status"] == "failed":
            found.append(f"YouTube rejected '{entry['title']}'. Check it in YouTube Studio, then delete "
                         "it there to try again. Its file is still in R2.")
    return found


def process(youtube, r2, bucket, settings):
    record = load_record(r2, bucket)
    verify(youtube, r2, bucket, record, settings["privacy"])
    if not problems(record):
        upload_next(youtube, r2, bucket, record, settings)
    for message in problems(record):
        note("error", message)
    return 1 if problems(record) else 0


def check(youtube, r2, bucket):
    """Test the sign-in and list what is waiting. Changes nothing."""
    mine = channel(youtube)
    note("notice", f"Signed in to the channel: {mine['snippet']['title']}")
    long_videos = mine.get("status", {}).get("longUploadsStatus")
    if long_videos != "allowed":
        note("warning", "This channel cannot upload videos over 15 minutes yet. Verify it by phone.")
    else:
        note("notice", "Videos over 15 minutes are allowed.")
    record, keys = load_record(r2, bucket), stored_keys(r2, bucket)
    waiting = [k for k in keys if k.endswith(".json") and k[:-5] + ".mp4" in keys and k not in record]
    note("notice", f"Videos waiting with a title: {len(waiting)}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="test credentials, upload nothing")
    args = parser.parse_args()
    settings = json.loads((ROOT / "youtube_settings.json").read_text(encoding="utf-8"))
    try:
        youtube = youtube_client()
        r2, bucket = connect()
        if args.check:
            check(youtube, r2, bucket)
            return
        sys.exit(process(youtube, r2, bucket, settings))
    except SystemExit:
        raise
    except Exception as error:
        note("error", f"{type(error).__name__}: {str(error)[:500]}")
        raise


if __name__ == "__main__":
    main()
