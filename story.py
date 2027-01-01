#!/usr/bin/env python3
"""Make a painted video: oil paintings that follow the script, narration and captions.

1. Every picture is painted first, within Cloudflare's free daily allowance. When
   the allowance runs out, the pictures are saved and the next run carries on.
2. Then the script is narrated, and each picture stays on screen for as long as
   its sentences are spoken.

The finished video goes to previews/NAME/ in your R2 bucket. Publishing copies it
to videos/, where the daily YouTube upload picks it up.
"""
import argparse
import base64
import hashlib
import io
import json
import random
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
import uuid
from datetime import datetime, timezone
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont, ImageOps

from narrate import parse_script, split_front_matter
from thumbnail import FONT, make_thumbnail
from upload_r2 import connect, setting

ROOT = Path(__file__).resolve().parent
SCRIPTS = "story_scripts"
PICTURE_LINE = re.compile(r"^\[picture:\s*(.+?)\]$", re.IGNORECASE)
USAGE = "story/usage.json"


def note(message, level="notice"):
    print(f"::{level}::{message}", flush=True)


def digest(*parts):
    return hashlib.sha256(json.dumps(parts, ensure_ascii=False).encode("utf-8")).hexdigest()[:24]


class OutOfAllowance(Exception):
    pass


# ---------- storage in R2 ----------

class Store:
    def __init__(self):
        self.client, self.bucket = connect()

    def keys(self, prefix):
        pages = self.client.get_paginator("list_objects_v2").paginate(Bucket=self.bucket, Prefix=prefix)
        return [item["Key"] for page in pages for item in page.get("Contents", [])]

    def get(self, key):
        try:
            return self.client.get_object(Bucket=self.bucket, Key=key)["Body"].read()
        except self.client.exceptions.NoSuchKey:
            return None

    def put(self, key, data, kind="application/octet-stream"):
        self.client.put_object(Bucket=self.bucket, Key=key, Body=data, ContentType=kind)

    def get_json(self, key, default):
        data = self.get(key)
        return default if data is None else json.loads(data)

    def put_json(self, key, value):
        self.put(key, json.dumps(value, ensure_ascii=False, indent=2).encode("utf-8"),
                 "application/json")

    def upload(self, path, key, kind):
        self.client.upload_file(str(path), self.bucket, key, ExtraArgs={"ContentType": kind})
        if self.client.head_object(Bucket=self.bucket, Key=key)["ContentLength"] != path.stat().st_size:
            raise SystemExit(f"Upload incomplete: {key}")

    def copy(self, source, target):
        self.client.copy({"Bucket": self.bucket, "Key": source}, self.bucket, target)

    def delete(self, key):
        self.client.delete_object(Bucket=self.bucket, Key=key)


# ---------- the daily allowance ----------

class Allowance:
    """How many neurons this pipeline has used today. The day changes at 00:00 UTC."""

    def __init__(self, store, limit):
        self.store, self.limit = store, limit

    def today(self):
        return f"{datetime.now(timezone.utc):%Y-%m-%d}"

    def used(self):
        return self.store.get_json(USAGE, {}).get(self.today(), 0)

    def left(self):
        return max(0, self.limit - self.used())

    def add(self, neurons):
        self.store.put_json(USAGE, {self.today(): round(self.used() + neurons, 1)})

    def empty(self):
        self.store.put_json(USAGE, {self.today(): self.limit})


# ---------- Cloudflare Workers AI ----------

def ask_cloudflare(model, body, content_type, allowance):
    """POST to a model and return "result". Waits and retries when Cloudflare is busy."""
    url = f"https://api.cloudflare.com/client/v4/accounts/{setting('R2_ACCOUNT_ID')}/ai/run/{model}"
    for attempt in range(6):
        request = urllib.request.Request(url, data=body, headers={
            "Authorization": f"Bearer {setting('CF_AI_TOKEN')}", "Content-Type": content_type})
        try:
            with urllib.request.urlopen(request, timeout=300) as response:
                return json.load(response)["result"]
        except urllib.error.HTTPError as error:
            detail = " ".join(error.read().decode("utf-8", "replace").split())[:300]
            if error.code == 429 and ('"code":3036' in detail or "daily free allocation" in detail):
                allowance.empty()
                raise OutOfAllowance from None
            if error.code in (401, 403):
                raise SystemExit(f"Cloudflare refused the token ({error.code}): {detail}")
            problem = f"Cloudflare answered {error.code}: {detail}"
            if error.code not in (408, 429) and error.code < 500:
                raise RuntimeError(problem) from None
        except (urllib.error.URLError, TimeoutError, ConnectionError) as error:
            problem = f"Could not reach Cloudflare: {error}"
        if attempt < 5:
            time.sleep(10 * 2 ** attempt)
    raise RuntimeError(problem)


def paint(prompt, settings, allowance):
    boundary = uuid.uuid4().hex
    fields = {"prompt": prompt, "width": settings["picture_width"],
              "height": settings["picture_height"]}
    body = "".join(f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'
                   for k, v in fields.items()) + f"--{boundary}--\r\n"
    result = ask_cloudflare(f"@cf/black-forest-labs/{settings['picture_model']}", body.encode("utf-8"),
                            f"multipart/form-data; boundary={boundary}", allowance)
    allowance.add(settings["neurons_per_picture"])
    picture = Image.open(io.BytesIO(base64.b64decode(result["image"]))).convert("RGB")
    saved = io.BytesIO()
    picture.save(saved, "JPEG", quality=93)
    return saved.getvalue()


# ---------- reading the script ----------

def read_story(path):
    """Return (details, narration, markers). A marker is (words before it, description)."""
    details, body = split_front_matter(path.read_text(encoding="utf-8-sig"))
    narration, markers, words = [], [], 0
    for line in body.splitlines():
        match = PICTURE_LINE.match(line.strip())
        if match:
            markers.append((words, match.group(1).strip()))
            continue
        narration.append(line)
        if not line.strip().startswith("["):
            words += len(line.split())
    return details, "\n".join(narration), markers


def split_sentences(narration):
    from video import SENTENCE_END  # loads the voice libraries, so only when needed
    return [s for text, _ in parse_script(narration, 1, 1) for s in SENTENCE_END.split(text)]


def marked_groups(sentences, markers):
    """[(first sentence number, description)] from the [picture: ...] lines."""
    starts, total = [], 0
    for sentence in sentences:
        starts.append(total)
        total += len(sentence.split())
    groups = {}
    for words, description in markers:
        number = next((i for i, start in enumerate(starts) if start >= words), None)
        if number is not None:
            groups[number] = description
    ordered = sorted(groups.items())
    if ordered:
        ordered[0] = (0, ordered[0][1])
    return ordered


def automatic_groups(sentences, per_picture, most):
    """First sentence number of each group, when the script has no [picture: ...] lines."""
    size = per_picture
    while True:
        firsts, count, words = [], 0, 0
        for number, sentence in enumerate(sentences):
            if count == 0:
                firsts.append(number)
            count += 1
            words += len(sentence.split())
            # Two long sentences are enough for one picture.
            if count >= size or (count >= size - 1 and words >= 12 * size):
                count, words = 0, 0
        if len(firsts) <= most:
            return firsts
        size += 1


def write_descriptions(name, passages, settings, store, allowance):
    """Ask a language model for one picture per passage. Kept in R2, so a later run matches."""
    key = f"story/descriptions/{name}.json"
    saved = store.get_json(key, {})
    missing = [p for p in passages if digest(p) not in saved]
    instructions = (
        "You write picture descriptions for a slideshow of oil paintings that illustrates a "
        "narrated essay. For each numbered passage write one description, at most 35 words, of a "
        "concrete scene that fits its meaning. It can show anything that suits the words: people "
        "from any age of history, animals, places, objects or a symbol. Any people are adults, "
        "fully dressed, and the scene is tasteful. Vary subjects, places, moods and camera "
        "distance. No text, signs or screens in the picture. Start each one in lower case, as the "
        "end of the sentence 'It shows ...'. Answer with only a JSON array of strings, one for "
        "each passage, in order.")
    for start in range(0, len(missing), 10):
        batch = missing[start:start + 10]
        request = {"messages": [
            {"role": "system", "content": instructions},
            {"role": "user", "content": "\n".join(f"{i}. {p}" for i, p in enumerate(batch, 1))}],
            "max_tokens": 1200}
        for attempt in range(3):
            if allowance.left() < 150:
                raise OutOfAllowance
            result = ask_cloudflare(settings["writer_model"], json.dumps(request).encode("utf-8"),
                                    "application/json", allowance)
            usage = result.get("usage", {})
            # Neurons per token for the writer model, from Cloudflare's price list.
            allowance.add(usage.get("prompt_tokens", 1500) * 0.0246
                          + usage.get("completion_tokens", 700) * 0.0773)
            answer = result.get("response")
            if answer is None:
                answer = result["choices"][0]["message"]["content"]
            try:
                if isinstance(answer, str):
                    answer = json.loads(answer[answer.index("["):answer.rindex("]") + 1])
                if len(answer) != len(batch) or not all(isinstance(a, str) for a in answer):
                    raise ValueError("wrong number of descriptions")
            except (ValueError, TypeError) as error:
                print(f"descriptions: trying again ({error})", flush=True)
                continue
            saved.update({digest(p): a for p, a in zip(batch, answer)})
            store.put_json(key, saved)
            break
        else:
            raise SystemExit("The writer model did not return usable picture descriptions. "
                             "Add [picture: ...] lines to the script instead.")
    return [saved[digest(p)] for p in passages]


def full_prompt(description, settings):
    """The description placed into the painting style at {subject}."""
    return settings["art_style"].replace("{subject}", description.rstrip(". "))


def thumbnail_words(title):
    """A short headline from the title, for scripts without thumbnail_text."""
    words = re.sub(r"[*|]", "", title.split(":")[0]).split()[:6]
    lines = [" ".join(words[i:i + 2]) for i in range(0, len(words), 2)]
    lines[-1] = f"*{lines[-1]}*"
    return "|".join(lines)


def plan(script, settings, store, allowance):
    """Everything about the video that is known before painting."""
    details, narration, markers = read_story(script)
    if not details.get("title"):
        raise SystemExit(f"{script.name} needs a title block at the top.")
    sentences = split_sentences(narration)
    if markers:
        groups = marked_groups(sentences, markers)
    else:
        firsts = automatic_groups(sentences, settings["sentences_per_picture"],
                                  settings["most_pictures"])
        passages = [" ".join(sentences[a:b]) for a, b in zip(firsts, firsts[1:] + [len(sentences)])]
        groups = list(zip(firsts, write_descriptions(script.stem, passages, settings, store, allowance)))
    thumbnail = details.get("thumbnail_picture") or (
        "a beautiful adult woman in her mid twenties with expressive eyes, her face close and large, "
        "filling the frame, looking at the viewer")
    prompts = [full_prompt(description, settings) for _, description in groups]
    prompts.append(full_prompt(thumbnail, settings))  # the thumbnail is last
    keys = [f"story/pictures/{digest(settings['picture_model'], settings['picture_width'], settings['picture_height'], p)}.jpg"
            for p in prompts]
    return {"details": details, "narration": narration, "sentences": len(sentences),
            "firsts": [first for first, _ in groups], "prompts": prompts, "keys": keys}


def paint_all(video, settings, store, allowance):
    """Paint whatever is not saved yet. Raises OutOfAllowance when today's share is used up."""
    have = set(store.keys("story/pictures/"))
    missing = list(dict.fromkeys((k, p) for k, p in zip(video["keys"], video["prompts"])
                                 if k not in have))
    cost = settings["neurons_per_picture"]
    fits = int(allowance.left() // cost)
    note(f"{len(video['keys'])} pictures needed, {len(missing)} still to paint "
         f"(about {len(missing) * cost:.0f} neurons). Today's allowance covers {fits}.")
    failed = []
    for number, (key, prompt) in enumerate(missing, 1):
        if allowance.left() < cost:
            raise OutOfAllowance
        for attempt in range(2):
            try:
                store.put(key, paint(prompt, settings, allowance), "image/jpeg")
                break
            except RuntimeError as error:
                note(f"Picture {number}, try {attempt + 1}: {error}", "warning")
        else:
            failed.append(key)
            if len(failed) > max(3, len(missing) // 10):
                raise SystemExit("Too many pictures failed. See the warnings above.")
        if number % 10 == 0 or number == len(missing):
            print(f"pictures: {number}/{len(missing)}", flush=True)
    return set(failed)


# ---------- making the video ----------

def contact_sheet(pictures, path):
    """One image with every picture and its number, for a quick look."""
    cell_w, cell_h, across = 384, 216, 5
    sheet = Image.new("RGB", (cell_w * across, cell_h * -(-len(pictures) // across)), (0, 0, 0))
    font = ImageFont.truetype(str(FONT), 30)
    for i, picture in enumerate(pictures):
        x, y = (i % across) * cell_w, (i // across) * cell_h
        sheet.paste(ImageOps.fit(picture, (cell_w, cell_h), Image.LANCZOS), (x, y))
        ImageDraw.Draw(sheet).text((x + 8, y + 4), str(i + 1), font=font, fill="white",
                                   stroke_width=3, stroke_fill="black")
    sheet.save(path, "JPEG", quality=85)


def moving_frame(base, number, progress, width, height, zoom):
    """A slow zoom and drift. Alternate pictures move in different directions."""
    progress = min(1.0, max(0.0, progress))
    amount = progress if number % 2 == 0 else 1 - progress
    crop_w = base.width / (1 + zoom * amount)
    crop_h = crop_w * height / width
    drift_x, drift_y = [(1, 0), (-1, 0), (0, 1), (-1, 1)][number % 4]
    left = (base.width - crop_w) * (0.5 + drift_x * (progress - 0.5) * 0.8)
    top = (base.height - crop_h) * (0.5 + drift_y * (progress - 0.5) * 0.6)
    return base.resize((width, height), Image.BILINEAR,
                       box=(left, top, left + crop_w, top + crop_h))


def render(pictures, starts, duration, wav, ass, settings, video_cfg, work, out_path):
    width, height, fps = video_cfg["width"], video_cfg["height"], video_cfg["fps"]
    zoom, fade = settings["zoom"], settings["crossfade_seconds"]
    size = (round(width * (1 + zoom)), round(height * (1 + zoom)))
    ends = starts[1:] + [duration]
    loaded = {}

    def frame(i, at):
        if i not in loaded:
            loaded[i] = ImageOps.fit(pictures[i], size, Image.LANCZOS)
        begin, end = starts[i] - fade / 2, ends[i] + fade / 2
        return moving_frame(loaded[i], i, (at - begin) / (end - begin), width, height, zoom)

    rate = video_cfg["max_video_bitrate"]
    # ffmpeg runs inside the work folder so the caption filter gets a plain file name.
    process = subprocess.Popen(
        ["ffmpeg", "-y", "-loglevel", "warning", "-stats", "-stats_period", "60",
         "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{width}x{height}", "-r", str(fps), "-i", "-",
         "-i", str(wav.resolve()), "-vf", f"ass={ass.name}", "-map", "0:v", "-map", "1:a",
         "-c:v", "libx264", "-preset", "veryfast", "-crf", str(video_cfg["crf"]),
         "-maxrate", rate, "-bufsize", str(int(rate.rstrip('M')) * 2) + "M",
         "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k", "-ar", "48000",
         "-t", f"{duration:.3f}", "-movflags", "+faststart", str(out_path.resolve())],
        stdin=subprocess.PIPE, cwd=work)
    current = 0
    for number in range(int(duration * fps) + 1):
        at = number / fps
        while current + 1 < len(pictures) and at >= starts[current + 1]:
            loaded.pop(current - 1, None)
            current += 1
        image = frame(current, at)
        # Cross-fade around the moment the picture changes.
        if current + 1 < len(pictures) and at > ends[current] - fade / 2:
            image = Image.blend(image, frame(current + 1, at), (at - ends[current] + fade / 2) / fade)
        elif current > 0 and at < starts[current] + fade / 2:
            image = Image.blend(frame(current - 1, at), image, (at - starts[current] + fade / 2) / fade)
        process.stdin.write(image.tobytes())
    process.stdin.close()
    if process.wait():
        raise SystemExit("ffmpeg failed while making the video.")


def make_video(script, video, failed, settings, store, args):
    """Narrate, caption and render. Returns the files to keep, the details file last."""
    from music import add_music
    from video import build_cues, make_voice, write_captions

    video_cfg = json.loads((ROOT / "video_settings.json").read_text(encoding="utf-8"))
    voice_cfg = json.loads((ROOT / "settings.json").read_text(encoding="utf-8"))
    name = script.stem
    work = args.out / f"work_{name}"
    shutil.rmtree(work, ignore_errors=True)
    work.mkdir(parents=True)

    # A picture that could not be painted is replaced by the one before it.
    pictures = []
    for key in video["keys"]:
        if key in failed:
            pictures.append(pictures[-1] if pictures else None)
        else:
            pictures.append(Image.open(io.BytesIO(store.get(key))).convert("RGB"))
    spare = next((p for p in pictures if p is not None), None)
    if spare is None:
        raise SystemExit("No picture could be painted.")
    pictures = [p if p is not None else spare for p in pictures]
    art = work / "thumbnail_art.png"
    pictures.pop().save(art)

    details = video["details"]
    thumbnail = args.out / f"{name}.jpg"
    make_thumbnail(art, thumbnail, details.get("thumbnail_text") or thumbnail_words(details["title"]),
                   details.get("thumbnail_style", ""))
    sheet = args.out / f"{name}.pictures.jpg"
    contact_sheet(pictures, sheet)

    narration = work / "narration.txt"
    narration.write_text(video["narration"], encoding="utf-8")
    wav, ass, mix = work / "voice.wav", work / "captions.ass", work / "mix.wav"
    timings, duration = make_voice(narration, video_cfg, voice_cfg, args.models, wav)
    if len(timings) != video["sentences"]:
        raise SystemExit("The sentence count changed between painting and narrating.")
    note(f"{name}: narration is {duration / 60:.1f} minutes")
    captions = args.out / f"{name}.srt"
    write_captions(build_cues(timings, video_cfg["captions"]["chars_per_line"]), video_cfg, ass, captions)
    add_music(wav, mix, ROOT / "music", video_cfg["music"], random.Random(digest(name)))

    # Each picture starts just before its first sentence is spoken.
    starts = [0.0] + [timings[first][1] - 0.3 for first in video["firsts"][1:]]
    movie = args.out / f"{name}.mp4"
    render(pictures, starts, duration, mix, ass, settings, video_cfg, work, movie)

    listing = args.out / f"{name}.pictures.txt"
    listing.write_text("".join(
        f"{n}. {int(start // 60)}:{int(start % 60):02}  {prompt}\n"
        for n, (start, prompt) in enumerate(zip(starts, video["prompts"]), 1)), encoding="utf-8")
    spoken = " ".join(video["narration"].split()).lower()
    details = {k: v for k, v in details.items() if k != "thumbnail_picture"}
    details["script_hash"] = hashlib.sha256(spoken.encode("utf-8")).hexdigest()
    info = args.out / f"{name}.json"
    info.write_text(json.dumps(details, ensure_ascii=False, indent=2), encoding="utf-8")
    shutil.rmtree(work)
    note(f"{name}: {len(pictures)} pictures, video is {movie.stat().st_size / 1e9:.2f} GB")
    return [movie, captions, thumbnail, sheet, listing, info]


# ---------- preview and publish ----------

def version(script, settings):
    """Changes whenever the script or the picture settings change."""
    used = {k: v for k, v in settings.items() if k not in ("auto_publish", "daily_neurons")}
    return digest(script.read_text(encoding="utf-8-sig"), used)


def save_preview(name, files, script_version, store):
    folder = f"previews/{name}/"
    for key in store.keys(folder):
        store.delete(key)
    kinds = {".mp4": "video/mp4", ".srt": "application/x-subrip", ".jpg": "image/jpeg",
             ".txt": "text/plain", ".json": "application/json"}
    for path in files:
        store.upload(path, folder + path.name, kinds[path.suffix])
        note(f"Saved in your bucket as {folder}{path.name} ({path.stat().st_size / 1e6:.1f} MB)")
    store.put(folder + "version.txt", script_version.encode(), "text/plain")


def publish(name, store):
    """Copy a preview to videos/, where the daily YouTube upload finds it."""
    target = f"videos/{datetime.now(timezone.utc):%Y-%m-%d_%H%M%S}/{name}"
    # The .json goes last, so the uploader only ever sees a complete video.
    for suffix in (".mp4", ".srt", ".jpg", ".json"):
        store.copy(f"previews/{name}/{name}{suffix}", target + suffix)
    for key in store.keys(f"previews/{name}/"):
        store.delete(key)
    note(f"{name}: queued for the next daily YouTube upload.")


def process(script, settings, store, args, wants_publish):
    name = script.stem
    pending = f"story/pending/{name}.json"
    wants_publish = wants_publish or settings["auto_publish"]
    wanted = version(script, settings)
    ready = store.get(f"previews/{name}/version.txt")
    if wants_publish and ready and ready.decode() == wanted:
        publish(name, store)
        store.delete(pending)
        return
    allowance = Allowance(store, settings["daily_neurons"])
    try:
        video = plan(script, settings, store, allowance)
        failed = paint_all(video, settings, store, allowance)
    except OutOfAllowance:
        store.put_json(pending, {"script": f"{SCRIPTS}/{script.name}", "publish": wants_publish})
        note(f"{name}: today's free allowance is used up. The painted pictures are saved. The rest "
             "will be painted after 5:00 AM Pakistan time (00:00 UTC), and then the video is made.")
        return
    files = make_video(script, video, failed, settings, store, args)
    save_preview(name, files, wanted, store)
    if wants_publish:
        publish(name, store)
    else:
        note(f"{name}: not published. Watch previews/{name}/{name}.mp4 in your bucket first.")
    store.delete(pending)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("scripts", nargs="*", type=Path)
    parser.add_argument("--publish", action="store_true", help="queue the video for YouTube")
    parser.add_argument("--resume", action="store_true", help="carry on with unfinished videos")
    parser.add_argument("--count-pending", action="store_true")
    parser.add_argument("--models", type=Path, default=ROOT / "models")
    parser.add_argument("--out", type=Path, default=ROOT / "out")
    args = parser.parse_args()

    settings = json.loads((ROOT / "story_settings.json").read_text(encoding="utf-8"))
    store = Store()
    waiting = [(key, store.get_json(key, {})) for key in store.keys("story/pending/")]
    if args.count_pending:
        print(len(waiting))
        return
    args.out.mkdir(parents=True, exist_ok=True)

    jobs = [(script, args.publish) for script in args.scripts]
    if args.resume:
        for key, entry in waiting:
            script = ROOT / entry["script"]
            if script.is_file():
                jobs.append((script, entry["publish"]))
            else:
                store.delete(key)  # the script was removed
    if not jobs:
        note("Nothing to do.")
    for script, wants_publish in jobs:
        process(script, settings, store, args, wants_publish)


if __name__ == "__main__":
    try:
        main()
    except SystemExit as error:
        if isinstance(error.code, str):
            note(error.code, "error")
            sys.exit(1)
        raise
