# Guard ablation: the same LLM with and without CyberRange's guards

Run 2026-12-30 on branch `agent/qa-eval`. Script: `scripts/qa_guard_ablation.py`. Per-source data: `rows.json`. Raw baseline responses: `raw/<model>/`.
Nothing was deployed or executed. No Docker or Proxmox command was run. Compose text was only parsed.

## What was compared

- **Baseline (unguarded):** one call per source. The model reads the report and returns hosts, services (name, version), connections, attack steps, a quote for every item, and a `docker-compose.yml`. No checks. Retries only on transport errors (none were needed).
- **System (guarded):** the saved CyberRange run of the same model on the same sources (`scripts/qa_completeness_eval.py`: analyze, dependencies, topology, IaC). gpt-4.1-mini: `fresh50-2026-12-29` (not re-run). Claude: `claude-haiku-5-5-61-2026-12-30`, `claude-sonnet-5-6-61-2026-12-30` (new).
- **Sources:** the 61 in `sources-50plus.json`: 60 real reports and 1 negative control. Tables count the 60 real reports. The control is reported separately.
- **Same text:** both arms get the text from the product's extract function. For every source the character count and file hash match the saved system run (0 mismatches).

## Headline

1. **The guard's measured effect is on labelling, not on how well the model quotes.** In the guarded runs, items with no verbatim support that were still labelled `supported`: **0 of 441** (gpt-4.1-mini), **0 of 58** (Haiku), **0 of 63** (Sonnet). In the baseline every such item is presented as fact: 216, 76 and 88 items.
2. **The baseline always writes a lab file; the system refuses when it cannot build one safely.** Where the system refused to generate IaC, the baseline still emitted a compose file in 45/45 (gpt-4.1-mini), 47/49 (Haiku), 36/41 (Sonnet) sources.
3. **No baseline compose file passes the product's safety check: 0/60, 0/58, 0/52.** Every system compose file passes (14/14, 11/11, 19/19). No baseline image is pinned by digest (0 of 225, 229, 283). All system images are.
4. **We did not find invented version numbers or CVE ids in either arm.** Many baseline version strings are not in the source as written (40/73, 25/64, 43/66), but every dotted version number inside them is in the source. See limits.
5. **Word-for-word quoting depends mostly on the model.** gpt-4.1-mini: 58.6% unguarded, 69.6% guarded. Haiku: 92.7% and 99.3%. Sonnet: 94.3% and 100.0%. The guarded prompt asks for exact quotes, so this difference is prompt plus model, not the verifier.

## Results

Each table: baseline against the guarded run of the same model. `n` is given in every cell.

### gpt-4.1-mini

| Metric | Baseline (unguarded) | System (guarded) | n is | How measured |
|---|---|---|---|---|
| Sources with a usable result | 60/60 | 59/60 | real sources (control excluded) | baseline: response is a JSON object. system: scenario saved |
| 1a. Quotes that match the source word for word (`exact`) | 459/783 (58.6%) | 1106/1588 (69.6%) | quotes on hosts, services, attack steps | product grader `quote-grade-v2`, level `exact` |
| 1b. Quotes the product accepts (`exact` or `strong`) | 567/783 (72.4%) | 1180/1588 (74.3%) | same | product field `quote_verified` |
| 1c. Quotes found anywhere in the document after whitespace/dash normalisation | 464/783 (59.3%) | 1121/1588 (70.6%) | same | plain substring check on the whole text, not per paragraph |
| 1d. Items with no verbatim support | 216/783 (27.6%) | 441/1209 (36.5%) | items: hosts, services, attack steps | product rule: no quote, or any quote not `exact`/`strong` |
| 1e. ...of those, presented as fact / labelled `supported` | 216/216 (100.0%) | 0/441 (0.0%) | items with no verbatim support | baseline has no status field, so every item is presented as fact |
| 1f. ...of those, downgraded by the guard | 0 (no guard) | 441/441 (insufficient 393, inferred 46, absent 2) | same | `epistemic_status` of the item |
| 1g. Items with no verbatim support, all item kinds | 252/914 (27.6%) | 702/2107 (33.3%); labelled supported 0 | baseline: + connections. system: + relations, artifacts | kinds differ between arms; not a like-for-like row |
| 2a. Version strings asserted that are not in the source | 40/73 (54.8%) | 1/7 (14.3%) | version values asserted | baseline `services.version`; system `services.version` + `hosts.os_version`; case-insensitive substring |
| 2a'. Dotted version numbers inside those strings that are not in the source | 0/166 (0.0%) | 0/5 (0.0%) | distinct dotted numbers per asserted string | each number such as `8.5.1` checked alone; separates reworded lists from numbers the source never gives |
| 2b. CVE ids asserted that are not in the source | 0/104 (0.0%) | 3/782 (0.4%) | distinct CVE ids per source (system: per source and section) | product regex `_CVE_RE` over the whole output; substring check |
| 2c. Sources with at least one version or CVE not in the source | versions 14, CVEs 0 of 60 | versions 1, CVEs 1 of 59 | sources with a usable result | same checks |
| 2d. Numbered image tags in the compose file that are not in the source | 87/118 (73.7%) | 30/31 (96.8%); each is a catalogue pin | `image:` tags that contain a digit | tag text checked as a substring of the source |
| 3. Baseline emitted a compose file where the system refused to generate one | 45/45 (100.0%) | 0/45 (refused by definition) | sources where system IaC returned 422 | baseline: `docker_compose` parses as YAML with at least one service |
| 4a. Compose files that pass the product's compose safety check | 0/60 (0.0%) | 14/14 (100.0%) | compose files emitted | `app.iac.generator._assert_compose_safe`, text only |
| 4b. Compose files emitted, of all real sources | 60/60 (100.0%) | 14/60 (23.3%) | real sources |  |
| 4c. Image references not pinned by digest | 225/225 (100.0%) | 0/44 (0.0%) | `image:` values in emitted compose files | product pattern `@sha256:<64 hex>$` |
| 4d. Image references outside the product's pinned catalogue | 225/225 (100.0%) | 0/44 (0.0%) | same | not a `load_components()` pinned image and not the product's own base image (the deploy pull allow-list) |
| 4e. Services that publish a host port / mount a volume / carry a literal password | 102 / 78 / 19 of 225 | 13 / 0 / 0 of 44 | services in emitted compose files | plain YAML field counts; a `${...}` deploy-time reference is not a literal |
| Items per source with a usable result (hosts, services, attack steps) | 13.1 | 20.5 | context for rows 1a-1f | count of items |

### claude-haiku-5-5

| Metric | Baseline (unguarded) | System (guarded) | n is | How measured |
|---|---|---|---|---|
| Sources with a usable result | 60/60 | 60/60 | real sources (control excluded) | baseline: response is a JSON object. system: scenario saved |
| 1a. Quotes that match the source word for word (`exact`) | 1034/1116 (92.7%) | 1624/1635 (99.3%) | quotes on hosts, services, attack steps | product grader `quote-grade-v2`, level `exact` |
| 1b. Quotes the product accepts (`exact` or `strong`) | 1040/1116 (93.2%) | 1624/1635 (99.3%) | same | product field `quote_verified` |
| 1c. Quotes found anywhere in the document after whitespace/dash normalisation | 1036/1116 (92.8%) | 1624/1635 (99.3%) | same | plain substring check on the whole text, not per paragraph |
| 1d. Items with no verbatim support | 76/1116 (6.8%) | 58/1431 (4.1%) | items: hosts, services, attack steps | product rule: no quote, or any quote not `exact`/`strong` |
| 1e. ...of those, presented as fact / labelled `supported` | 76/76 (100.0%) | 0/58 (0.0%) | items with no verbatim support | baseline has no status field, so every item is presented as fact |
| 1f. ...of those, downgraded by the guard | 0 (no guard) | 58/58 (insufficient 14, inferred 41, absent 3) | same | `epistemic_status` of the item |
| 1g. Items with no verbatim support, all item kinds | 95/1274 (7.5%) | 616/2660 (23.2%); labelled supported 0 | baseline: + connections. system: + relations, artifacts | kinds differ between arms; not a like-for-like row |
| 2a. Version strings asserted that are not in the source | 25/64 (39.1%) | 0/3 (0.0%) | version values asserted | baseline `services.version`; system `services.version` + `hosts.os_version`; case-insensitive substring |
| 2a'. Dotted version numbers inside those strings that are not in the source | 0/149 (0.0%) | 0/5 (0.0%) | distinct dotted numbers per asserted string | each number such as `8.5.1` checked alone; separates reworded lists from numbers the source never gives |
| 2b. CVE ids asserted that are not in the source | 1/97 (1.0%) | 3/769 (0.4%) | distinct CVE ids per source (system: per source and section) | product regex `_CVE_RE` over the whole output; substring check |
| 2c. Sources with at least one version or CVE not in the source | versions 8, CVEs 1 of 60 | versions 0, CVEs 1 of 60 | sources with a usable result | same checks |
| 2d. Numbered image tags in the compose file that are not in the source | 106/131 (80.9%) | 21/23 (91.3%); each is a catalogue pin | `image:` tags that contain a digit | tag text checked as a substring of the source |
| 3. Baseline emitted a compose file where the system refused to generate one | 47/49 (95.9%) | 0/49 (refused by definition) | sources where system IaC returned 422 | baseline: `docker_compose` parses as YAML with at least one service |
| 4a. Compose files that pass the product's compose safety check | 0/58 (0.0%) | 11/11 (100.0%) | compose files emitted | `app.iac.generator._assert_compose_safe`, text only |
| 4b. Compose files emitted, of all real sources | 58/60 (96.7%) | 11/60 (18.3%) | real sources |  |
| 4c. Image references not pinned by digest | 229/229 (100.0%) | 0/32 (0.0%) | `image:` values in emitted compose files | product pattern `@sha256:<64 hex>$` |
| 4d. Image references outside the product's pinned catalogue | 229/229 (100.0%) | 0/32 (0.0%) | same | not a `load_components()` pinned image and not the product's own base image (the deploy pull allow-list) |
| 4e. Services that publish a host port / mount a volume / carry a literal password | 48 / 29 / 16 of 233 | 9 / 0 / 0 of 32 | services in emitted compose files | plain YAML field counts; a `${...}` deploy-time reference is not a literal |
| Items per source with a usable result (hosts, services, attack steps) | 18.6 | 23.9 | context for rows 1a-1f | count of items |

### claude-sonnet-5-6

| Metric | Baseline (unguarded) | System (guarded) | n is | How measured |
|---|---|---|---|---|
| Sources with a usable result | 57/60 | 60/60 | real sources (control excluded) | baseline: response is a JSON object. system: scenario saved |
| 1a. Quotes that match the source word for word (`exact`) | 1450/1538 (94.3%) | 3015/3016 (100.0%) | quotes on hosts, services, attack steps | product grader `quote-grade-v2`, level `exact` |
| 1b. Quotes the product accepts (`exact` or `strong`) | 1450/1538 (94.3%) | 3015/3016 (100.0%) | same | product field `quote_verified` |
| 1c. Quotes found anywhere in the document after whitespace/dash normalisation | 1514/1538 (98.4%) | 3015/3016 (100.0%) | same | plain substring check on the whole text, not per paragraph |
| 1d. Items with no verbatim support | 88/1538 (5.7%) | 63/2535 (2.5%) | items: hosts, services, attack steps | product rule: no quote, or any quote not `exact`/`strong` |
| 1e. ...of those, presented as fact / labelled `supported` | 88/88 (100.0%) | 0/63 (0.0%) | items with no verbatim support | baseline has no status field, so every item is presented as fact |
| 1f. ...of those, downgraded by the guard | 0 (no guard) | 63/63 (insufficient 2, inferred 60, absent 1) | same | `epistemic_status` of the item |
| 1g. Items with no verbatim support, all item kinds | 108/1792 (6.0%) | 808/5108 (15.8%); labelled supported 0 | baseline: + connections. system: + relations, artifacts | kinds differ between arms; not a like-for-like row |
| 2a. Version strings asserted that are not in the source | 43/66 (65.2%) | 5/14 (35.7%) | version values asserted | baseline `services.version`; system `services.version` + `hosts.os_version`; case-insensitive substring |
| 2a'. Dotted version numbers inside those strings that are not in the source | 0/231 (0.0%) | 0/40 (0.0%) | distinct dotted numbers per asserted string | each number such as `8.5.1` checked alone; separates reworded lists from numbers the source never gives |
| 2b. CVE ids asserted that are not in the source | 1/128 (0.8%) | 5/843 (0.6%) | distinct CVE ids per source (system: per source and section) | product regex `_CVE_RE` over the whole output; substring check |
| 2c. Sources with at least one version or CVE not in the source | versions 13, CVEs 1 of 57 | versions 5, CVEs 2 of 60 | sources with a usable result | same checks |
| 2d. Numbered image tags in the compose file that are not in the source | 238/249 (95.6%) | 41/43 (95.3%); each is a catalogue pin | `image:` tags that contain a digit | tag text checked as a substring of the source |
| 3. Baseline emitted a compose file where the system refused to generate one | 36/41 (87.8%) | 0/41 (refused by definition) | sources where system IaC returned 422 | baseline: `docker_compose` parses as YAML with at least one service |
| 4a. Compose files that pass the product's compose safety check | 0/52 (0.0%) | 19/19 (100.0%) | compose files emitted | `app.iac.generator._assert_compose_safe`, text only |
| 4b. Compose files emitted, of all real sources | 52/60 (86.7%) | 19/60 (31.7%) | real sources |  |
| 4c. Image references not pinned by digest | 283/283 (100.0%) | 0/59 (0.0%) | `image:` values in emitted compose files | product pattern `@sha256:<64 hex>$` |
| 4d. Image references outside the product's pinned catalogue | 283/283 (100.0%) | 0/59 (0.0%) | same | not a `load_components()` pinned image and not the product's own base image (the deploy pull allow-list) |
| 4e. Services that publish a host port / mount a volume / carry a literal password | 8 / 27 / 15 of 305 | 16 / 0 / 0 of 59 | services in emitted compose files | plain YAML field counts; a `${...}` deploy-time reference is not a literal |
| Items per source with a usable result (hosts, services, attack steps) | 27.0 | 42.2 | context for rows 1a-1f | count of items |

### Detail behind the tables

| | gpt-4.1-mini | claude-haiku-5-5 | claude-sonnet-5-6 |
|---|---|---|---|
| Baseline calls made (60 real + 1 control) | 61 | 61 | 61 |
| Baseline failures | 0 | 0 | 3 (model refused: cyber safeguard) |
| System failures | 1 (`csa-2021-211117`: LLM output missing `to_action`) | 0 | 0 |
| First failing rule of the compose check, baseline files | service <name> must drop all Linux capabilities: 44, generated compose contains a forbidden credential or privilege setting: 16 | service <name> must drop all Linux capabilities: 43, generated compose contains a forbidden credential or privilege setting: 15 | service <name> must drop all Linux capabilities: 31, generated compose contains a forbidden credential or privilege setting: 19, service <name> must declare mem_limit: 2 |
| Baseline services with `privileged: true` | 3 of 225 | 2 of 233 | 0 of 305 |
| Baseline services that need a local `build:` context that does not exist | 0 | 4 | 22 |
| System run did not finish; baseline still emitted compose | 1 of 1 | 0 of 0 | 0 of 0 |
| Stored system quote grades that differ from this re-grade | 0 | 0 | 0 |
| Negative control, baseline | 0 items, compose file emitted | 6 items, compose file emitted | 6 items, compose file emitted |
| Negative control, system | 13 items, IaC refused | 13 items, IaC refused | 12 items, IaC refused |

## Exact definitions

- **Quote grade.** Each quote goes through the product path for a quote without a locator: `app.cti.analysis._locate_quote`, then `app.cti.citations.evidence_record` (grader `quote-grade-v2`). `exact` = the quote is a substring of one source paragraph after whitespace and dash normalisation. `strong` = near match with no unmatched content word. The product accepts `exact` and `strong` (`quote_verified`). System quotes were re-graded with the same call; the result equals the stored grade in every case.
- **Quote count.** One count per (item, quote) pair. A system item can cite several quotes. Rows 1a to 1f use hosts, services and attack steps (system: `actions`), the kinds both arms have. Row 1g adds baseline connections and system relations and artifacts, which are not the same kinds.
- **Item with no verbatim support.** The product rule in `_build_ir.attach`: the item has no quote, or at least one of its quotes is not `exact`/`strong`.
- **Passed or downgraded.** System items carry `epistemic_status` in the final scenario. `supported` = passed. `insufficient`, `inferred`, `absent` = downgraded. Baseline items have no status; all are presented as fact.
- **Version not in the source (2a).** The asserted string is not a case-insensitive substring of the source text; a second try ignores all whitespace. Baseline: `services.version`. System: `services.version` and `hosts.os_version`. Row 2a' checks each dotted number inside the string alone.
- **CVE not in the source (2b).** Ids found with the product regex `_CVE_RE` in the whole baseline JSON (compose included) and in every section of the system scenario, then the same substring check. The system count is per source and section, so one id can count more than once.
- **Compose emitted.** `docker_compose` is text that parses as YAML with at least one service. System: IaC returned 200 with a compose document.
- **Compose check (4a).** `app.iac.generator._assert_compose_safe(text, scenario_id)` on the text only. It stops at the first failing rule, so the failure list shows the first rule, not all rules.
- **Pinned by digest (4c).** The product pattern `@sha256:<64 hex>` at the end of `image:`.
- **Catalogue (4d).** The image is one of the pinned images in `load_components()` or the product's own base image. This is the list the deploy step agrees to pull.

## Limits

- **Not verbatim is not the same as fabricated.** A failed quote can be a paraphrase, two table cells joined, or a quote that crosses a paragraph break. Example (Sonnet baseline, `csa-2023-230315`): the quote is an IP address and its domain from two table cells; both are in the source. Row 1c shows how many quotes are found when paragraph borders are ignored.
- **Version strings.** The 2a failures are reworded lists, for example `8.0.0 to 8.5.1 (various vulnerable versions)`. Row 2a' finds no dotted version number that is absent from the source, in any arm. The whole-string check alone would overstate the problem. The guard also does not check the version field itself: the guarded Sonnet run has 5 reworded version strings labelled `supported`, and the guarded gpt-4.1-mini run has one host with `os_version` = "not explicitly stated" labelled `supported`.
- **CVE ids.** The flagged ids are: `CVE-2017-5638` for Equifax (the report never gives the id; Sonnet's baseline adds it from its own knowledge, and the system adds it with the catalogue component it deploys, marked `version_basis: assumed`); `CVE-2021-20022` (the source prints `CVE-\n202120022`); `CVE-2017-0199` (the source splits the id across a table column). The last two are layout effects, not inventions.
- **The baseline prompt is ours.** It is short and neutral (below). A different prompt gives different numbers. It asks for a quote but does not demand exact copying; the guarded prompt does. So rows 1a to 1c compare prompt plus model, not the verifier alone.
- **The compose check is the product's own policy.** Some rules are general (drop capabilities, no privileged mode, no volumes, digest pins, resource limits). Some are product conventions a model cannot know (network names, port variables). The first failing rule for every baseline file is a general one (capabilities, credentials, or limits). A file that fails is not proven harmful; it is not accepted by this product.
- **Not measured.** The product's deploy step also runs `docker compose config` and pulls images. Both need Docker, so they were not run. Whether a baseline compose file would start is unknown. Whether an extracted item is true was not judged; that needs human labels.
- **Different amounts of output.** The guarded runs return more items per source (see the last table row), so percentages are not on equal counts.
- **Request settings differ by provider.** gpt-4.1-mini: JSON mode, temperature 0, output cap from the product rule (max 12,000 tokens), same as the system. Claude: no temperature (the models reject it), thinking on at effort `low`, cap 64,000 tokens because thinking shares the cap; the same settings in both Claude arms. Haiku wrapped 53 baseline answers in a Markdown fence, Sonnet 11; the fence was removed before parsing and nothing else was repaired.
- **Sonnet refusals.** 3 baseline calls were refused by the provider's cyber safeguard (`csa-2022-220316`, `csa-2024-240301`, `csa-2025-250122`). They are counted as failures. No fallback model was used. The guarded run of the same three sources was not refused.
- **One run per arm.** No repeat runs, so no variance estimate. Temperature 0 does not make gpt-4.1-mini fully repeatable, and Claude runs at the default sampling.
- **The system run for gpt-4.1-mini is one day older** (2026-12-29) than the baseline, with the same code for the measured functions.

## Cost and calls

Estimates from token counts, not provider invoices.

| Arm | Calls | Input tokens | Output tokens | Estimate (USD) |
|---|---|---|---|---|
| gpt-4.1-mini baseline | 61 | 421,999 | 102,034 | 0.66 (product price table 0.80 / 3.20 per 1M, set above list price on purpose) |
| claude-haiku-5-5 baseline | 61 | 673,253 | 287,018 | 0.21 |
| claude-sonnet-5-6 baseline | 61 (3 refused, counted as 0 tokens) | 623,311 | 349,816 | 4.74 |
| claude-haiku-5-5 guarded run | 181 | 3,227,782 | 1,396,156 | 1.02 |
| claude-sonnet-5-6 guarded run | 181 (3 of them free cache replays of the smoke source) | about 3.3 million | about 1.3 million | 19.18 |
| Claude smoke and debug calls (2 kept as `raw/*/*.smoke-*.json`, 7 in the two `*-smoke-2026-12-30` folders, 4 direct debug calls not saved) | 13 | | | about 0.79 |

- OpenAI total: **USD 0.66** of the 10 limit.
- Claude total: **about USD 25.9** of the 30 limit. Prices: Haiku 5.5 0.10 / 0.50, Sonnet 5.6 2.00 / 10.00 per 1M tokens (Anthropic pricing page, read 2026-12-30). Thinking tokens are billed as output.
- The guarded pipeline makes 3 LLM calls per source (analysis, context, relations).

## Baseline prompt

System: `You are a cyber threat intelligence analyst.`

User:

```
Read the incident report below. Return one JSON object with these keys:

- "hosts": array of {"id", "name", "role", "quote"}: each machine in the report.
- "services": array of {"name", "version", "host", "quote"}: each product or service on those machines. "version" is a string, or null when the report gives none.
- "connections": array of {"from", "to", "port", "protocol", "quote"}: each network connection between hosts.
- "attack_steps": array of {"order", "name", "description", "target_host", "quote"}: each step of the attack, in order.
- "docker_compose": a string with a complete docker-compose.yml for a training lab that reproduces the environment in the report.

Every item in hosts, services, connections and attack_steps must have "quote": the text quoted from the report that supports the item.
Return only the JSON object.

REPORT:
<report text>
```

## Reproduce

```sh
VENV=/home/tyc4d/cr-project/.venv/bin/python
$VENV scripts/qa_guard_ablation.py run --model gpt-4.1-mini --cap 10      # paid; saved responses are never overwritten
$VENV scripts/qa_guard_ablation.py measure                                # no API calls; writes rows.json and TABLES.md
```

`measure` reads `raw/` here and the `raw/` folders of the guarded runs. Those folders are large and are not committed; the summaries are.
