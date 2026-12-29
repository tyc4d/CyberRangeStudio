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

### Guarded pipeline by model

| Model | Completed | Avg victim hosts | Avg attack points | More than 1 attack point | Deployable | Quotes word for word | Quotes accepted | Median analysis time | Cost (estimate) |
|---|---|---|---|---|---|---|---|---|---|
| gpt-4.1-mini | 59/60 | 3.15 | 2.78 | 42/59 (71.2%) | 14/59 (23.7%) | 1751/2508 (69.8%) | 1872/2508 (74.6%) | 77.4 s | not recorded |
| gpt-5.6-sol | 52/60 | 7.81 | 6.62 | 50/52 (96.2%) | 11/52 (21.2%) | 3247/3306 (98.2%) | 3248/3306 (98.2%) | 72.55 s | USD 45.44, 163 calls |
| claude-haiku-5-5 | 60/60 | 3.6 | 3.37 | 48/60 (80.0%) | 11/60 (18.3%) | 2295/2308 (99.4%) | 2295/2308 (99.4%) | 81.2 s | USD 1.02, 181 calls |
| claude-sonnet-5-6 | 60/60 | 6.55 | 5.75 | 55/60 (91.7%) | 19/60 (31.7%) | 4861/4863 (100.0%) | 4861/4863 (100.0%) | 110.9 s | USD 19.18, 181 calls |
