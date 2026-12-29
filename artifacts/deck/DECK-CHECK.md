# Deck check: CyberRange 5-minute talk

Date: 2026-12-30. Branch: `agent/daybreak-eval-and-docs`.

## Files

| File | Content |
|---|---|
| `cyberrange-5min.html` | The deck. One file. No external resources. 8 slides. |
| `SPEAKER-NOTES.md` | Spoken text for each slide, with word count and time. |
| `render/s1.png` to `render/s8.png` | The final render of each slide, 1920x1080. |
| `demo.mp4` | NOT in the repository. The owner supplies it. Put it in the same folder as the deck. |

How to use the deck: Right, Space or PageDown = next. Left or PageUp = previous. Home and End work. `cyberrange-5min.html#3` opens slide 3. Print gives one slide per page.

## Slide list

| # | Title | One idea |
|---|---|---|
| 1 | 基於生成式 AI 的紅隊場景自動建置與驗證系統 / From threat reports to testable cyber ranges | Title, author, advisor, NYCU CS |
| 2 | A hands-on lab is slow to build, and a model alone is not safe to trust | The problem and who has it |
| 3 | One threat report in, one tested lab out | One-line description and the 6-box pipeline |
| 4 | Two users, one lab | Instructor and student use cases. Worked example: Equifax / Struts S2-045 |
| 5 | From report to a reviewable lab plan | Results 1: time |
| 6 | The same LLM, without and with the guards | Results 2: guard ablation, plus the four-model line |
| 7 | What the system does not do, and what is not verified | Limits and status |
| 8 | Instructor view, then student view | Demo video placeholder and closing line |

## Numbers and their sources

Source short names:

- **PAPER** = `artifacts/paper-acl/PAPER-UPDATE.md`
- **ABL** = `/home/tyc4d/cr-project/.worktrees/qa-eval/artifacts/qa-eval/ablation-unguarded-2026-12-30/ABLATION.md`
- **MC** = `MODEL-COMPARISON.md` in the same folder as ABL
- **POSTER** = `artifacts/poster/a1-daybreak/poster-a1.html`

| Slide | Number or fact on the slide | Source |
|---|---|---|
| 2, 5 | "weeks of effort per scenario" (Garg et al., 2025) | PAPER, Abstract and §7.3 |
| 2 | a survey of 107 publications | PAPER, §1 and §7.3 |
| 5 | 77.4 s median, report to reviewable plan | PAPER, §7.3. MC, row gpt-4.1-mini. POSTER (as 77 s) |
| 5 | longest 178 s | PAPER, §7.3. POSTER |
| 5 | 61 reports, model `gpt-4.1-mini` | PAPER, §7.3 ("over 61 sources"). POSTER ("Median of 61 reports") |
| 5 | not measured: instructor review, approval, deployment. No manual timing. No speed-up factor | PAPER, §7.3 |
| 6 | 60 real reports, 3 models | ABL, "What was compared". PAPER, Table 5 |
| 6 | unsupported items shown as fact, without guards: 216/216, 76/76, 88/88 | ABL, row 1e (three tables). PAPER, Table 5 |
| 6 | the same, with guards: 0/441, 0/58, 0/63 | ABL, row 1e. PAPER, Table 5 |
| 6 | lab files that pass the safety check, without guards: 0/60, 0/58, 0/52 | ABL, row 4a. PAPER, Table 5 |
| 6 | the same, with guards: 14/14, 11/11, 19/19 | ABL, row 4a. PAPER, Table 5 |
| 6 | lab file written where the system refuses, without guards: 45/45, 47/49, 36/41 | ABL, row 3. PAPER, Table 5 |
| 6 | the same, with guards: 0/45, 0/49, 0/41 | ABL, row 3 ("refused by definition"). PAPER, Table 5 |
| 6 | "The unguarded output has no status field" | ABL, row 1e, "How measured". PAPER, §7.1 |
| 6 | "The safety check is the policy of the product" | ABL, Limits. PAPER, §7.1 |
| 6 | four models, two providers, guards unchanged: gpt-4.1-mini, gpt-5.6-sol, claude-haiku-5-5, claude-sonnet-5-6 | MC, table. PAPER, Abstract and §7.2 |
| 4 | Equifax / Struts S2-045. The probe worked in the lab, linked to one attack step | POSTER, section 4, Type 1 |
| 7 | Horizon and Windows/AD: not reproducible | POSTER, section 4, Type 2 (CISA AA22-320A) |
| 7 | no lab file when the system cannot build the lab safely | ABL, headline 2. PAPER, §7.1 |
| 7 | no invented version numbers or CVE ids in either arm | ABL, headline 4. PAPER, §7.1 |
| 7 | word-for-word quoting depends mostly on the model | ABL, headline 5. PAPER, §7.1 |
| 7 | in progress, not verified on the real platform: Windows Server 2019 targets, automatic flag planting | Task text from the Lead. No number |
| 8 | "Demo video (3 min)" | Task text from the Lead |

Numbers only in the speaker notes: none. Each number in the notes is also on a slide.

The deck does not use the words "N times faster" or a speed-up factor.

## Timing

Pace: 130 words per minute. Counts are for the spoken text only.

| Slide | Words | Time |
|---|---|---|
| 1 | 42 | 19 s |
| 2 | 81 | 37 s |
| 3 | 86 | 40 s |
| 4 | 72 | 33 s |
| 5 | 85 | 39 s |
| 6 | 102 | 47 s |
| 7 | 78 | 36 s |
| 8 | 55 | 25 s |
| **Total** | **601** | **4 min 37 s** |

- At 150 words per minute: 4 min 00 s. At 120 words per minute: 5 min 00 s.
- Slide 6 is longer than the 35 to 40 s target (47 s). It has nine numbers that the speaker must say. Slides 1 and 8 are shorter. The total stays below 5 minutes at 130 words per minute.
- No person spoke the notes against a clock. The time is a calculation.

## What I checked

1. **Render.** Chromium from Playwright (`~/.cache/ms-playwright/chromium-1255/chrome-linux64/chrome`), headless, window 1920x1080, one screenshot for each slide through the per-slide URL (`#1` to `#8`).
2. **Look.** I opened all 8 PNG files and looked at each one.
3. **Faults found in the first render, and the fix:**
   - Slide 3: the text in boxes 2 and 6 was clipped at the bottom. Fix: box height 300 px to 350 px. Checked again: no clipped text.
   - Slide 8: the empty video element covered the placeholder text with a grey rectangle. Fix: the video stays hidden until `demo.mp4` loads. Checked again: "Demo video (3 min)" is visible.
   - Slide 7: the columns were near the footer line. Fix: column height 600 px to 560 px.
4. **Second render.** All 8 slides rendered again after the fixes. No overflow, no clipped text, no overlap. The Chinese title renders with Noto Sans CJK.
5. **External resources.** The HTML file contains no `http` link, no web font and no script file. The only file reference is `demo.mp4`.
6. **Numbers.** I compared each number on the slides with the source files in the table above.
7. **Wording.** `ste-lint.py` (asd-ste100 skill) on `SPEAKER-NOTES.md`: 0 violations. On the slide text, the tool reports 6 long sentences. Each one is a row of labels or table cells without a full stop, not a sentence. The longest real sentence on a slide has 16 words.

## Not checked

- **The video.** No `demo.mp4` was available. I did not test playback. The placeholder goes away on the `loadedmetadata` event of the video element. This path is not tested with a real file.
- **Other browsers and a projector.** Only headless Chromium was used.
- **Print mode.** The print CSS is from the skill. I did not make a PDF.

## Defaults I chose (the owner was away)

- Fonts: system fonts only (`Noto Sans`, CJK fallbacks, then `sans-serif`). The frontend-slides skill asks for web fonts. The task forbids external resources, and the poster uses Noto Sans.
- No animation and no inline edit mode. The task asks for a calm deck. The edit mode of the skill adds code that the talk does not need.
- Colours from the poster: navy `#0B2545`, teal `#0F7C80`, plus the poster orange `#C8641E` for the "without guards" and "not measured" items.
- Slide 4 says "a personal isolated lab". The task text said "an own isolated lab", which is not correct English.
- Slide 6 shows short model labels in the table (GPT-4.1 mini, Haiku 5.5, Sonnet 5.6). The full model ids are in the four-model line.
- Slide 6 adds the guarded values 0/45, 0/49, 0/41 for the third row, from ABL row 3, so that each table cell has a value.
- Slide 6 adds one grey line about the status field and the product policy. The paper states both as limits.
- Slide 7 names Horizon and Windows/AD only, as on the poster. The notes say "in one advisory" (CISA AA22-320A on the poster).
- The notes do not say what the video shows beyond "instructor view, then student view". The owner makes the video.
- `render/` holds the 8 PNG files (about 1 MB) so that the Lead can look without a browser.
