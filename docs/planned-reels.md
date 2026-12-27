# Planned reels

A planned reel is one video on a theme you choose, with the Arabic and a verbatim English translation under it. You get the file by email to look at first, and posting it is a separate step. Nothing here reads or moves the cursors in `state.json`.

No passage can be used yet. The themes and their passages are in `themes.json`, a list kept by hand, and none of its 33 passages is marked `verified`.

## Verify a passage

1. Read the ayahs before and after it, and a summary from a tafsir you trust. The range has to read as a complete thought by itself.
2. In `themes.json`, set `verified` to `true` and put the date in `verified_on`.

Until you do that, the planner lists the passage as `UNVERIFIED`, `--pick` refuses it, and so does the renderer.

## Plan it

Match a theme or a topic and see how long each candidate runs:

```bash
python3 plan_reel.py --topic "flood relief" --reciter ar.minshawi
python3 plan_reel.py --theme hardship-and-relief --pick 1
```

The matching is a plain keyword search, and the choice of passage is yours. `--pick N` writes `output/reels/<slug>/reel_plan.json`.

A planned reel has to finish in under 60 seconds. The planner downloads the recitation by the reciter you chose and measures it, and a passage that would run long shows as `OVER BUDGET` and can't be picked.

The translation is on unless you pass `--no-translation`. If you pass `--scenery`, use words from nature. The footage must not show people, animals' faces, crosses, idols, graves or a brand, and nothing in it should move fast behind the words. The renderer passes over a clip whose title names any of that, but a title can leave things out, so look for it in the finished reel.

## Render it

```bash
python3 generate_videos.py --plan output/reels/<slug>/reel_plan.json
```

This writes the video, its record and the caption files into the reel's own folder. It checks the length again before it encodes anything.

The translation stands under the ayah in smaller letters and changes with it, and the last line names it. One that's too long for that place comes in parts, and every part begins with a sentence. Only a sentence that doesn't fit by itself is cut. Gentium Book has no letter for the salla Allahu alayhi wa sallam ligature, which 34 ayahs of this translation use, so the renderer refuses a passage that has it. None of the 33 does.

## Look at it, then post it

```bash
python3 deliver_reel.py output/reels/<slug>
```

This emails the reel and its caption to you. It needs `SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`, `SMTP_PASS` and `DELIVER_TO`, which [automation-setup.md](automation-setup.md) explains. A file of 22 MB or more isn't attached, and the email gives its path instead.

When you're happy with it, post that one file, with a dry run first:

```bash
python3 auto_post.py --video output/reels/<slug>/<file>.mp4 --dry-run
python3 auto_post.py --video output/reels/<slug>/<file>.mp4
```

The caption, the title and the description come from the files beside the video, and `state.json` doesn't record it.
