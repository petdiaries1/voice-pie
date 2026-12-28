#!/usr/bin/env python3
"""Turn text scripts into narration MP3s with the voices in settings.json."""
import argparse
import json
import re
import subprocess
import tempfile
from pathlib import Path

import numpy as np
import soundfile as sf
from kokoro_onnx import Kokoro

ROOT = Path(__file__).resolve().parent
PAUSE = re.compile(r"^\[pause\s+(\d+(?:\.\d+)?)\]$", re.IGNORECASE)


def parse_script(text, paragraph_pause, end_pause):
    """Return [(paragraph, pause_after_seconds), ...].

    A blank line ends a paragraph. A line such as [pause 1.4] ends it too,
    and sets the length of that pause.
    """
    parts, lines = [], []

    def flush():
        if lines:
            parts.append([" ".join(lines), paragraph_pause])
            lines.clear()

    for number, raw in enumerate(text.splitlines(), 1):
        line = raw.strip()
        match = PAUSE.match(line)
        if match:
            flush()
            if parts:
                parts[-1][1] = float(match.group(1))
        elif line.lower().startswith("[pause"):
            raise SystemExit(f"Line {number}: write pauses as [pause 1.5], got {line!r}")
        elif line:
            lines.append(line)
        else:
            flush()
    flush()
    if not parts:
        raise SystemExit("The script has no text to read.")
    parts[-1][1] = end_pause
    return parts


def voice_style(kokoro, mix):
    if len(mix) == 1:
        return next(iter(mix))
    return sum(weight * kokoro.get_voice_style(name) for name, weight in mix.items())


def narrate(kokoro, parts, voice, cfg, out_path):
    style = voice_style(kokoro, voice["mix"])
    chunks = []
    for text, pause in parts:
        audio, rate = kokoro.create(text, voice=style, speed=cfg["speed"], lang=voice["lang"])
        audio = audio.copy()
        fade = int(cfg["fade_seconds"] * rate)
        audio[:fade] *= np.linspace(0, 1, fade)
        audio[-fade:] *= np.linspace(1, 0, fade)
        chunks += [audio, np.zeros(int(pause * rate), dtype=audio.dtype)]

    full = np.concatenate(chunks)
    full *= cfg["peak"] / np.abs(full).max()

    with tempfile.TemporaryDirectory() as tmp:
        wav = Path(tmp) / "narration.wav"
        sf.write(wav, full, rate, subtype="PCM_24")
        subprocess.run(
            ["ffmpeg", "-y", "-loglevel", "error", "-i", str(wav),
             "-ar", str(cfg["sample_rate_out"]), "-b:a", cfg["mp3_bitrate"], str(out_path)],
            check=True,
        )
    print(f"{out_path}  ({len(full) / rate:.1f} s)")


def main():
    cfg = json.loads((ROOT / "settings.json").read_text(encoding="utf-8"))
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("scripts", nargs="+", type=Path, help="text files to read aloud")
    parser.add_argument("--voice", choices=[*cfg["voices"], "both"], default="both")
    parser.add_argument("--models", type=Path, default=ROOT / "models")
    parser.add_argument("--out", type=Path, default=ROOT / "out")
    args = parser.parse_args()

    kokoro = Kokoro(str(args.models / "kokoro-v1.0.onnx"), str(args.models / "voices-v1.0.bin"))
    args.out.mkdir(parents=True, exist_ok=True)
    wanted = list(cfg["voices"]) if args.voice == "both" else [args.voice]

    for script in args.scripts:
        parts = parse_script(script.read_text(encoding="utf-8-sig"),
                             cfg["paragraph_pause"], cfg["end_pause"])
        for key in wanted:
            voice = cfg["voices"][key]
            narrate(kokoro, parts, voice, cfg,
                    args.out / f"{script.stem}_voice{key}_{voice['name']}.mp3")


if __name__ == "__main__":
    main()
