# voice-pie its object is in uj account

Turns text scripts into narration MP3s with two fixed female voices,
using the free [Kokoro](https://github.com/thewh1teagle/kokoro-onnx) model.

| Voice | Mix | Accent setting |
|---|---|---|
| 2 (heart) | 100% `af_heart` | `en-us` |
| 6 (blend) | 50% `af_heart` + 50% `bf_isabella` | `en-us` |

All settings are in `settings.json`. Speed is 1.0, with no pitch change or
sound effects. Changing the settings changes how the voices sound.

## Make audio from a new script

1. Add a `.txt` file in `scripts/` (for example `scripts/lesson2.txt`) and commit it to `main`.
2. Open **Actions → Make narration** and wait for the run to finish.
3. Download the MP3 files from **Artifacts** at the bottom of the run page.

To run it again by hand, use **Actions → Make narration → Run workflow**.
GitHub deletes artifacts after a while (90 days by default), so save the ones you want.

## Writing a script

- A blank line starts a new paragraph, with a 1.6 second pause.
- `[pause 2]` on its own line sets the pause length at that point.
- `...` adds a short hesitation, and a comma adds a small breath.

Compare `scripts/example.txt` with `scripts/example_polished.txt`.

## Run on your own computer

Needs Python 3.13 and ffmpeg. Put the two model files from the
[model release](https://github.com/thewh1teagle/kokoro-onnx/releases/tag/model-files-v1.0)
in `models/`, then:

```bash
pip install -r requirements.txt
python narrate.py scripts/example.txt --voice both
```

## Make a captioned video

1. Add a script as a `.txt` file in `video_scripts/` and commit it to `main`.
2. **Actions → Make video** reads it with voice 6, picks random clips from
   `catalog/catalogs.json`, burns in captions and uploads to R2.
3. Find the result in your bucket under `videos/<date_time>/`:
   the `.mp4`, a `.srt` caption file and the list of clips used.

A new or changed script starts a new video. Voice, clip length, categories and
caption style are in `video_settings.json`.

Needs these repository secrets: `R2_ACCOUNT_ID`, `R2_ACCESS_KEY_ID`,
`R2_SECRET_ACCESS_KEY`, `R2_BUCKET_NAME`, and optionally `R2_PUBLIC_URL`.

### Captions and music

- Each word turns fully bright as it is spoken. Words still to come are faded;
  change `upcoming_opacity` in `video_settings.json` (1 = no fading).
- Slow background music plays under the voice. A larger `below_voice_db` makes it quieter.
- By default the music is composed by `music.py`. To use your own, put audio files
  in a `music/` folder (one is picked at random). Only use tracks you have the right to publish.
