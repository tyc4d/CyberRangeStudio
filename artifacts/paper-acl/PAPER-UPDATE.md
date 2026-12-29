# Paper update 2026-12-30: new and rewritten passages

Mirror of `main.tex` for the online document. Every passage below is the final text. Numbers come only from `ABLATION.md` and `MODEL-COMPARISON.md` (qa-eval worktree, `ablation-unguarded-2026-12-30`) and the timing figures given with the task. Section numbers are those of the compiled PDF (14 pages).

**Where things changed**

- Abstract: rewritten.
- §1 Introduction, including the contribution list: rewritten (three contributions became four).
- §5 Method and §6 Experimental Setup: model sentences updated; the sentence "We did not implement an external single-shot baseline" is replaced by two new paragraphs (external baseline, timing).
- §7 Results: the paragraph "Model ablation — a cyber-tuned frontier model" and its two-model chart are removed. Three subsections are added after the epistemic-mix figure: 7.1 Guard ablation, 7.2 Four-model comparison, 7.3 Time to range.
- §8 Analysis: two sentences changed (cost, interpretability).
- §9 Conclusion: "Answer to the research question" rewritten; limitation "No external baseline" replaced by two items; "Narrow validation" updated.
- References: three added.
- Unchanged: title, author block, all earlier tables (1–4 and the member table, now Table 7) and Figures 1, 2, 6, 7.

---

## Abstract (rewritten)

Preparing a cyber-range scenario by hand is slow: the literature we could open describes manual scenario development as “often taking weeks of effort per scenario”. We present **CyberRange**, a pipeline that turns an unstructured Cyber Threat Intelligence (CTI) report into a reviewable lab plan — attack steps, dependencies, topology, and Infrastructure-as-Code — and we report objective numbers for what it changes. **Time:** over 61 sources the plan is ready in a median of **77.4 s** (maximum 178 s) with `gpt-4.1-mini`; all non-LLM stages together take about 0.1 s. Instructor review, approval, and deployment time were not measured, and we ran no controlled manual timing, so we state an order of magnitude, not a speed-up factor. **Faithfulness is the condition under which that time is saved.** In a guard ablation over 60 real reports and three models, the same model without our guards presents every item that has no verbatim support as fact (216/216, 76/76, 88/88); with the guards, none is labelled `supported` (0/441, 0/58, 0/63). No unguarded lab file passes the product's safety check (0/60, 0/58, 0/52) while every guarded one does (14/14, 11/11, 19/19), and the unguarded model still writes a lab file in 45/45, 47/49, and 36/41 of the cases where the system refuses. A four-model comparison (`gpt-4.1-mini`, `gpt-5.6-sol`, `claude-haiku-5-5`, `claude-sonnet-5-6`) shows the guards run unchanged across providers. We also state what the ablation does *not* show: we found no invented version numbers or CVE ids in either arm, and word-for-word quoting depends mostly on the model.

---

## 1 Introduction (rewritten, up to the paragraph "The rest of the paper...")

Hands-on cyber ranges are the standard way to teach offensive and defensive security: a student is given an isolated environment of vulnerable hosts and must exploit a weakness, pivot, and recover a marker (a “flag”). Building these environments is slow expert work — an instructor must read the report, choose a vulnerable service, stand up the hosts and networks, wire in the data the attack touches, and prove the result is both exploitable and safely contained. A recent survey of 107 publications describes manual scenario development as “labor-intensive and not easily scalable, often taking weeks of effort per scenario” (Garg et al., 2025). Because authoring is the bottleneck, course content drifts away from the live threat landscape that threat-intelligence teams publish daily.

A language model can remove most of that authoring time, but only if its output can be trusted. Reports describe an incident, not a runnable system: they rarely name the database behind a breached web app, the port it listens on, or the segmentation that should contain it. A model asked directly for a lab fills those gaps and presents the result as fact. An instructor who must then re-check every line against the report has saved little. So our research question is: **how much preparation time can a language-model pipeline save when it turns an unstructured CTI report into a reviewable, deployable lab plan — and what must the pipeline guarantee so that the saved time is real, that is, so that the instructor reviews only flagged items and never has to distrust the rest?**

We answer with measurements on real public reports (§7):

- **Time.** From report to a reviewable plan (analysis, dependencies, topology, and IaC) takes a median of 77.4 s and at most 178 s with `gpt-4.1-mini` over 61 sources; all non-LLM stages together take about 0.1 s. The literature reports weeks of effort per manual scenario. We did not time instructor review, approval, or deployment, and we did no controlled manual timing, so the comparison is an order of magnitude over different scopes (§7.3).
- **What the guards change.** Without the guards the same model presents every item with no verbatim support as fact (216/216, 76/76, 88/88 for three models); with them, 0/441, 0/58, and 0/63 are labelled `supported`. No unguarded lab file passes the product's safety check (0/60, 0/58, 0/52); every guarded one does (14/14, 11/11, 19/19) (§7.1).
- **Across models.** The same pipeline runs with four models from two providers; only the model changes (§7.2).

Our target users are **security instructors**, who want to turn an advisory they just read into a lab in minutes, and **students**, who attack the result. CyberRange serves both by making every element of a generated scenario carry its epistemic provenance, so an instructor can see at a glance which parts are grounded in the report and which are lab scaffolding.

This paper makes four contributions:

- **Measured time to a reviewable plan, with its limits stated.** We report the wall time of the pipeline on 61 sources and set it against the preparation times the literature reports, without claiming a speed-up factor (§7.3).
- **A guard ablation against a single-shot baseline.** The same three models, on the same text, with and without the guards: labelling of unsupported items, lab-file safety, refusal, and image pinning, together with the negative findings (§7.1).
- **A pipeline that separates faithful extraction from guarded lab completion.** Extraction emits a source-faithful intermediate representation (IR) in which every claim carries a verbatim quote; the program — not the model — re-verifies each quote and *deterministically* settles its epistemic status to `supported`, `inferred`, `absent`, or `insufficient` (§5). A composition pass then adds the infrastructure a runnable lab implies, tagged `composed`, a tier the IR schema deliberately excludes, and only downstream of an evidence-backed target.
- **Hardened deployment with real validation, and a four-model comparison.** The plan is rendered to hardened Docker/Proxmox IaC (capabilities dropped, internal-only networks, a single publishing gateway) and the running lab is probed with real, harmless exploits that raise a reproduction verdict only on a genuine action-specific attack. The same pipeline is evaluated with four models from two providers (§7.2).

---

## 5 Method (one sentence changed)

**Model input and output.** For extraction, the model (`gpt-4.1-mini` in the main study, single-pass, three calls per report; §7.2 swaps in three other models) receives the report's citable `SourceUnit`s … (rest unchanged)

## 6 Experimental Setup (changed and new paragraphs)

**Model and determinism.** In the main study extraction uses `gpt-4.1-mini` in a single pass — three LLM calls per report — at temperature 0. The model comparison (§7.2) runs the same pipeline with `gpt-5.6-sol`, `claude-haiku-5-5`, and `claude-sonnet-5-6`; their request settings are listed there. The only learned component is the extraction prompt; nothing is fine-tuned, and every later stage is deterministic code.

In "Baselines / controlled variable", the last sentence is deleted and these two paragraphs follow:

**External baseline: the same model without the guards.** We also run a single-shot baseline (§7.1). It makes one call per source: the model reads the report and returns hosts, services (name, version), connections, attack steps, a quote for every item, and a `docker-compose.yml`. Nothing is checked, and retries happen only on transport errors (none were needed). Both arms get the same text from the product's extract function; for every source the character count and file hash match the saved system run (0 mismatches). The sources are 61: 60 real reports and 1 negative control. Tables count the 60 real reports. The baseline prompt is ours, short and neutral: it asks for a quote but does not demand exact copying, and the guarded prompt does. Nothing was deployed or executed in the ablation; compose text was only parsed.

**Timing.** Time to a reviewable plan is the wall time of the same runs, from the report to the generated plan (analysis, dependencies, topology, and IaC), with 3 sources in parallel. Instructor review, approval, and deployment time were not measured.

---

## 7 Results (new subsections)

### Guard ablation

We ran the same model with and without CyberRange's guards on the same 60 real reports, for three models (Table 5, Figure 3). The guarded arm is the saved CyberRange run of that model on the same sources; the unguarded arm is the single-shot baseline of §6.


**Table 5. Guard ablation** — the same model on the same 60 real reports, without (single-shot baseline) and with CyberRange's guards. The denominator is given in every cell. Items are hosts, services, and attack steps. In the last row the guarded count is per source and section, so one id can count more than once.

| Metric | gpt-4.1-mini unguarded | gpt-4.1-mini guarded | claude-haiku-5-5 unguarded | claude-haiku-5-5 guarded | claude-sonnet-5-6 unguarded | claude-sonnet-5-6 guarded |
|---|---|---|---|---|---|---|
| Sources with a usable result | 60/60 | 59/60 | 60/60 | 60/60 | 57/60 | 60/60 |
| Items with no verbatim support | 216/783 | 441/1209 | 76/1116 | 58/1431 | 88/1538 | 63/2535 |
| …of those, presented as fact / labelled `supported` | **216/216** | **0/441** | **76/76** | **0/58** | **88/88** | **0/63** |
| Lab files that pass the product's safety check | **0/60** | **14/14** | **0/58** | **11/11** | **0/52** | **19/19** |
| Lab file written where the system refused | 45/45 | 0/45 | 47/49 | 0/49 | 36/41 | 0/41 |
| Image references pinned by digest | 0/225 | 44/44 | 0/229 | 32/32 | 0/283 | 59/59 |
| Quotes that match the source word for word | 459/783 | 1106/1588 | 1034/1116 | 1624/1635 | 1450/1538 | 3015/3016 |
| Version strings not in the source as written | 40/73 | 1/7 | 25/64 | 0/3 | 43/66 | 5/14 |
| …dotted version numbers inside them not in the source | 0/166 | 0/5 | 0/149 | 0/5 | 0/231 | 0/40 |
| CVE ids asserted that are not in the source | 0/104 | 3/782 | 1/97 | 3/769 | 1/128 | 5/843 |



**Figure 3 (grouped bar chart, share of cases in %).** Caption: Guard ablation as shares; the counts behind each bar are in Table 5. Presented as fact: unguarded 216/216, 76/76, 88/88 against guarded 0/441, 0/58, 0/63. Passing the safety check: 0/60, 0/58, 0/52 against 14/14, 11/11, 19/19. Lab file written where the system refused: 45/45, 47/49, 36/41. Pinned by digest: 0 of 225, 229, 283 against all of 44, 32, 59.

| Chart group | unguarded gpt-4.1-mini | unguarded claude-haiku-5-5 | unguarded claude-sonnet-5-6 | guarded (all three models) |
|---|---|---|---|---|
| Unsupported items presented as fact | 100% | 100% | 100% | 0% |
| Lab files passing the safety check | 0% | 0% | 0% | 100% |
| Lab file written where the system refused | 100% | 95.9% | 87.8% | 0% |
| Images pinned by digest | 0% | 0% | 0% | 100% |


**The guard's measured effect is on labelling, not on how well the model quotes.** In the guarded runs, items with no verbatim support that were still labelled `supported` number 0 of 441 (`gpt-4.1-mini`), 0 of 58 (Haiku), and 0 of 63 (Sonnet); the guard downgraded all of them (to `insufficient`, `inferred`, or `absent`). In the baseline every such item is presented as fact: 216, 76, and 88 items.

**The baseline always writes a lab file; the system refuses when it cannot build one safely.** Where the system refused to generate IaC, the baseline still emitted a compose file in 45/45 (`gpt-4.1-mini`), 47/49 (Haiku), and 36/41 (Sonnet) sources.

**No baseline compose file passes the product's safety check: 0/60, 0/58, 0/52.** Every system compose file passes (14/14, 11/11, 19/19). No baseline image is pinned by digest (0 of 225, 229, 283); all system images are (44, 32, 59). The first failing rule for every baseline file is a general one: dropping all Linux capabilities, a forbidden credential or privilege setting, or a missing memory limit.

**What the ablation does not show.** We state the negative findings as plainly as the positive ones.

- **We did not find invented version numbers or CVE ids in either arm.** Many baseline version strings are not in the source as written (40/73, 25/64, 43/66), but these are reworded lists, and every dotted version number inside them is in the source (0/166, 0/149, 0/231 absent). The flagged CVE ids are `CVE-2017-5638` for Equifax (the report never gives the id; Sonnet's baseline adds it from its own knowledge, and the system adds it with the catalogue component it deploys, marked as assumed) and two ids that the source prints split across a line or a table column, which are layout effects, not inventions.
- **Word-for-word quoting depends mostly on the model.** `gpt-4.1-mini`: 58.6% unguarded, 69.6% guarded. Haiku: 92.7% and 99.3%. Sonnet: 94.3% and 100.0%. The guarded prompt asks for exact quotes, so this difference is prompt plus model, not the verifier.
- **“Presented as fact” follows from having no guard.** The baseline has no status field, so every baseline item is presented as fact by definition. The 100% is a property of an unguarded output format, not a measured error rate of the model.
- **The compose check is the product's own policy.** Some rules are general (drop capabilities, no privileged mode, no volumes, digest pins, resource limits); some are product conventions a model cannot know (network names, port variables). A file that fails is not proven harmful; it is not accepted by this product. Whether a baseline compose file would start is unknown, because nothing was run.
- **Not verbatim is not the same as fabricated.** A failed quote can be a paraphrase, two table cells joined, or a quote that crosses a paragraph break. Whether an extracted item is true was not judged; that needs human labels.
- **The guard does not check the version field itself.** The guarded Sonnet run has 5 reworded version strings labelled `supported`, and the guarded `gpt-4.1-mini` run has one host whose `os_version` is “not explicitly stated” labelled `supported`.
- **Other limits.** The baseline prompt is ours, and a different prompt gives different numbers. The guarded runs return more items per source (20.5 against 13.1, 23.9 against 18.6, 42.2 against 27.0), so percentages are not on equal counts. There is one run per arm, so no variance estimate. Three unguarded Sonnet calls were refused by the provider's cyber safeguard and are counted as failures; the guarded run of the same three sources was not refused. On the negative control, both arms returned items for some models; the baseline emitted a compose file for all three models and the system refused IaC for all three.

### Four-model comparison

To see whether the results are bound to one extractor, we ran the same guarded pipeline on the same 61 sources with four models; only the model differs (Table 6, Figure 4). The 60 real reports are counted and the control is excluded.


**Table 6. Four-model comparison** — the same guarded pipeline on the same 60 real reports; only the model differs. Quotes cover hosts, services, actions, relations, and artifacts.

| Model | Completed | Avg victim hosts | Avg attack points | More than 1 attack point | Deployable | Quotes word for word | Quotes accepted | Median analysis time | Cost (estimate) |
|---|---|---|---|---|---|---|---|---|---|
| gpt-4.1-mini | 59/60 | 3.15 | 2.78 | 42/59 (71.2%) | 14/59 (23.7%) | 1751/2508 (69.8%) | 1872/2508 (74.6%) | 77.4 s | not recorded |
| gpt-5.6-sol | 52/60 | 7.81 | 6.62 | 50/52 (96.2%) | 11/52 (21.2%) | 3247/3306 (98.2%) | 3248/3306 (98.2%) | 72.55 s | USD 45.44, 163 calls |
| claude-haiku-5-5 | 60/60 | 3.6 | 3.37 | 48/60 (80.0%) | 11/60 (18.3%) | 2295/2308 (99.4%) | 2295/2308 (99.4%) | 81.2 s | USD 1.02, 181 calls |
| claude-sonnet-5-6 | 60/60 | 6.55 | 5.75 | 55/60 (91.7%) | 19/60 (31.7%) | 4861/4863 (100.0%) | 4861/4863 (100.0%) | 110.9 s | USD 19.18, 181 calls |



**Figure 4 (grouped bar chart; replaces the old two-model chart).** Caption: Four-model comparison: the same pipeline, with only the model changed. The legend gives the scenarios each model completed, of 60 real reports. More hosts and attack points are not proven better; nobody checked the extra hosts against the reports.

| Series (completed) | Avg victim hosts | Avg attack points |
|---|---|---|
| gpt-4.1-mini (59/60) | 3.15 | 2.78 |
| gpt-5.6-sol (52/60) | 7.81 | 6.62 |
| claude-haiku-5-5 (60/60) | 3.6 | 3.37 |
| claude-sonnet-5-6 (60/60) | 6.55 | 5.75 |


**How to read it.**

- **Completed:** the scenario was saved. `gpt-4.1-mini` lost 1 source (malformed LLM output). `gpt-5.6-sol` lost 8: 5 were refused by the USD 45 spend guard and 3 answers were cut off at the output cap, so its figures are over 52 sources, not 60.
- **Victim hosts and attack points:** more is not proven better; nobody checked the extra hosts against the reports. We report this as richness, not fidelity.
- **Deployable:** IaC was generated. This depends on the component catalogue more than on the model.
- **Quotes:** all quotes on hosts, services, actions, relations, and artifacts, graded with the product grader. “Word for word” is the grade `exact`; “accepted” is `exact` or `strong`.
- **Median analysis time:** wall time of the analyze call (3 LLM calls), with 3 sources in parallel. One Sonnet source came from the response cache after the smoke test.
- **Cost:** the pipeline's own ledger estimate, not a provider invoice. It was not recorded for the `gpt-4.1-mini` run. Sonnet's smoke test adds USD 0.43.

**Settings.** `gpt-4.1-mini`: temperature 0, JSON mode, output cap up to 12,000 tokens. `gpt-5.6-sol`: reasoning effort low, output cap 16,000 tokens. `claude-haiku-5-5` and `claude-sonnet-5-6`: effort low, thinking on, `max_tokens` up to 64,000, no temperature. Running Claude needed an Anthropic path in the LLM client; at the default effort Haiku used all 32,000 tokens on thinking and returned cut-off JSON on a long report, and effort low with a 64,000-token cap fixed it (61 of 61 analyses returned valid JSON for both Claude models). The provider's cyber safeguard refused 3 of 61 unguarded Sonnet calls and 0 of the guarded Sonnet calls; Haiku had no refusals. No prompt or schema changed between models.

**Limits.** There is one run per model. Request settings differ by provider, so this is a comparison of working configurations, not of models alone.

### Time to range

**What we measured.** On the same runs, the time from a report to a reviewable plan — analysis, dependencies, topology, and IaC — has a median of **77.4 s** and a maximum of **178 s** for `gpt-4.1-mini` over 61 sources. All non-LLM stages together take about 0.1 s, so the time is the model's. The median analysis times of the other three models are 72.55 s, 81.2 s, and 110.9 s (Table 6). Instructor review, approval, and deployment time were *not* measured.

**What the literature reports.** We opened each source and cite only what its text confirms.

- **Manual scenario development.** A 2025 survey of 107 publications on cyber-range scenario description, generation, and execution states that “manual development is labor-intensive and not easily scalable, often taking weeks of effort per scenario” (Garg et al., 2025). This is the survey's summary, not a measurement.
- **From threat intelligence to a scenario.** The same survey reports, citing another study, “scenario generation latencies averaging over 48 hours for critical vulnerabilities” and says that resolving semantic discrepancies in CTI reports by hand “can delay scenario builds by days” (Garg et al., 2025).
- **Deployment from a description that is already written.** CyRIS instantiates a range from a hand-authored description; its authors measure a total instantiation time under 14 minutes for a basic scenario (up to 600 VMs on 30 hosts) and about 22 minutes for a two-VM scenario (Beuran et al., 2018). This excludes the time to author the description.
- **Without a figure.** ARCeR describes the manual writing of range description files as “time consuming and prone-to-error” and gives no duration (Lupinacci et al., 2025).


**Figure 5 (horizontal bar chart, log-scale time axis).** Caption: Time to a reviewable plan (ours, measured, blue) beside preparation times reported in the literature (grey), on a log scale. The bars cover *different scopes*: ours stops at a plan ready for review and excludes review, approval, and deployment; the survey figures are reported summaries of manual work, shown at their stated lower bounds; the CyRIS figure is deployment from a description already written by hand. No controlled manual timing was done.

| Bar | Value plotted | Source |
|---|---|---|
| Ours, median | 77.4 s | measured, gpt-4.1-mini, 61 sources |
| Ours, maximum | 178 s | measured, same runs |
| CyRIS instantiation (deploy only) | 22 min (reported: under 14 min and about 22 min) | Beuran et al., 2018 |
| CTI to scenario, survey | more than 48 h | Garg et al., 2025 |
| Manual scenario, survey | "weeks"; drawn at 1 week as the lower bound | Garg et al., 2025 |


**How far the comparison goes.** The literature gives ranges and summaries, not a measured manual baseline. We did no controlled manual timing: no instructor built the same scenarios by hand under a clock. The two measures also cover different scopes — ours ends at a plan that is ready for review, while the reported manual effort includes design decisions, building, and testing. What the numbers support is an order of magnitude: the drafting step that the literature places at days to weeks of expert effort takes one to three minutes of machine time here (Figure 5). We therefore do not state a speed-up factor. The saved time is real only if the instructor can trust the plan without re-deriving it from the report, which is what the guard ablation measures (§7.1): unsupported items are flagged for review instead of presented as fact, and a lab file is refused when it cannot be built safely.

---

## 8 Analysis (changed sentences)

**Cost.** The sentences after "the 100-report plan+discovery run was $3.27." now read:

Median wall-clock in that plan-only corpus run was 35 s per report (p90 75 s); on the 61-source run through the full product path, report to reviewable plan took a median of 77.4 s (§7.3). Against the weeks of effort the literature reports for a hand-authored scenario (Garg et al., 2025), the marginal cost of a first-draft scenario is small, which is the practical case for the system: an instructor screens many advisories cheaply and invests human effort only in the few that produce a promising lab. The other models cost more per run (Table 6).

**Interpretability.** The end of the paragraph now reads:

A generator that emits a compose file directly offers no such handle: a reviewer cannot tell an extracted fact from an invented one. The guard ablation measures this: the single-shot baseline has no status field, so all 216, 76, and 88 items with no verbatim support reach the reviewer as fact, while the guarded runs label none of theirs `supported` (§7.1). Here the distinction is a machine-checkable property of the data model.

---

## 9 Conclusion and Limitations (rewritten parts)

**Answer to the research question.** *Time.* A language-model pipeline turns an unstructured CTI report into a reviewable lab plan in a median of 77.4 s (maximum 178 s, `gpt-4.1-mini`, 61 sources), with about 0.1 s spent outside the model. The literature we could open reports weeks of effort per manual scenario and more than 48 hours from threat intelligence to a scenario. The measures cover different scopes and we did no controlled manual timing, so we claim an order of magnitude and no speed-up factor; instructor review, approval, and deployment time were not measured.

*The condition.* The time is saved only because the plan can be reviewed instead of re-derived. With the guards, no item without verbatim support is labelled `supported` (0/441, 0/58, 0/63), every generated lab file passes the safety check (14/14, 11/11, 19/19), and every image is pinned by digest. Without them, the same models present all such items as fact (216/216, 76/76, 88/88), produce no lab file that passes (0/60, 0/58, 0/52), and still write a lab file in 45/45, 47/49, and 36/41 of the cases where the system refuses. The guards run unchanged with four models from two providers. Over 228 real advisories the extraction keeps 61.4% of quotes verbatim and 98.9% of ATT&CK ids valid, and — by construction — never lets a `composed` scaffolding element into the extracted threat record; one scenario was exploited end-to-end on an isolated host.

*What the data does not show.* We found no invented version numbers or CVE ids in either arm, so the guards' measured value is in labelling, refusal, and lab-file safety, not in stopping fabricated identifiers. Word-for-word quoting depends mostly on the model. The *cost* of faithfulness is deployability breadth: refusing to invent means the system declines roughly 86% of a fraud- and policy-heavy corpus, generates IaC for 18.3% to 31.7% of the 60 real reports depending on the model, and sometimes falls back to a substitute image rather than the exact named product. We regard that trade as correct for a security-training artifact.

**Limitations.** The item "No external baseline" is replaced by:

- **No controlled manual timing.** Time to a reviewable plan is measured; the manual side comes from the literature, which gives ranges and summaries. Instructor review, approval, and deployment time were not measured. A timed study with instructors on the same reports is future work.
- **The external baseline is unscored against ground truth.** The single-shot baseline (§7.1) is compared on labelling, refusal, and lab-file safety. Whether an extracted item is true was not judged, and no baseline lab file was started. A precision/recall comparison on the 17 keyed fixtures is future work. The baseline prompt is ours; there is one run per arm.

The item "Narrow validation" now reads:

- **Narrow validation.** The corpus-scale results use one model (`gpt-4.1-mini`); the four-model comparison covers 60 reports with one run per model and provider-specific settings. There is a single end-to-end live exploit; broader live validation across scenarios is needed.

---

## References added

- Aayush Garg, Abdelwahab Boualouache, Adnan Imeri, Uwe Roth. 2025. A Survey of Cyber Range Training Exercise Scenario Description, Generation, and Execution. Manuscript. https://draayushgarg.github.io/files/A_Survey_of_Cyber_Range_Training_Exercise_Scenario_Description_Generation_and_Execution.pdf
- Razvan Beuran, Cuong Pham, Dat Tang, Ken-ichi Chinen, Yasuo Tan, Yoichi Shinoda. 2018. Cybersecurity Education and Training Support System: CyRIS. IEICE Transactions on Information and Systems E101-D(3):740–749. doi:10.1587/transinf.2017EDP7207
- Matteo Lupinacci, Francesco Blefari, Francesco Romeo, Francesco Aurelio Pironti, Angelo Furfaro. 2025. ARCeR: an Agentic RAG for the Automated Definition of Cyber Ranges. arXiv:2504.12143.

## Literature check (what was confirmed in the source text)

| Source | Opened at | Confirmed wording | Used |
|---|---|---|---|
| Garg et al. 2025 survey | https://draayushgarg.github.io/files/A_Survey_of_Cyber_Range_Training_Exercise_Scenario_Description_Generation_and_Execution.pdf | "manual development is labor-intensive and not easily scalable, often taking weeks of effort per scenario"; "scenario generation latencies averaging over 48 hours for critical vulnerabilities [83]"; "can delay scenario builds by days [83]" | yes. Venue not confirmed (author-hosted PDF dated 2025-09-20; no TechRxiv or arXiv listing found), cited as a manuscript. The 48-hour figure is the survey citing Qian et al. 2025, which was not opened. |
| CyRIS, journal version (Beuran et al. 2018) | https://www.jstage.jst.go.jp/article/transinf/E101.D/3/E101.D_2017EDP7207/_pdf | "it is under 14 minutes even for the maximum number of hosts" (Level 1, up to 600 VMs on 30 hosts); "The total instantiation time for Level 2 is of about 22 minutes" | yes, as deployment from a ready description |
| ARCeR (arXiv 2504.12143) | https://arxiv.org/html/2504.12143v1 | "an activity which is both time consuming and prone-to-error"; no duration | yes, wording only |
| CyRIS, SoICT 2016 paper | JAIST repository timed out | not read | no (the journal version is cited for the timings) |
| Vykopal et al., FIE 2017 | is.muni.cz (bot wall, empty body), core.ac.uk (403) | not readable | dropped |
| Yamin et al., Computers & Security 2020 | ntnuopen (redirects to a registry page), core.ac.uk (403), sciencedirect (403) | not readable | dropped |
| Russo et al., NCA 2018 | closed access; only the abstract page was reachable | not readable | dropped |
