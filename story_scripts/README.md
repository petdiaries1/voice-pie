# Painted videos

Put a script here as `name.txt` and commit it. The **Make painted video** workflow
paints the pictures, narrates the script, adds captions and music, makes the
thumbnail and saves everything to `previews/name/` in your R2 bucket.

## The script

```
---
title: Your title
description: |
  Your description.
tags: one, two, three
thumbnail_text: SHORT|HEAD|*LINE*
thumbnail_picture: a beautiful adult woman, face large, looking at the viewer
---
[picture: a lighthouse alone in a stormy sea at dusk]
The sentences this picture belongs to.
[pause 2]
More of the script.
```

- A `[picture: ...]` line starts a new picture. Put it on its own line.
- Describe any scene that fits the words. The oil-painting style around it is
  `art_style` in `story_settings.json`.
- No `[picture: ...]` lines at all? Then a picture is described for you for every
  two or three sentences.
- `thumbnail_text`: `|` starts a new line and `*stars*` make words red.

## Publishing

A new video is **not** uploaded to YouTube until you say so. Watch it in R2 first.
The thumbnail and a sheet of all the paintings are also on the `story-preview`
branch. Then add the script's name (without `.txt`) as a line in
`story_publish.txt`, or run **Actions → Make painted video** with **Publish**
ticked. The daily YouTube upload does the rest.

To publish every video without checking, set `"auto_publish": true` in
`story_settings.json`.

## The free allowance

Cloudflare gives 10,000 neurons a day, about 95 pictures. If a video needs more
than what is left, the painted pictures are saved and the workflow carries on
after 5:00 AM Pakistan time. Pictures are never painted twice, so changing one
`[picture: ...]` line repaints only that picture.

## Removing this

Delete `story_scripts/`, `story_publish.txt`, `story.py`, `story_settings.json` and
`.github/workflows/story.yml`. Your other workflows do not use them.
