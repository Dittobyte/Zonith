# Sweep triage 2026-12-04

Branch sweep/2026-12-04 off private/main (07f7190a, Version 0.6.0). Mother = valentderah/totk-pc-recomp, father = kuraeow/ultratears.
Decision rule: stable 60 with lows near 59 beats a higher average; a parent's feature that caused bugs is removed, not patched; every new behaviour of ours stays behind a TOTK_* switch. No reverse engineering.
Licence: upstream and its forks = MIT. UltraTears = GPL; nothing was copied from it (see below), so no THIRD_PARTY_NOTICES.md row was added.

## Mother family

Merged: origin/dev up to 3056a914 (2026-12-04), 85 commits since the last sweep's merge base abf2b858 (dev of 2026-11-29). Last sweep had also taken the open PRs #1492 #1531 #1534 #1572 #1573 #1517 #1496 #1510 #1518 #1585 #1342 #1347 from their PR heads; the merged dev now carries #1496, #1517, #1518, #1615, #1604, #1622 natively.

Conflicts and how they were resolved:
- VERSION: kept 0.6.0 (dev is 0.5.2-rc2).
- runtime/cfg.c: dev rewrote known[], sections[] and metas[] to one key per line (#1665) while our side had added keys on the old multi-key lines. Took dev's layout and re-added every key of ours (AMD_PRESET, BAR_IMG, DIRTY_CENSUS, DUMP_*, EARLY_READ, FB_*, FEEDBACK_DEBUG/R32_COPY, FLIGHT_FREEZE, FREEZE_BACKOFF/SHADOW, HEAP_THP, HEROPATH_REALTIME, INTERVAL_HOLD, NVN_*, PAD_THREAD, PASS_TIMES, REPLAY_SPINS, SCENE_CLEAR*, SESSION_*, TEX_REG_DEFER, USNAP_PEEK, WB_EAGER_ALL/INVALIDATE/SNAPSHOT, WW_*) in known[] (sorted), sections[] and metas[], with our defaults (NVN_CALL/NVN_GIVE and REPLAY_WORKERS unset = per device, render_scale 59/77, device_profile gos). tests/settings_doc_check.py: 426 names, 0 problems.
- runtime/vk_exec_draw.c (4 hunks): kept both sides. bind_gen plus dev's fs_gen / fs_n (FRAGSKIP); vk_exec_image_gone plus dev's TOTK_DRAWCUT begin; our fb.bind_gen and VK_FBL_MAX in the fragment signature plus dev's D->RS.hsup; alloc_set_batched now also requires dev's !bid_sparse while keeping our write_set(ex, ..., dbytes).
- Release tooling (installer/layout.py, tools/build_game.py, tools/make_release_linux.py): dev made the Linux release build with PGO by default and added --no-pgo. Kept our opt-in --pgo (our release.yml passes --pgo; dev's text would break it), including our ELF .text ordering comment.
- installer/steps.py: kept our replaced-folder refusal and added dev's "a totk.ini alone does not make the folder non-empty".
- docs/building.md: our nanvec_check row plus dev's wording for excl_mt.

Open upstream PRs updated since 11-29 (checked) and decisions:
| PR | What | Decision |
|----|------|----------|
| #1591 ShannoonRuaaa | Prompt readiness refreshes after background generation completes (menu.cpp, 1 test) | TAKEN, clean |
| #1701 AcnoLite | An extraction copied to another OS is kept instead of extracted again (setup) | TAKEN, clean; tests/installer_test.py 172 tests OK |
| #1492 tmarenko | Only a dev merge commit since our merge of 11-29 | nothing new |
| #1611 Papxx | Now multi-gamepad switching, 496 lines in input.c, conflicts cfg.c/input.c/input.h, overlaps our pad_thread | skipped, pinned |
| #1703 dx09271 | Opt-in Exit to Desktop | skipped (feature, conflicts) |
| #1651 dx09271 | deck_gyro | skipped (we have the #1585 hidraw gyro) |
| #1660, #1687 | Any frame limit in the menu, DLSS models M/L | skipped (feature) |
| #1697 | Longer grass reach on 1.4.3 | skipped (costs frame time) |
| #1694 #1692 #1671 #1664 #1654 #1642 #1595 #1695 | RTAO/RTGI, HDR rework, DLSS-G | skipped (large features, outside the stable-60 goal) |
| #1386 | Pipeline cache restart, off by default | skipped |
| #1641 #1528 #1484 #1387 #1341 #1313 #1201 #1148 #1121 | Live prompts, factory skill, 1.1.0 prewarm, RT cache, config window, 1.1.0 freecam, DSU, control socket, cheats | skipped (feature or conflicting) |
| #778 #732 #669 #668 #657 #596 #582 | Older feature PRs | unchanged, skipped |

Forks of upstream with commits ahead of dev (compare API, 56 forks pushed since 11-29, 17 ahead):
- senji830 (56 commits, 0.5.x line with many own fixes to vk_texture, vk_exec_draw, vk_pipeline, water/shadow LOD, replay_workers=auto, fast_load): conflict-heavy and in the areas our own fixes and dev's #1572/#1573 already cover. Looked at the pipeline-cache autosave commits (595a7bfb, c7081be7): our cache_lock auto mode (TOTK_PIPE_CACHE_LOCK) already does that. Nothing taken; the fork is pinned for a later look at the LIB_PREBUILD_KEEP=0 RAM saving and the pipe_skip budget scaling.
- IamSwan (DLSS MFG, = #1687 and DLSS-G work), Link468 (ray tracing), luojuluochen (frame gen), MultiplayerMods (ModRelay online play), shenjackyuanjie (#668/#669), tmateus7 (#596), Gelomban6 (#582), Zapped-Wasp (1.1.1), pikenrover (ZGW/UltraCam plugins), qiyuey (HD rumble, custom builds), MJ26gaming (independent buttons), EmperorRK (183 commits, additions fork): features, skipped.
- qwqqvq123456, ablepoe, sniperking1234, MVaisal: sync workflows or plain upstream merges, nothing of their own.

## Father family (UltraTears, GPL)

Dropped as a parent on 2026-12-04: no more UltraTears sweeps, and the two items below are no longer pinned. The UltraTears-derived code we already have (interval hold, replay worker default, ability guard) stays, with its credits.

main has not moved since 2026-11-17 apart from a Turkish README (11-27). dev holds 28 commits not in main (all 11-09..11-17). No open PRs. Forks: none ahead of kuraeow:main (Xarishark is behind). Different source tree (src/ against our runtime/), so every commit would be a rewrite, not a copy.

| Commit | What | Decision |
|--------|------|----------|
| 10f5182b | Present thread no longer waits on its own GPU copy (OUTS ring with fence state) | skipped: their present ring (src/vk/present.c) does not exist in our gfx_present.c (slot fences); a rewrite is a present-path change, pinned |
| d264c09f | One barrier pair per run of uniform updates (TOTK_VK_UB_BATCH) | skipped: aimed at their backend_vk.c; our replay already has BARRIER_MERGE and the chunked recorder, pinned for a look at whether the 132-tiny-pass cube-map frame still shows drains |
| 9455e9b5 | Present-interval controller held at 1 | already have it (INTERVAL_HOLD, credited in THIRD_PARTY_NOTICES.md) |
| 7c32611e | Climb speed above 60 fps | upstream CLIMB_FIX covers it |
| de2e1bdb | Camera near plane left at the game's value | not applicable (we never write it) |
| 269b4700, 4a37ef24, launcher, crash-report and F9 commits, TOTK_GPU_HITCH, T17 SYNC_WAIT | in-game settings overlay, fullscreen mode, launcher, diagnostics | skipped: features/diagnostics, covered by upstream menu and settings |

GPL-derived commits in this sweep: none.

## Pinned (needs RE or a Deck/RTX A/B, not done here)
- #1611 multi-gamepad switching (conflicts with our pad_thread; needs the pad code reconciled).
- senji830: LIB_PREBUILD_KEEP=0, pipe_skip budget by fps limit, replay_workers=auto.
- New dev defaults to A/B on the Deck and Legion Go S: TOTK_DRAWCUT (default 1) and TOTK_FRAGSKIP (the "rcombo" work) now sit next to our feedback snapshots in vk_exec_draw.c; bind_dirty, usnap_hint stay off (dev default).
