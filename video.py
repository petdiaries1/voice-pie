#!/usr/bin/env python3
"""Make a captioned video: narration, stock clips and sentence captions."""
import argparse
import difflib
import hashlib
import json
import random
import re
import shutil
import subprocess
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np
import soundfile as sf
from kokoro_onnx import Kokoro

from music import add_music
from narrate import parse_script, split_front_matter, voice_style
from thumbnail import find_artwork, make_thumbnail

ROOT = Path(__file__).resolve().parent
# A sentence ends at . ! or ? when a capital letter or a quote follows.
SENTENCE_END = re.compile(r"""(?:(?<=[.!?])|(?<=[.!?]["”]))\s+(?=["“A-Z0-9])""")


def run(*cmd):
    subprocess.run([str(c) for c in cmd], check=True)


# ---------- voice ----------

def phonemes_only(text):
    return "".join(c for c in text if c not in " .,;:!?…—\"“”()-ˈˌ")


def word_starts(kokoro, sentence, spoken, lang):
    """When each written word of a sentence starts, in seconds."""
    heard = [(p.phoneme, p.start) for p in spoken if phonemes_only(p.phoneme)]
    expected = [phonemes_only(kokoro.tokenizer.phonemize(w, lang)) for w in sentence.split()]
    offsets = np.cumsum([0] + [len(e) for e in expected])[:-1]
    # Words can sound slightly different in context, so match them loosely.
    blocks = difflib.SequenceMatcher(None, "".join(expected), "".join(h[0] for h in heard),
                                     autojunk=False).get_opcodes()
    starts, latest = [], 0.0
    for offset in offsets:
        position = len(heard) - 1
        for _, a, a_end, b, b_end in blocks:
            if a <= offset < a_end:
                position = b + int((offset - a) * (b_end - b) / (a_end - a))
                break
        latest = max(latest, heard[min(position, len(heard) - 1)][1])
        starts.append(latest)
    return starts


def make_voice(script, settings, voice_cfg, models, wav_path):
    """Read the script one sentence at a time.

    Returns [(sentence, start, end, pause, word_start_times)] and the total length.
    """
    kokoro = Kokoro(str(models / "kokoro-timed.onnx"), str(models / "voices-v1.0.bin"))
    voice = voice_cfg["voices"][settings["voice"]]
    style = voice_style(kokoro, voice["mix"])
    paragraphs = parse_script(script.read_text(encoding="utf-8-sig"),
                              voice_cfg["paragraph_pause"], voice_cfg["end_pause"])
    paragraphs[-1][1] = settings["end_pause"]
    sentences = []
    for text, paragraph_pause in paragraphs:
        parts = SENTENCE_END.split(text)
        for i, sentence in enumerate(parts):
            last = i == len(parts) - 1
            sentences.append((sentence, paragraph_pause if last else settings["sentence_pause"]))

    chunks, timings, samples, rate = [], [], 0, 24000
    for number, (sentence, pause) in enumerate(sentences, 1):
        # No added pauses: the audio is then the same as the approved voice.
        audio, rate, spoken = kokoro.create_timed(
            sentence, voice=style, speed=voice_cfg["speed"], lang=voice["lang"],
            sentence_pause=0, clause_pause=0)
        audio = audio.copy()
        fade = int(voice_cfg["fade_seconds"] * rate)
        audio[:fade] *= np.linspace(0, 1, fade)
        audio[-fade:] *= np.linspace(1, 0, fade)
        gap = np.zeros(int(pause * rate), dtype=audio.dtype)
        begin = samples / rate
        starts = [begin + t for t in word_starts(kokoro, sentence, spoken, voice["lang"])]
        timings.append((sentence, begin, (samples + len(audio)) / rate, pause, starts))
        chunks += [audio, gap]
        samples += len(audio) + len(gap)
        if number % 20 == 0 or number == len(sentences):
            print(f"voice: {number}/{len(sentences)} sentences", flush=True)

    full = np.concatenate(chunks)
    full *= voice_cfg["peak"] / np.abs(full).max()
    sf.write(wav_path, full, rate, subtype="PCM_24")
    return timings, len(full) / rate


# ---------- captions ----------

def best_break(text):
    """Position of the space to split at: near the middle, after punctuation if possible."""
    middle = len(text) / 2
    joining = ("and ", "but ", "or ", "because ", "that ", "who ", "which ", "when ", "with ")

    def cost(i):
        penalty = 0
        if text[i - 1] not in ",;:.…—":
            penalty = 16 if text[i + 1:].startswith(joining) else 32
        return abs(i - middle) + penalty

    spaces = [i for i, char in enumerate(text) if char == " "]
    return min(spaces, key=cost) if spaces else None


def split_cue(text, limit):
    if len(text) <= limit:
        return [text]
    i = best_break(text)
    if i is None:
        return [text]
    return split_cue(text[:i], limit) + split_cue(text[i + 1:], limit)


def two_lines(text, per_line):
    if len(text) <= per_line:
        return [text]
    i = best_break(text)
    return [text] if i is None else [text[:i], text[i + 1:]]


def build_cues(timings, per_line):
    """One cue per sentence. Long sentences become several.

    Returns [(start, end, lines, word_start_times)].
    """
    cues = []
    for sentence, start, end, pause, starts in timings:
        clean = re.sub(r"[{}\\]", "", sentence).replace("...", "…")
        parts = split_cue(clean, per_line * 2)
        first = 0
        for i, part in enumerate(parts):
            count = len(part.split())
            times = list(starts[first:first + count])
            first += count
            last = i == len(parts) - 1
            begin = start if i == 0 else times[0]
            stop = end + min(pause, 0.4) if last else starts[first]
            times[0] = begin
            cues.append((begin, stop, two_lines(part, per_line), times))
    return cues


def highlighted(lines, spoken, dim):
    """Caption text with the first `spoken` words bright and the rest faded."""
    number, out = 0, []
    for line in lines:
        words = []
        for word in line.split():
            if number == spoken:
                word = f"{{\\1a&H{dim:02X}&}}" + word
            words.append(word)
            number += 1
        out.append(" ".join(words))
    return "\\N".join(out)


def timestamp(seconds, ass):
    ms = int(round(seconds * 1000))
    hours, ms = divmod(ms, 3_600_000)
    minutes, ms = divmod(ms, 60_000)
    secs, ms = divmod(ms, 1000)
    if ass:
        return f"{hours}:{minutes:02}:{secs:02}.{ms // 10:02}"
    return f"{hours:02}:{minutes:02}:{secs:02},{ms:03}"


def write_captions(cues, settings, ass_path, srt_path):
    c = settings["captions"]
    header = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {settings['width']}
PlayResY: {settings['height']}
WrapStyle: 2
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Default,{c['font']},{c['size']},&H00FFFFFF,&H00FFFFFF,&H00101010,&H80000000,0,0,0,0,100,100,0,0,1,{c['outline']},{c['shadow']},2,80,80,{c['bottom_margin']},1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    dim = round(255 * (1 - c["upcoming_opacity"]))  # ASS counts transparency
    events = []
    for begin, stop, lines, times in cues:
        for k, at in enumerate(times):
            until = times[k + 1] if k + 1 < len(times) else stop
            if timestamp(at, True) != timestamp(until, True):
                events.append(f"Dialogue: 0,{timestamp(at, True)},{timestamp(until, True)},"
                              f"Default,,0,0,0,,{highlighted(lines, k + 1, dim)}\n")
    events = "".join(events)
    ass_path.write_text(header + events, encoding="utf-8")
    srt_path.write_text("".join(
        f"{n}\n{timestamp(a, False)} --> {timestamp(b, False)}\n" + "\n".join(lines) + "\n\n"
        for n, (a, b, lines, _) in enumerate(cues, 1)), encoding="utf-8")


# ---------- clips ----------

def candidate_clips(catalog_path, settings, rng):
    """All usable clips, ordered so that categories are mixed evenly."""
    videos = json.loads(catalog_path.read_text(encoding="utf-8"))["videos"]
    shortest, longest = settings["clip_source_seconds"]
    wanted = settings["categories"]
    groups, seen = {}, set()
    for v in videos:
        url = v.get("video_url")
        if (url and url not in seen
                and (not wanted or v.get("category") in wanted)
                and v.get("width", 0) >= 1280 and v.get("width", 0) > v.get("height", 0)
                and shortest <= v.get("duration", 0) <= longest):
            seen.add(url)
            groups.setdefault(v.get("category"), []).append(v)
    for group in groups.values():
        rng.shuffle(group)
    while groups:
        names = list(groups)
        rng.shuffle(names)
        for name in names:
            yield groups[name].pop()
            if not groups[name]:
                del groups[name]


def frame_count(path):
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=nb_frames",
         "-of", "csv=p=0", str(path)], capture_output=True, text=True, check=True).stdout
    return int(out.strip().rstrip(","))


def make_segment(video, index, seconds, settings, work):
    """Download one clip and convert it to a fixed size. Return None if it fails."""
    raw, segment = work / f"raw_{index}.mp4", work / f"seg_{index:05}.mp4"
    w, h, fps = settings["width"], settings["height"], settings["fps"]
    try:
        request = urllib.request.Request(video["video_url"], headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(request, timeout=60) as response, raw.open("wb") as out:
            shutil.copyfileobj(response, out)
        run("ffmpeg", "-y", "-loglevel", "error", "-i", raw, "-t", f"{seconds:.3f}", "-an",
            "-vf", f"scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h},"
                   f"fps={fps},setsar=1,format=yuv420p",
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "18",
            "-video_track_timescale", "15360", segment)
        frames = frame_count(segment)
        if frames < fps * 2:
            raise ValueError("clip too short")
        return segment, frames, video
    except Exception as error:
        print(f"skipped {video['video_url']}: {error}", flush=True)
        segment.unlink(missing_ok=True)
        return None
    finally:
        raw.unlink(missing_ok=True)


def collect_segments(catalog_path, settings, duration, work, rng):
    needed = int(duration * settings["fps"]) + settings["fps"]
    clips = candidate_clips(catalog_path, settings, rng)
    segments, total, index, failures = [], 0, 0, 0
    with ThreadPoolExecutor(max_workers=3) as pool:
        while total < needed:
            average = sum(settings["clip_seconds"]) / 2
            batch = min(12, int((needed - total) / settings["fps"] / average) + 1)
            jobs = []
            for _ in range(batch):
                video = next(clips, None)
                if video is None:
                    break
                seconds = min(rng.uniform(*settings["clip_seconds"]), video["duration"])
                jobs.append(pool.submit(make_segment, video, index, seconds, settings, work))
                index += 1
            if not jobs:
                raise SystemExit("Ran out of clips in the catalog.")
            for job in jobs:
                result = job.result()
                if result is None:
                    failures += 1
                    continue
                if total < needed:
                    segments.append(result)
                    total += result[1]
            if failures > 30 and failures > len(segments):
                raise SystemExit("Too many clip downloads failed. Check the catalog links.")
            print(f"clips: {len(segments)} ready, {total / settings['fps']:.0f} of {duration:.0f} s",
                  flush=True)
    return segments


# ---------- video ----------

def render(segments, wav, ass, duration, settings, work, out_path):
    listing = work / "segments.txt"
    listing.write_text("".join(f"file '{s[0].name}'\n" for s in segments), encoding="utf-8")
    rate = settings["max_video_bitrate"]
    # ffmpeg runs inside the work folder so the caption filter gets a plain file name.
    subprocess.run(
        ["ffmpeg", "-y", "-loglevel", "warning", "-stats", "-stats_period", "60",
         "-f", "concat", "-safe", "0", "-i", listing.name, "-i", str(wav.resolve()),
         "-vf", f"ass={ass.name}", "-map", "0:v", "-map", "1:a",
         "-c:v", "libx264", "-preset", "veryfast", "-crf", str(settings["crf"]),
         "-maxrate", rate, "-bufsize", str(int(rate.rstrip('M')) * 2) + "M",
         "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k", "-ar", "48000",
         "-t", f"{duration:.3f}", "-movflags", "+faststart", str(out_path.resolve())],
        check=True, cwd=work)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("script", type=Path)
    parser.add_argument("--models", type=Path, default=ROOT / "models")
    parser.add_argument("--catalog", type=Path, default=ROOT / "catalog" / "catalogs.json")
    parser.add_argument("--out", type=Path, default=ROOT / "out")
    parser.add_argument("--seed", type=int, help="repeat the same clip choice")
    args = parser.parse_args()

    settings = json.loads((ROOT / "video_settings.json").read_text(encoding="utf-8"))
    voice_cfg = json.loads((ROOT / "settings.json").read_text(encoding="utf-8"))
    seed = args.seed if args.seed is not None else random.randrange(1_000_000)
    rng = random.Random(seed)

    name = args.script.stem
    details, body = split_front_matter(args.script.read_text(encoding="utf-8-sig"))
    work = args.out / f"work_{name}"
    shutil.rmtree(work, ignore_errors=True)
    work.mkdir(parents=True)
    wav, ass = work / "voice.wav", work / "captions.ass"

    # First, so that a problem with the image shows up before the long work.
    thumbnail = args.out / f"{name}.jpg"
    thumbnail.unlink(missing_ok=True)
    artwork = find_artwork(args.script)
    if artwork and details.get("title"):
        make_thumbnail(artwork, thumbnail, details.get("thumbnail_text", ""),
                       details.get("thumbnail_style", ""))
        print(f"::notice::{name}: thumbnail made from {artwork.name}", flush=True)
    elif details.get("thumbnail_text"):
        print(f"::warning::{name}: there is no image named {name}.jpg or .png next to the "
              "script, so no thumbnail was made.", flush=True)

    timings, duration = make_voice(args.script, settings, voice_cfg, args.models, wav)
    print(f"::notice::{name}: narration is {duration / 60:.1f} minutes", flush=True)
    cues = build_cues(timings, settings["captions"]["chars_per_line"])
    write_captions(cues, settings, ass, args.out / f"{name}.srt")

    mix = work / "mix.wav"
    add_music(wav, mix, ROOT / "music", settings["music"], rng)

    segments = collect_segments(args.catalog, settings, duration, work, rng)
    video = args.out / f"{name}.mp4"
    render(segments, mix, ass, duration, settings, work, video)
    (args.out / f"{name}.clips.txt").write_text(
        f"seed {seed}\n" + "".join(f"{s[2].get('page_url') or s[2]['video_url']}\n" for s in segments),
        encoding="utf-8")
    # Only videos with a title get this file, and only those are uploaded to YouTube.
    details_file = args.out / f"{name}.json"
    details_file.unlink(missing_ok=True)
    if details.get("title"):
        spoken = " ".join(body.split()).lower()
        details["script_hash"] = hashlib.sha256(spoken.encode("utf-8")).hexdigest()
        details_file.write_text(json.dumps(details, ensure_ascii=False, indent=2), encoding="utf-8")
    shutil.rmtree(work)
    print(f"::notice::{name}: {len(segments)} clips, video is {video.stat().st_size / 1e9:.2f} GB")


if __name__ == "__main__":
    main()
