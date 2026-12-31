#!/usr/bin/env python3
"""Collect the channel's numbers for the stats page (docs/stats.html).

The page is public, so with a DASHBOARD_PASSWORD secret everything is encrypted
and only the password opens it. Without one, only what anybody can already see
on YouTube is published.
"""
import base64
import csv
import io
import json
import os
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC
from google.auth.transport.requests import AuthorizedSession, Request
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError

from upload_r2 import connect, setting
from youtube_upload import load_record, stored_keys

ANALYTICS_SCOPE = "https://www.googleapis.com/auth/yt-analytics.readonly"
REACH_REPORT = "channel_reach_basic_a1"
HISTORY = "youtube/stats_history.json"
REACH = "youtube/reach.json"
ITERATIONS = 600_000
SHORTEST_PASSWORD = 10


def note(message, level="notice"):
    print(f"::{level}::{message}", flush=True)


def sign_in():
    # No scopes named, so the token keeps everything it was given.
    credentials = Credentials(
        None, refresh_token=setting("YT_REFRESH_TOKEN"), client_id=setting("YT_CLIENT_ID"),
        client_secret=setting("YT_CLIENT_SECRET"), token_uri="https://oauth2.googleapis.com/token")
    credentials.refresh(Request())
    return credentials


def why(error):
    """Turn a Google error into the step that fixes it."""
    text = f"{error} {getattr(error, 'content', b'')!r}"
    if re.search("accessNotConfigured|SERVICE_DISABLED|has not been used|is disabled", text):
        return "api_off"
    if re.search("insufficient|SCOPE|[Ff]orbidden", text):
        return "no_permission"
    return "error"


def seconds(duration):
    """PT14M45S -> 885"""
    found = re.match(r"P(?:(\d+)D)?T?(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?", duration or "")
    days, hours, minutes, secs = (int(x or 0) for x in found.groups()) if found else (0, 0, 0, 0)
    return days * 86400 + hours * 3600 + minutes * 60 + secs


def public_numbers(youtube):
    items = youtube.channels().list(part="snippet,statistics,contentDetails", mine=True).execute().get("items")
    if not items:
        raise SystemExit("This Google account has no YouTube channel.")
    mine = items[0]
    playlist = mine["contentDetails"]["relatedPlaylists"]["uploads"]
    ids, page = [], None
    while True:
        try:
            response = youtube.playlistItems().list(
                part="contentDetails", playlistId=playlist, maxResults=50, pageToken=page).execute()
        except HttpError as error:
            if "playlistNotFound" in str(error):
                break
            raise
        ids += [item["contentDetails"]["videoId"] for item in response.get("items", [])]
        page = response.get("nextPageToken")
        if not page:
            break
    videos = []
    for start in range(0, len(ids), 50):
        response = youtube.videos().list(
            part="snippet,statistics,contentDetails,status", id=",".join(ids[start:start + 50])).execute()
        for item in response.get("items", []):
            counts = item.get("statistics", {})
            videos.append({
                "id": item["id"], "title": item["snippet"]["title"],
                "published": item["snippet"]["publishedAt"],
                "privacy": item["status"]["privacyStatus"],
                "length": seconds(item["contentDetails"].get("duration")),
                "views": int(counts.get("viewCount", 0)), "likes": int(counts.get("likeCount", 0)),
                "comments": int(counts.get("commentCount", 0))})
    counts = mine["statistics"]
    channel = {"title": mine["snippet"]["title"], "id": mine["id"],
               "subscribers": int(counts.get("subscriberCount", 0)),
               "views": int(counts.get("viewCount", 0)), "videos": int(counts.get("videoCount", 0))}
    return channel, sorted(videos, key=lambda v: v["published"], reverse=True)


def analytics(credentials, videos):
    """Watch time, subscribers gained and where views come from."""
    service = build("youtubeAnalytics", "v2", credentials=credentials, cache_discovery=False)
    today = datetime.now(timezone.utc).date()

    def query(days, **wanted):
        answer = service.reports().query(
            ids="channel==MINE", startDate=str(today - timedelta(days=days)),
            endDate=str(today), **wanted).execute()
        names = [column["name"] for column in answer["columnHeaders"]]
        return [dict(zip(names, row)) for row in answer.get("rows", [])]

    daily = query(90, dimensions="day", sort="day",
                  metrics="views,estimatedMinutesWatched,subscribersGained,subscribersLost")
    by_video = query(365, dimensions="video", sort="-views", maxResults=200,
                     metrics="views,estimatedMinutesWatched,averageViewDuration,"
                             "averageViewPercentage,subscribersGained")
    traffic = query(28, dimensions="insightTrafficSourceType",
                    metrics="views,estimatedMinutesWatched", sort="-views")

    found = {row["video"]: row for row in by_video}
    for video in videos:
        row = found.get(video["id"])
        if row:
            video.update(watch_hours=round(row["estimatedMinutesWatched"] / 60, 1),
                         average_seconds=row["averageViewDuration"],
                         average_percent=round(row["averageViewPercentage"], 1),
                         subscribers_gained=row["subscribersGained"])
    return {
        "daily": [{"date": r["day"], "views": r["views"], "minutes": r["estimatedMinutesWatched"],
                   "subscribers": r["subscribersGained"] - r["subscribersLost"]} for r in daily],
        "traffic": [{"source": r["insightTrafficSourceType"], "views": r["views"],
                     "minutes": r["estimatedMinutesWatched"]} for r in traffic],
    }


def add_report(rows, text):
    for row in csv.DictReader(io.StringIO(text)):
        rows[f"{row['date']}|{row['video_id']}"] = [
            float(row["video_thumbnail_impressions"] or 0),
            float(row["video_thumbnail_impressions_ctr"] or 0)]


def add_reach(rows, videos):
    """Thumbnail impressions and click rate for each video."""
    if not rows:
        return False
    # YouTube does not say whether the rate is 0-1 or 0-100, so go by the values.
    scale = 100 if max(rate for _, rate in rows.values()) > 1 else 1
    totals = {}
    for key, (shown, rate) in rows.items():
        total = totals.setdefault(key.split("|")[1], [0, 0])
        total[0] += shown
        total[1] += shown * rate / scale
    for video in videos:
        shown, clicks = totals.get(video["id"], (0, 0))
        if shown:
            video.update(impressions=int(shown), click_rate=round(100 * clicks / shown, 2))
    return True


def reach(credentials, videos, r2, bucket):
    """Read the daily reach reports. YouTube deletes them after a while, so keep our own copy."""
    service = build("youtubereporting", "v1", credentials=credentials, cache_discovery=False)
    jobs = service.jobs().list().execute().get("jobs", [])
    job = next((j for j in jobs if j["reportTypeId"] == REACH_REPORT), None)
    if not job:
        job = service.jobs().create(body={"reportTypeId": REACH_REPORT, "name": "voice-pie reach"}).execute()
        note("Asked YouTube for thumbnail click reports. The first arrive within two days.")
    reports, page = [], None
    while True:
        response = service.jobs().reports().list(jobId=job["id"], pageToken=page).execute()
        reports += response.get("reports", [])
        page = response.get("nextPageToken")
        if not page:
            break
    saved = read_json(r2, bucket, REACH, {"done": [], "rows": {}})
    session = AuthorizedSession(credentials)
    for report in sorted(reports, key=lambda r: r["createTime"]):
        if report["id"] in saved["done"]:
            continue
        response = session.get(report["downloadUrl"], timeout=120)
        response.raise_for_status()
        add_report(saved["rows"], response.content.decode("utf-8-sig"))
        saved["done"].append(report["id"])
    write_json(r2, bucket, REACH, saved)
    return "ok" if add_reach(saved["rows"], videos) else "waiting"


def read_json(r2, bucket, key, default):
    try:
        return json.load(r2.get_object(Bucket=bucket, Key=key)["Body"])
    except r2.exceptions.NoSuchKey:
        return default


def write_json(r2, bucket, key, value):
    r2.put_object(Bucket=bucket, Key=key, Body=json.dumps(value).encode("utf-8"),
                  ContentType="application/json")


def remember(r2, bucket, channel):
    """One line a day, so growth shows even without the analytics permission."""
    history = read_json(r2, bucket, HISTORY, {})
    history[str(datetime.now(timezone.utc).date())] = {
        "subscribers": channel["subscribers"], "views": channel["views"]}
    history = dict(sorted(history.items())[-400:])
    write_json(r2, bucket, HISTORY, history)
    return [{"date": day, **numbers} for day, numbers in history.items()]


def waiting_videos(r2, bucket):
    record, keys = load_record(r2, bucket), stored_keys(r2, bucket)
    waiting = sorted(k for k in keys
                     if k.endswith(".json") and k[:-5] + ".mp4" in keys and k not in record)
    return [read_json(r2, bucket, key, {}).get("title", key) for key in waiting]


def public_only(data):
    """Keep what a visitor to the channel could see anyway."""
    keep = ("id", "title", "published", "length", "views", "likes", "comments")
    return {"updated": data["updated"], "channel": data["channel"], "history": data["history"],
            "videos": [{k: v[k] for k in keep} for v in data["videos"] if v["privacy"] == "public"],
            "setup": data["setup"]}


def lock(data, password):
    salt, iv = os.urandom(16), os.urandom(12)
    key = PBKDF2HMAC(hashes.SHA256(), 32, salt, ITERATIONS).derive(password.encode("utf-8"))
    sealed = AESGCM(key).encrypt(iv, json.dumps(data).encode("utf-8"), None)
    encode = lambda b: base64.b64encode(b).decode("ascii")
    return {"encrypted": True, "iterations": ITERATIONS, "salt": encode(salt), "iv": encode(iv),
            "data": encode(sealed)}


def main():
    r2, bucket = connect()
    credentials = sign_in()
    youtube = build("youtube", "v3", credentials=credentials, cache_discovery=False)
    channel, videos = public_numbers(youtube)
    data = {"updated": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "channel": channel, "videos": videos, "history": remember(r2, bucket, channel)}

    granted = credentials.granted_scopes
    allowed = granted is None or ANALYTICS_SCOPE in granted
    setup = {"analytics": "no_permission", "reach": "no_permission"}
    if allowed:
        try:
            data.update(analytics(credentials, videos))
            setup["analytics"] = "ok"
        except HttpError as error:
            setup["analytics"] = why(error)
            note(f"Analytics not read: {error}", "warning")
        try:
            setup["reach"] = reach(credentials, videos, r2, bucket)
        except Exception as error:  # the click reports must never stop the rest
            setup["reach"] = why(error)
            note(f"Thumbnail click reports not read: {error}", "warning")

    password = os.environ.get("DASHBOARD_PASSWORD", "").strip()
    strong = len(password) >= SHORTEST_PASSWORD
    setup["password"] = "ok" if strong else "short" if password else "missing"
    data["setup"] = setup
    if strong:
        data["queue"] = waiting_videos(r2, bucket)
        published = lock(data, password)
    else:
        published = {"encrypted": False, "data": public_only(data)}

    out = Path("out/stats")
    out.mkdir(parents=True, exist_ok=True)
    (out / "data.json").write_text(json.dumps(published), encoding="utf-8")
    note(f"Read {len(videos)} videos. Analytics: {setup['analytics']}. "
         f"Thumbnail clicks: {setup['reach']}. Password: {setup['password']}.")


if __name__ == "__main__":
    main()
