# README usability test

## Five-person session plan

Recruit five backend engineers or SREs who have never used this skill. Ask each to bring a small repository they may analyze and an already authenticated supported coding agent. Use separate fresh checkouts of the same candidate, an empty agent configuration and Python 3.9+ for each session. Keep authentication separate from config. Use the local candidate tagged `usability-20261130-rc1`. Record `git rev-parse HEAD`, OS, Python and agent versions. The owner authorizes invitations and distribution of the candidate. Set aside 20 minutes per person. Run sessions individually with the same README.

**Participant task A.** “You are reviewing a service before traffic grows tenfold. Use the README to reproduce its worked example. Tell me when you think it worked and show me how you know.” Then ask, “What evidence would change the recommendation, and why?”

**Participant task B.** “Use the README to get a first useful card on your repository. Show the recommendation you would take to a teammate and the evidence you would check next.”

**Moderator scoring**

- Start A when the README is revealed with a shell in the clean checkout. Stop when the participant identifies the synchronous decision and the successful checks for both cards. Record elapsed time to that point. Ask the evidence question before giving feedback. Accept a mean worker time above 1.4 ms followed by dispatch queueing with CPU and database headroom, or evidence of additional concurrent callers and real checkout waits that would reopen the pool decision. Ask why the evidence matters. Do not require the printed wording.
- Start B with the separate repo available and the agent signed in but the skill uninstalled. Include installation, navigation, clarifying questions and repairs. Stop when a checked card gives a source-grounded decision and an actionable measurement. A justified `measure first` qualifies. Record a timeout or blocker if the endpoint is never reached. Keep A and B times separate.
- Remain silent during each attempt. If asked for help, record the exact point and any hint, then mark the unaided outcome accordingly. Log each command or prompt that needed repair, the error, where the reader looked and what they tried next. Exclude recording or setup delays outside the clocks. Accept redacted notes in place of private code or metrics.
- **Target:** at least four of the same five engineers complete A unaided within five minutes **and** explain evidence that would change the recommendation. Report the numerator over all five; record timeouts and assisted attempts. Report B times and outcomes separately.

### Participant observations

No external sessions are recorded. Add one anonymous row per real session, in session order. Keep the author pilot and agent replays below outside this table.

| ID | Commit, OS, Python, agent | A elapsed / both checks / unaided | Evidence explanation, in their words | B time to first useful own-repo card or elapsed at stop and blocker | First card and next measurement | Friction, repairs and hints in order |
|---|---|---|---|---|---|---|

After stopping the B clock, ask “Which decision, if any, would you challenge? What have you seen in this service that makes you say that?” Record the original advice and the engineer’s evidence separately. Include its source, observation window and units when relevant. A hypothesis can remain open. A participant who agrees with the card still counts in the timing results.

| Same ID | Redacted original advice | Challenged decision or none | Evidence behind the challenge | Redacted card actually shared with a teammate? | Basis and time of sharing observation |
|---|---|---|---|---|---|

Ask “Have you already shared a redacted version with a teammate?” Record **yes** for an observed send or an explicit report of a completed send, noting which. Record **no** for an explicit no, and **unknown** if unanswered. An intention to send later stays unknown unless they confirm what happened. Sharing is voluntary. Keep private code, internal links and teammate identities out of the record. Permission to quote a redacted case publicly is a separate decision.

### First reproducible disagreement

Work in session order. Keep unresolved challenges in the log. For the first one that can be reproduced, retain the original checked card, source revision and inputs. Reduce the service to a redacted fixture that still produces the disputed advice on the candidate. Record what the engineer knew and the smallest evidence change that distinguishes the two cases. Run both versions through the normal calculator, renderer and checker.

Encode the operator-visible difference in a regression, including the original case as a control. For a skill defect, show the new assertion failing on the candidate and passing after the fix. If the original advice was conditional and already responds correctly to the new input, capture that transition as a passing regression and describe the change in evidence. Link the regression, both checked decisions and the evidence to the session ID. An unresolved challenge cannot supply the follow-up post.

**Next edit.** Group observations by the specific step where progress stopped. Choose the first obstacle a second independent participant encounters, using session order to break ties. Change that instruction, retain the before/after text and test the change with a fresh reader. Five-person results and the friction-driven edit are pending. The author-run pilot below does not count toward the target.

## Release verification · author only

The local tag `usability-20261130-rc1` identifies the candidate for all five sessions. Run `git rev-parse 'usability-20261130-rc1^{commit}'` to compare a checkout with the tested revision. The annotated tag records the final verification results.

The author check used Python 3.12.1, a fresh clone and an initially empty agent home. Git mapped the README clone URL to the local candidate for this unpublished test. The check compared both rendered cards with the README verbatim, exercised the worker-threshold replay and all three installer targets, and reran the documented checker on both saved cards using their recorded start times. It also ran the three README test suites. These checks exercise the checkout and file outputs. They provide no participant timing, sharing or comprehension data.

Two repairs came from release preparation. The README recheck now selects card mode explicitly. A test in a temporary macOS home also exposed an inconsistent path comparison in the evaluation harness: the agent’s own config directory was counted as an outside-workspace probe. The corrected comparison recognizes both temporary path spellings and keeps a similarly named sibling directory outside the agent home.

## Author-run pilot · November 29, 2026

The corrected candidate included uncommitted files. For the pilot we committed the candidate in a disposable local clone, cloned that commit into a new directory, and checked that `git status --porcelain` was empty. The initial Git tree was `45d0eb89a03f07e212d5e63e8da706c21196157a`. This exercised the candidate's files locally. Public clone access and network download time were outside the test.

| Task | Clock | Observed endpoint |
|---|---:|---|
| A. Reproduce the original README's demo command | 0.27 s | Both `checks: pass (0 failures)` lines printed. Sync card said `measure first`; threaded card changed `pool_size` from 10 to 25. |
| B. First useful card on Traefik whoami | 69.65 s | From installer start to Codex returning a checked `measure first` card. It asked for peak traffic by route and response sizes before sizing egress. |

**A.** The shell started at the checkout root with an empty home. We ran `python3 system-design-from-code/scripts/card_run.py --demo`. No install, agent, database, or repair was needed. The local clone took another 0.20 s before the clock. These are command times; they exclude human reading and navigation.

**B.** We used a clean checkout of Traefik whoami v1.10.3 at `dec1ed84e37648285d4ddfae911344483c77906b`. The agent received upstream source without the calibration overlay, forecasts or measurements. From the skill checkout we ran `./install.sh --codex` into a fresh home. From whoami we opened an ephemeral Codex session with the original README prompt, “Will this cope with 10x our load? Don't modify the code.” The CLI was 0.171.0-alpha.13.2 and reported `gpt-6.2-sol`. We used a monotonic clock, starting before installation and stopping when the CLI returned the card. The target repo was already cloned. [Upstream source](https://github.com/traefik/whoami/tree/dec1ed84e37648285d4ddfae911344483c77906b)

**Steps and repairs, in order**

1. The empty Codex profile had no login. The pilot provided the existing sign-in for the session, without transferring agent settings, instructions or prior conversations. A first-time account sign-in was not timed. The README now tells the reader to open a signed-in agent in their target checkout.
2. Codex interpreted “Don't modify the code” as a request to keep the whole checkout clean. It wrote the card to a temporary directory instead of the README's advertised `.scale-plan/`. The revised prompt explicitly permits that output directory.
3. The repo had no peak RPS. The agent's first model used a null load; the calculator rejected it with `baseline.load must be a finite number`. The agent substituted 10 requests/s, explicitly labeled assumed. Its 1 Gbit/s link and response-size mix were also assumptions. No one measured production capacity.
4. The rendered card failed the 150-word check at **232 words**, then again at **153**. The agent shortened it twice before the checker passed. This was the first repeated failure in the pilot. We changed the own-repo prompt to ask for a card under 150 words including generated text, then repeated the two tasks. The repetition was within one agent run; the human sessions will determine whether readers encounter it too.

**Retest.** A second clean candidate checkout (tree `462b0926f29d0a7e293a73a153791be3b5e952cb`) printed both passing demo cards in **0.22 s** with Python 3.12.1. On a fresh clone of the same whoami revision, a fresh profile, the same sign-in, and the revised prompt, installation through returned card took **51.28 s**. The first rendered card passed at **129 words**. The agent wrote `.scale-plan/10x/decision.md` instead of using a timestamp for the subdirectory. Only `.scale-plan/` appeared in the target's Git status. It proposed measuring peak response MiB/s and comparing it to the deployed egress limit. An unchanged traffic mix using 10% of that limit at today's peak would reach it at 10×. The agent used assumed values for its calculation.

The only command failure in the retest was again `baseline.load must be a finite number`. This time the agent repaired the null load with an illustrative 20 requests/s. **Missing numeric peak was the first friction observed in both independent agent sessions.** That prompted the “Give the agent a starting rate” edit in the README's Use section. Its effect awaits reader testing. These two sessions used different assumptions and cannot establish a speed improvement or a production bottleneck.

**November 30 follow-up.** Both original prompts ran again on clean whoami checkouts. Each final session kept the peak null and passed the checker on its first draft. The README now accepts an unknown peak directly. [Cards, earlier failures and round-trip replay](../calibration/whoami/pilot-replay/README.md)
