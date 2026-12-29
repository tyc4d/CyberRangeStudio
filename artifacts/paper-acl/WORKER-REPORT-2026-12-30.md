# Worker report: paper + poster update (2026-12-30)

Branch `agent/daybreak-eval-and-docs`. Two commits, not pushed: `paper: ...` and `poster: ...`.

## Paper (`artifacts/paper-acl/`)

- New subsections in Results: 7.1 Guard ablation (booktabs table, 3 models, grouped pgfplots chart, all honest negatives from ABLATION.md), 7.2 Four-model comparison (table + chart, "how to read it" cautions, settings, limits; replaces the two-model Daybreak paragraph and chart), 7.3 Time to range (measured 77.4 s median / 178 s max / about 0.1 s non-LLM, literature figures, log-scale chart, explicit "no controlled manual timing, different scopes, no speed-up factor").
- Rewritten: abstract, introduction, contribution list (3 became 4), "Answer to the research question".
- Fixed statements the new data contradicts: "We did not implement an external single-shot baseline" (now describes the baseline), limitation "No external baseline" (replaced by "No controlled manual timing" and "baseline unscored against ground truth"), "Results use one model", model sentences in Method/Setup, cost paragraph ("hours of expert time" now cites the survey), old 59/61 and 52/61 denominators (now /60 real reports as in the sources).
- Kept: title, author block, all existing tables, Figures 1, 2, 6, 7.
- `references.bib`: +3 (garg2025survey, beuran2018cyris, lupinacci2025arcer). README reference count updated.
- **It was compiled**: a TeX toolchain exists on this host (`~/.local/bin/xelatex`, TinyTeX). xelatex + bibtex + 2x xelatex: no errors, no undefined references or citations, 14 pages. New figure pages were checked visually; two overfull figures were fixed. `main.pdf` and `main.bbl` are rebuilt and committed.
- `PAPER-UPDATE.md`: Markdown mirror of every new or rewritten passage, tables as Markdown tables, chart data as tables, plus the literature check table.

## Literature figures

Confirmed in the opened text and used:

1. Garg, Boualouache, Imeri, Roth, "A Survey of Cyber Range Training Exercise Scenario Description, Generation, and Execution", 2025. https://draayushgarg.github.io/files/A_Survey_of_Cyber_Range_Training_Exercise_Scenario_Description_Generation_and_Execution.pdf
   - "manual development is labor-intensive and not easily scalable, often taking weeks of effort per scenario"
   - "scenario generation latencies averaging over 48 hours for critical vulnerabilities [83]" and "can delay scenario builds by days [83]"
   - Caveats: venue NOT confirmed (author-hosted PDF dated 2025-09-20; I found no TechRxiv or arXiv listing, so it is cited as a manuscript, and I cannot say it is the TechRxiv survey you meant). The 48-hour figure is the survey citing Qian et al. 2025, which I did not open; the paper says "citing another study".
2. Beuran et al., "Cybersecurity Education and Training Support System: CyRIS", IEICE Trans. E101-D(3), 2018 (journal version of CyRIS). https://www.jstage.jst.go.jp/article/transinf/E101.D/3/E101.D_2017EDP7207/_pdf
   - total instantiation "under 14 minutes even for the maximum number of hosts" (Level 1, up to 600 VMs on 30 hosts); "about 22 minutes" for Level 2. Used as deployment from an already-written description, a different scope.
3. ARCeR, arXiv 2504.12143. https://arxiv.org/html/2504.12143v1
   - "time consuming and prone-to-error"; no duration. Used as wording only.

Dropped (text could not be opened, nothing used):

- Vykopal et al., FIE 2017: is.muni.cz serves a bot-check page (empty body), core.ac.uk 403.
- Yamin et al., Computers & Security 2020: ntnuopen redirects to a registry page, core.ac.uk 403, sciencedirect 403.
- Russo et al., NCA 2018: closed access.
- CyRIS SoICT 2016 original: JAIST repository timed out (the journal version above carries the timings).

Log-scale chart: added, because three literature figures were confirmed. The "weeks" bar is drawn at 1 week as the stated lower bound and labelled so; the caption says the bars cover different scopes. No "N times faster" appears anywhere.

Fetching: no WebFetch tool in this session, so pages were fetched with curl and read locally; one call to the built-in web-fetch helper was made for the two walled papers (it also failed).

## Poster (`artifacts/poster/a1-daybreak/`)

- Section 6 retitled "Results: Keyed Set, Time and Models": keyed cards kept (slightly smaller); the Conclusion box is replaced by two boxes: "77 s from report to a reviewable lab plan. Median of 61 reports, longest 178 s. By hand: weeks per scenario [13]." and "4 LLMs, one pipeline, same guards" with word-for-word quote rates (69.8%, 98.2%, 99.4%, 100% 4861/4863).
- Section 7 retitled "Scale Test and Guard Ablation": 228 scale set, outcome bar, three scale figures and the one-line cost kept; new table "Guard ablation: the same LLM without and with the guards" with the four headline rows and all denominators.
- Removed to make room: the Conclusion box, the "2.5x richer labs with Daybreak" line (superseded by the four-model box; also an N-times figure), and the orange "Checked by code only" note (section 5 already says the scale set is checked by code).
- Reference 13 (Garg et al.) added to the footer.
- Check: `sh render.sh` run twice; first render overflowed into the footer in both result blocks, second is clean. Looked at `poster-a1-preview.png` full page and at a 100 dpi crop of the results row: nothing overflows or overlaps the footer; 1 page, A1.

## Things for the Lead to decide

- Whether the Garg survey is acceptable as the main "weeks" source given its unconfirmed venue.
- Whether dropping the poster's Conclusion box is acceptable; it can come back only by removing something else.
- The paper's old corpus timing (35 s median, plan-only 228 run) is kept next to the new 77.4 s (61-source full path) with both scopes named.
