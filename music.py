#!/usr/bin/env python3
"""Slow background music under the narration.

Uses a track from the music/ folder if there is one. Otherwise composes a soft
ambient loop in code: slow chords with a few gentle notes on top.
"""
import subprocess

import numpy as np
import soundfile as sf

RATE = 48000
AUDIO_TYPES = {".mp3", ".wav", ".m4a", ".ogg", ".flac"}
# Cmaj9, Am9, Fmaj9, G6 as MIDI note numbers
CHORDS = [[48, 55, 59, 62, 64], [45, 52, 55, 59, 60], [41, 48, 52, 55, 57], [43, 50, 55, 59, 64]]


def decode(path):
    raw = subprocess.run(
        ["ffmpeg", "-loglevel", "error", "-i", str(path), "-f", "f32le", "-ac", "2",
         "-ar", str(RATE), "-"], capture_output=True, check=True).stdout
    return np.frombuffer(raw, np.float32).reshape(-1, 2).copy()


def hertz(note):
    return 440 * 2 ** ((note - 69) / 12)


def compose(rng, chord_seconds=8):
    """A stereo loop that repeats without a seam."""
    key = rng.randrange(-3, 3)
    chords = CHORDS + CHORDS
    size = chord_seconds * RATE * len(chords)
    loop = np.zeros((size, 2))

    def add(start, samples):
        index = (np.arange(len(samples)) + start) % size  # the end wraps to the start
        loop[index] += samples

    for number, chord in enumerate(chords):
        start = number * chord_seconds * RATE
        length = int((chord_seconds + 4) * RATE)
        t = np.arange(length) / RATE
        swell = np.sin(np.clip(t / 4, 0, 1) * np.pi / 2) ** 2
        swell *= np.cos(np.clip((t - chord_seconds) / 4, 0, 1) * np.pi / 2) ** 2
        for note in chord:
            f = hertz(note + key)
            stereo = []
            for detune in (0.998, 1.002):
                phase = 2 * np.pi * f * detune * t + rng.uniform(0, 6.28)
                stereo.append(np.sin(phase) + 0.18 * np.sin(2 * phase) + 0.05 * np.sin(3 * phase))
            add(start, np.stack(stereo, axis=1) * (swell * 0.12)[:, None])
        for beat in (1.0, 3.5, 6.0):
            if rng.random() < 0.3:
                continue
            f = hertz(rng.choice(chord[1:]) + 12 + key)
            t = np.arange(4 * RATE) / RATE
            tone = (np.sin(2 * np.pi * f * t) + 0.2 * np.sin(4 * np.pi * f * t))
            tone *= np.minimum(t / 0.04, 1) * np.exp(-t * 1.4) * np.clip((4 - t) / 0.5, 0, 1)
            pan = rng.uniform(0.3, 0.7)
            add(start + int(beat * RATE), np.outer(tone * 0.16, [1 - pan, pan]))

    # Room reverb, applied in a circle so that the loop stays seamless.
    noise = np.random.default_rng(rng.randrange(1 << 30))
    tail = np.arange(3 * RATE) / RATE
    for channel in range(2):
        impulse = noise.standard_normal(len(tail)) * np.exp(-tail * 2.2)
        impulse *= 0.6 / np.sqrt(np.sum(impulse ** 2))
        impulse[0] += 1
        loop[:, channel] = np.fft.irfft(
            np.fft.rfft(loop[:, channel]) * np.fft.rfft(impulse, size), size)
    return loop.astype(np.float32)


def add_music(voice_path, out_path, folder, settings, rng):
    """Write narration plus quiet, faded background music to out_path."""
    voice = decode(voice_path)
    tracks = sorted(p for p in folder.glob("*") if p.suffix.lower() in AUDIO_TYPES)
    if tracks:
        track = rng.choice(tracks)
        music = decode(track)
        print(f"music: {track.name}", flush=True)
    else:
        music = compose(rng)
        print("music: composed ambient loop", flush=True)
    music = np.tile(music, (len(voice) // len(music) + 1, 1))[: len(voice)]

    # Set the level relative to the voice while it is speaking.
    frames = voice[: len(voice) // 4800 * 4800, 0].reshape(-1, 4800)
    loudness = np.sqrt((frames ** 2).mean(axis=1))
    speech = np.sqrt((loudness[loudness > 0.02] ** 2).mean())
    level = np.sqrt((music ** 2).mean())
    music *= speech * 10 ** (-settings["below_voice_db"] / 20) / max(level, 1e-9)

    fade_in = min(int(settings["fade_in"] * RATE), len(music))
    fade_out = min(int(settings["fade_out"] * RATE), len(music))
    music[:fade_in] *= np.linspace(0, 1, fade_in)[:, None]
    music[-fade_out:] *= np.linspace(1, 0, fade_out)[:, None]

    mix = voice + music
    mix *= min(1.0, 0.97 / np.abs(mix).max())
    sf.write(out_path, mix, RATE, subtype="PCM_16")
