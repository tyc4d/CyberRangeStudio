# Speaker notes: CyberRange, 5-minute talk

Deck: `cyberrange-5min.html`. Eight slides, then the 3-minute demo video.
Pace: 130 words per minute. The word count and the time for each slide are in the table at the end.
Say the numbers slowly. Do not add a speed-up factor.

## Slide 1. Title

Good afternoon. My name is Yu-Chen Tsai, from NYCU Computer Science. My advisor is Professor Chun-Ying Huang.

My project changes threat reports into cyber ranges that you can test. A cyber range is an isolated lab where students attack real, vulnerable software.

## Slide 2. The problem

Security instructors teach with hands-on labs. But instructors build each lab by hand. They read the report, build the hosts and the networks, and test the lab.

A survey of 107 publications says that this work often takes weeks of effort per scenario.

A language model can write a lab in seconds. But an unguarded model fills each gap in the report with a guess. Then it presents the guess as a fact. Thus the instructor must check each line again.

## Slide 3. What the system does

CyberRange changes a threat report into an isolated lab that an instructor can review and test.

There are six steps. One: a public threat report. Two: the system extracts the attack steps, and each step has a quote from the report. Three: the system shows the gaps, and the instructor approves the plan. Four: the system writes the lab plan. Five: the system deploys the lab in isolation. Six: the system sends real, harmless probes and writes a fidelity report.

Step three is the human step.

## Slide 4. Use cases

There are two users.

The first user is the instructor. The instructor reads one real advisory and changes it into a class exercise.

The second user is the student. Each student gets a personal isolated lab. The student attacks the target and submits a flag.

Our worked example is the Equifax breach. The vulnerability is Apache Struts, S2-045. The probe worked in the lab, and the result links to one attack step.

## Slide 5. Results 1: time

The first result is time.

We measured the time from a report to a lab plan that an instructor can review. The median is 77.4 seconds. The longest run is 178 seconds. This is for 61 reports with one model.

The literature reports weeks of effort for each manual scenario.

There are limits. We did not measure instructor review, approval, or deployment. We did no manual timing. Thus we give no speed-up factor. We only say that the first draft takes minutes of machine time.

## Slide 6. Results 2: guard ablation

The time is useful only if the instructor can trust the plan. Thus we tested the same model without and with our guards, on 60 real reports and three models.

Without the guards, the model shows each unsupported item as fact: 216 of 216, 76 of 76, and 88 of 88. With the guards, the number is zero for all three models.

No unguarded lab file passes our safety check. All guarded lab files pass.

Where our system refuses, the unguarded model still writes a lab file in most cases.

The same guards run unchanged with four models. Two are Claude models.

## Slide 7. Limits and status

Now the limits.

First, the system refuses some cases. In one advisory, it cannot reproduce Horizon or Windows Active Directory. It says so.

Second, the data does not show everything. We found no invented version numbers or CVE ids, with or without the guards. And word-for-word quoting depends mostly on the model.

Third, two features are in progress. They are Windows Server 2019 targets and automatic flag planting. We have not yet verified them on the real platform.

## Slide 8. Demo

Now the demo. It is three minutes.

First you see the instructor view: the report, the approval, and the deploy. Then you see the student view: the personal lab, the attack, and the flag.

Remember one thing. Each claim has a source quote, and each guess has a label.

Thank you. Here is the video.

## Timing

Word counts are for the spoken text only, without headings. Time is words divided by 130 words per minute.

| Slide | Words | Time at 130 wpm |
|---|---|---|
| 1. Title | 42 | 19 s |
| 2. The problem | 81 | 37 s |
| 3. What the system does | 86 | 40 s |
| 4. Use cases | 72 | 33 s |
| 5. Results 1: time | 85 | 39 s |
| 6. Results 2: guard ablation | 102 | 47 s |
| 7. Limits and status | 78 | 36 s |
| 8. Demo | 55 | 25 s |
| **Total** | **601** | **4 min 37 s** |

At 150 words per minute the total is 4 min 00 s. At 120 words per minute the total is 5 min 00 s.
