# Change log — mirrors the git log

This file mirrors `git log main`, newest first. Each section is one
commit, headed with its short hash and date; the body is what that
commit did, in the same words the commit message uses where it matters.
The `88fdc5e` section condenses the 18 pre-squash fork commits (the
squash is a single commit in the log, so the per-commit breakdown
lives only here).

On 2026-12-01 the history was selectively squashed: the
template-matching auto-click detour (`6ff2eb6`, `6f584f6`), the old
screenshot (`7df9c32`), the click-robustness commit (`07c1ffc`,
whose content was already inside the geometric-click commit), the
`95f0683` merge, and the five hash/date bookkeeping commits were
collapsed into the commits that replaced them. The tree is identical
to the commits that replaced them. The tree is identical
to the pre-squash main except for this file.

On 2026-12-18 the 2026-12-13..17 commits (`ab61a01`..`6ec9d73`)
were likewise squashed into one commit; their step sections
below keep their original headings (hashes now historical) and
prose, under the squashed commit's own (unreleased) section.

Later the same day every commit subject was rewritten with a
conventional prefix (`feat:`/`fix:`/`docs:`/`refactor:`/`test:`/
`chore:`), changing all hashes again; the section headings
below were updated to the rewritten hashes.

## (unreleased) — One Launch button (step 5), patch-safe by construction

The sidebar's Launch section is now just **Launch** and **Configure
(first login)**. Launch resolves every selected account's plan into a
mode on its own (`launch_batch.py`): current accounts launch
read-only; accounts behind the game launch writable under the copy-up
tripwire and stay up as the session (no separate refresh pass, no extra
logins); unconfigured accounts are explained; leftover overlay copies of
the game archive are removed after a confirm. When the shared install
itself needs updating (the tripwire's base-behind halt, an interrupted
update, corrupt base state), Launch asks once, runs the single
stop-the-world `-image` update, and resumes the same selection — game
files are patched once on the base, never copied per account.

- Removed: "Launch normally", "Update game files" and "Unmount
  overlays" sidebar buttons. Update game files and Unmount overlays are
  in a new Maintenance menu; Accounts → Refresh login (writable launch)
  forces a refresh. Stop queue is shown only while launches are pending.
- The single-normal-launch limit is lifted (tripwire + serialised gate
  are the protection). Base-behind now blocks every launch and cancels
  every queued launch, not just writable ones: a read-only client
  against a stale archive crashes on startup.
- Button text stays short ("Launch 4"); the plan sits on a wrapped
  hint line ("1 will refresh login first; 1 not set up.").
- Review fixes folded in: recovery after a hard-killed Update/Configure
  restores the base's original `Local.dat`/GFX from the stranded `.bak`
  instead of swapping in the killed run's leftover; a GFX snapshot
  failure no longer masquerades as a failed login snapshot; the
  snapshot-skip reason names the game's exit code; an Update blocked by
  an orphaned process names the holders of the base lock.
- Update loop fixed: when the tripwire halt re-appears within 30
  minutes of a successful update the same selection asked for, Launch
  no longer offers the same update again. It shows the recorded reason
  and the way out instead. The first update prompt also shows the
  recorded reason. New Maintenance → Clear base-behind halt.
- Tests: `test_launch_batch.py`, `test_gui_launch.py` (headless Qt),
  `test_stranded_identity.py`; `test_dialog.py` now restores the
  modules it stubs (it used to leave the interpreter without them,
  which segfaults any later real-PySide6 test).
- Tripwire false-positive fix: live data proved fuse-overlayfs copy-up
  of `Gw2.dat` on btrfs is a reflink (the full ~94 GB archive appears
  in the upper in under a second at zero exclusive allocation), and
  the client opens the archive read-write on every writable launch —
  so the apparent-size trip fired on every refresh launch of an
  up-to-date base, classifying it "base behind" forever. The tripwire
  now budgets *divergent* bytes (apparent minus FIEMAP shared
  extents, stat-cached): a reflink copy-up diverges ~nothing and
  proceeds; a client downloading a patch into the overlay diverges
  extents and still trips at 512 MiB. Filesystems without FIEMAP
  shared extents fall back to apparent size (the old behaviour).

## 90fc164 — Base epoch, fingerprint, launch plan, failure classification, per-mode gate (2026-12-14)

Step 4 of the adopted launch-path redesign, backend only: buttons
behave as before, and the plan is logged truthfully for the later
one-button UX. `base-state.json` in the runtime dir now holds the
base epoch, the base fingerprint (`Gw2.dat` size + `mtime_ns`, exe
name + size + `mtime_ns`), and the interrupted-update and
base-behind safety flags, written atomically (temp + fsync + rename
+ directory fsync) under a short state flock. The legacy
`update_in_progress` / `base_behind` files fold in with OR
semantics and are removed only after the merged JSON state is
durable; marker semantics do not weaken (set before `-image`,
cleared only after `-image` and shadow-drop succeed, in the same
transaction that records the final fingerprint). Missing state is
a first run at an epoch above known account stamps; corrupt state
fails closed (launches/Configure blocked, ordinary writes never
overwrite it, legacy marker fallback during Update) and only a
fully successful Update replaces it. The fingerprint is checked at
GUI startup, before each enqueue, in each supervisor, after
Configure save-back, and recorded on successful Update; a change
bumps the epoch and logs the changed fields, no change means no
bump (a no-op Update forces no refreshes if `-image` leaves
size/mtime unchanged — unverified live). It is a hint only:
wrongness degrades to an unnecessary refresh or an
ambiguous-failure message, never disk danger.

Per-account stamps live in the existing snapshot sidecar's `epoch`
field. Unknown/epoch-0 stamps plan as needs-refresh (one writable
refresh per account after upgrade); snapshot stamps the launch
epoch only after the new backup is durable, Configure stamps
current after its fingerprint check, a non-snapshotting writable
launch leaves the stamp behind, and seeding inherits the backup
stamp. The pure Qt-free launch-plan function (blocked / not set
up / holds own game copy / needs-refresh / ready, fail-closed
precedence) is logged with its why at startup, enqueue, and in
each supervisor. Failure classification is likewise pure and
wired into login-status reasons, mirrored log lines, trace, and
`.err`: read-only exit before a window is archive-behind →
[Update]; read-only login failure with a current stamp is
ambiguous (pending patch, 2FA, network, throttle) → [Update] /
[Refresh login]; stale stamp, writable failure, tripwire, and
update failure classify distinctly. Nothing auto-escalates.
Writable refresh launches gate the queue for
`GW2_REFRESH_LOGIN_GATE_TIMEOUT_SECS` (default 600 s, Settings
1-3600) instead of the read-only 90 s gate, since a refresh may
patch `Local.dat` first; the gate only serializes starts while
the tripwire, single-normal limit, and max-clients bound
concurrency.

## 0661128 — Copy-up tripwire for writable launches (2026-12-14)

Step 3 of the adopted launch-path redesign. A writable (normal,
no `-shareArchive`) launch against a stale base makes the client
patch `Gw2.dat` inside its overlay; overlayfs copy-up can put a
~94 GB archive copy in the upper. The supervisor now polls the
game-file subtree in both `upper-<name>` and `work-<name>` (plus
the whole work dir, in case fuse-overlayfs stages the copy there
or anonymously — its staging location could not be measured in
the development sandbox, which has no fuse-overlayfs binary and
no `/dev/fuse`) every 0.5 s for the whole session, baseline-
relative so template/crash-residue files do not false-trip and a
pre-existing upper `Gw2.dat` is classified ("holds own game
copy"), kept, and only growth beyond it trips. Any `Gw2.dat`
growth trips; other game files trip beyond a 128 MiB budget (a
metadata touch copies the whole ~43 MB exe up); whole-work
growth trips beyond 512 MiB. Apparent size is the trip key;
allocated blocks are recorded in telemetry/trace so live data
settles whether copy-up reflinks on btrfs. On a trip the client
is terminated through normal teardown (verified unmount, upper
deleted with the partial copy), the identity snapshot is forced
off, the base is classified behind (GUI-mirrored log line,
`base-behind` login-status outcome when login had not resolved,
`.err`, trace), and later writable launches halt — enqueue,
queue worker, supervisor, and the GUI button all refuse — until
a successful Update clears the `base_behind` halt state.
Read-only launches never poll and are unaffected. A 2 GiB
free-space floor refuses writable starts into a nearly-full
disk. The single-normal-launch limit stays until the tripwire is
live-proven. Teardown telemetry gains allocated bytes and the
tripwire's peak values.

## b19894a — Base lock and stop-the-world update (2026-12-13)

Step 2 of the launch-path redesign. The base install is shared
mutable state, but maintenance used to be per-account and
pid-file-guarded: Update ran `-image` once per selected account
with that account's login staged on the base (preserved around
the updater's credential-less rewrite, but still staged), other
accounts' overlays stayed mounted while the lower layer changed
under them, and nothing blocked a launch from starting mid-update
or after an interrupted one.

One flock now arbitrates the base (`safety.BaseLock` on
`using_base_install.lock`, replacing the O_EXCL + PID
`ExclusiveLock`): every supervisor holds it shared for its whole
life — the fd is passed to the game child, so an orphaned game
keeps blocking maintenance after its supervisor dies (best effort
through the umu/Proton tree) — and Update/Configure take it
exclusive non-blocking. A supervisor that cannot take the shared
lock refuses the launch, as does one that finds the new
`update_in_progress` marker. Release is close-only, never
`LOCK_UN`, so the inherited game fd keeps the lock after the
supervisor releases its own.

Update is stop-the-world and account-independent: the confirm
lists running accounts, queued launches, and mounted overlays;
maintenance is claimed synchronously on confirm so launches are
refused from the click; clients are closed gracefully (which is
what lets a writable launch snapshot — nothing is force-killed,
and a client that will not close aborts the update before it
starts); every overlay is unmounted/deleted; then, under the
exclusive lock, the marker is written and fsynced and `-image`
runs once, staging no account file. The base's own `Local.dat` /
GFX (the main login) are moved aside and restored around the
run, discarding the updater's credential-less rewrite, so no
login — main or account — is ever at risk on the base. Shadowed
game files are dropped for every account, and the marker is
cleared only after `-image` and the drop both succeed; failure
or interruption leaves launches and Configure blocked with
"Update didn't finish" across GUI restarts until a successful
Update clears it. An abort before the marker is written (client
will not close, overlay will not unmount, lock unavailable,
Configure running) leaves no new marker and never runs `-image`.
Configure routes through the same exclusive wrapper, refused
with the running/mounted accounts named, and the run kind is now
the method called (`run_configure` /
`run_update_image_locked`) instead of `"-image" in args` — a stray
`-image` in `GW2_FLAGS` is stripped from Configure's args with a
warning. Update output goes to a single `update.log`.

## ab61a01 — Upper-level seeding, identity guard, atomic snapshot, upper telemetry (2026-12-13)

Step 1 of the launch-path redesign. Overlay uppers are deleted at
every supervisor exit, so the account backup files are the only
per-account state that survives a session — but nothing saved a
writable launch's patched `Local.dat` back to them: the patch died
with the upper, the next read-only launch re-seeded the stale
backup, and login failed with "Download failed!" even after a
successful normal launch. The same staging path had an identity
leak: an unconfigured account (0-byte `.dat`) staged nothing, so
the base install's main login showed through the overlay's lower
layer and could be presented as that account's login.

`setup_account` now verifies the saved login before mounting
(exists, non-empty, hash matches the snapshot sidecar when one
exists — current or previous hash, so a crash mid-snapshot still
verifies) and refuses the launch otherwise ("Launch refused …",
mirrored to the GUI event log, remedy named: Configure). Identity
files are seeded from the verified backup with presence checked
in the upper dir directly, never through the mount; the account
files always win over a template-upper or crash-residue
`Local.dat`. At teardown, after `wineserver -k` and before the
upper is deleted, the overlay `Local.dat` + GFX are snapshotted
back to the backup — only for a writable launch whose login
resolved `launched` and whose game exited cleanly on its own
(final `wait()` returned 0); read-only launches, failed logins,
kills, and crashes never snapshot, so a scrubbed or torn file can
never clobber the good saved login. The snapshot rotates the
previous backup to `<name>.dat.bak` / `<name>.xml.bak`, writes a
hash sidecar (`<name>.dat.snapshot.json`, with an epoch field
reserved for the later base-epoch step), and replaces the backup
atomically (temp + fsync + rename). Configure's save-back rotates
the same way and refreshes the sidecar, so the login it just set
up verifies on the next launch; update runs leave both untouched.
Teardown also records upper-growth telemetry (game-dir subtree
size in the upper, `Gw2.dat` presence) in the per-account log and
trace — the running answer to whether writable launches write
the archive. Rename/delete carry the rotation and sidecar files.
362 tests pass (22 new); the key seeding-refusal and
snapshot-condition tests fail with the source changes stashed.

## fde2260 — Normal launch (no -shareArchive), shadowed-file drop, surfaced update failures (2026-12-10)

Launching from the launcher failed with the client's "Download
failed! Please check your internet connection." after the LOG IN
click, while the same game launched via Lutris worked and `curl`
to ArenaNet worked from the same machine — so the fault was in the
launcher's launch path, not the host, the network, or the game
files. The prime suspect is `-shareArchive`, hardcoded in the
supervisor's launch command: the game's own read-only mode, in
which the client cannot write `Gw2.dat` or save settings, and which
Gw2Launcher's author documents as crashing when a patch is pending
and producing "Download failed!" when `Local.dat` needs patching
but cannot be written. The Dec 9 preserve fix keeps the account's
old `Local.dat`, which is version-stale, so a shared launch after
an update trips exactly that. The launcher had no code path that
launched the game without `-shareArchive` except Configure/update.

- The supervisor takes `--normal-launch` (`gw2-alt-gui --supervisor
  X --normal-launch`): the game command omits `-shareArchive`, so
  the client runs writable and can patch its own files. The mode is
  recorded in the trace (`launch{normal}`) and in the per-account
  log. The GUI gains "Launch normally (no -shareArchive)" (one
  account; the queue refuses a second normal launch while one is
  queued or running). Default multi-box launches keep
  `-shareArchive` exactly as before.
- After a successful update batch, the shadowed game files are
  dropped from every account's overlay upper dir (`Gw2.dat`,
  `Gw2-64.exe`, `bin/`, `bin64/` — never `Local.dat` / GFX): an
  in-overlay patch copies the game files up into `upper-<name>`,
  where they shadow the base prefix forever, so a base `-image`
  update was otherwise invisible to that account. The drop edits
  the upper dir while unmounted only and skips mounted/running
  accounts; it runs only when at least one `-image` run succeeded.
- A failed `-image` run now raises instead of returning normally,
  and the batch summary names the failures instead of a blanket
  "Batch update completed." (Configure keeps the old behaviour.)
- Update runs write to `<name>.update.log`, which no launch
  truncates — the supervisor truncates `<name>.log` on every
  launch, so the update record used to be destroyed by the next
  launch. `delete_account` removes the update log too.

Regression tests: the supervisor's game command with and without
`-shareArchive` (plus the trace mode and the `--normal-launch`
parsing); the queue passing/refusing the flag; the shadowed-file
drop removing game files while preserving the overlay's
`Local.dat`/GFX and skipping a mounted account; the batch summary
and drop gating on success/failure; a double-nonzero `-image` run
raising while a Configure run does not; the separate update log
file. The key tests were verified real by stashing the `src/`
change and watching them fail.

## 9518b0d — Update (-image) runs preserve the saved login (2026-12-09)

"Update game files" wiped the account's saved login: the `-image`
updater never logs in, so on exit it leaves a credential-less
`Local.dat` in place of the staged account file, and the exclusive
run's restore moved that scrubbed file over the account's good
`<name>.dat` — then the post-run sync copied the scrubbed file
into the overlay prefix too. An `-image` run now preserves the
account files: `_run_exclusive_locked` treats any run with
`-image` in its args as an update, and `_restore_exclusive_files`
discards the staged `Local.dat` / GFX file and moves the base
prefix's `.bak` back, leaving the account's `.dat` / `.xml`
untouched (the base-prefix backup/restore and the stranded-`.bak`
handling are unchanged). Configure is unchanged: a run without
`-image` still saves the fresh login/settings back. Regression
tests simulate the updater rewriting and deleting the staged files
(including across the nonzero-exit retry) and confirm the account
files and the base prefix come out intact, the overlay sync
carries the preserved login, and a Configure run still saves.

## ffa8131 — Mouse-deferral auto-click: trace log, LOG IN retry, failed-window parking (2026-12-04)

The 2026-12-04 live run (13 accounts, 3 launched) showed two
failure modes the straight-line sequence could not see: a failed
account's login window stayed on the one shared placement slot
(2566,1028) and covered the next accounts' two-factor buttons, and
clicks that fired geometrically still did not take — the log's
"clicked at (x, y)" is the intended point, not a measurement of
where the pointer was. This commit fixes both, and adds the trace
that makes the next failure diagnosable.

Mouse-activity deferral: before every click the sequence samples
the pointer and keeps the last sample; a move of more than 5 px
(`MOUSE_MOVE_TOLERANCE_PX`) on either axis since the last sample
skips the click this step (deduped "not yet" line in the human log,
raw signal in the trace) and retries on the next hunt iteration.
The first sample has no baseline and counts as idle; an unreadable
pointer fails open. A deferred retry does not consume the retry.
Single-invocation click: the move and the click are now one
`xdotool mousemove --sync X Y click 1`, killing the process-spawn
gap the user's mouse could interpose in. After the click the
pointer is read once — far from the click point means the click may
have been stolen, and the reason says so — and the restore is
conditional: the pointer returns to where it was before the click
only when it is still at the click point, so a moved pointer is
left where the user put it.

LOG IN retry: when the final wait expires with no main window, the
sequence does one more LOG IN click and runs the timing a second
time (two cycles ≈ 36 s with defaults, inside the 90 s queue gate
timeout). A refused retry fails immediately, naming the refusal.
Failure reads "no main window after login sequence (retried LOG IN
once)". On failure the login window is parked (best-effort
`xdotool windowlower`, never raising) so it drops below the next
accounts' windows. Duplicate-placement warning: at prepare time the
supervisor scans `settings.json` for other accounts whose stored
placement is within 8 px and logs a warning naming them.

Trace log (`trace.py`, `<runtime>/<name>.trace.jsonl`): one JSON
object per line, millisecond wall-clock `ts` plus monotonic `mono`,
appended across launches. Events: `launch`, `window_found`,
`renamed`, `placement_applied` (target + geometry read right
after), `click_attempt` (kind, point, pointer_before/after,
coverer, outcome, reason), `click_skipped` (every skip, no dedup),
`user_active`, `size_transition`, `main_window`, `status`,
`gate_released`. The writer opens lazily and never raises. The
human log is unchanged otherwise. Known residual: motion
detection cannot see a user who moves the mouse and stops exactly
between samples — the post-click pointer check is the backstop.

## edd3f1f — Click without activating: straight-line auto-click sequence (2026-12-03)

The auto-click is now a straight-line sequence, run by a
`LoginSequence` stepped by the supervisor's hunt loop — no
activation, no verification, no retry budget, no deadline. Login
and the two-factor prompt are the same 1120x976 window, so size can
never verify the LOG IN click; activation was the cause of the
dozens-of-seconds waits (KWin refuses `windowactivate` while the
user is busy), so it is gone from the auto-click path entirely.

The sequence: hunt finds the account's window at the login size
(1120x976, ±8 px) → rename + place it (launch-behind, once per
attempt) → click LOG IN once at the geometric location (122/1120,
584/976), after the shared 3 s cross-account spacing stamp →
wait `GW2_2FA_DISMISS_DELAY_SECS` (default now 3 s, was 1 s) →
click the two-factor button (REMIND ME LATER, `two_fa_click_point`,
height-scaled) once, unconditionally → wait
`GW2_2FA_AUTOPLAY_WAIT_SECS` (new option, default 5 s) for the main
window → if it has not appeared, click the two-factor button once
more → wait up to `GW2_LOGIN_FINAL_WAIT_SECS` (new option, default
10 s). "Main window" is a window for this account (same hunt
pattern + cmdline ancestry) whose size is NOT the login size.
Main window detected → login phase resolves as `launched`; no main
window after the sequence (bounded at 18 s with defaults) → a
failure is logged and the phase resolves as `failed: no main window
after login sequence`. Either way the status file is written exactly
once and the queue gate releases; a game process exiting aborts the
sequence promptly.

Both clicks share one primitive (`_click_at`): fresh geometry,
`windowraise` (restack only — never `windowactivate`), stacking
check (`_find_coverer`, which names the coverer and skips the click
rather than forcing it), pointer save/restore, real mouse click.
`GW2_DISMISS_2FA_PROMPT` is the kill-switch for both two-factor
clicks; an unconfigured offset skips them too (logged once). The
first two-factor click at 3 s may land during a slow login
transition (up to 5 s) — the second click is the safety net for
that. If the first click on a just-raised window is swallowed by
the window manager for focusing, the sequence's later clicks may be
the ones that land; only a live run settles that.

Removed: `attempt_login_click`, `_ensure_active`,
`get_active_window`, `_verify_left_login_size`,
`LoginClickState`, `maybe_click_login`, `dismiss_2fa_prompt`,
`_window_exists`, the activation rate-limit state
(`can_activate` / `note_activate` / `last_activate_mono`), the
3-clicks-per-launch budget, and the 120 s deadline — and the
now-dead config `GW2_ACTIVATION_RETRY_SECS` and
`GW2_LOGIN_CLICK_RETRY_SECS` (defaults, load_config parsing,
Settings-dialog rows, README/ARCHITECTURE rows). An existing
config.sh keeps stale lines for the removed options; they are
inert. Kept deliberately: `windows.py: activate_window`
(user-initiated double-click bring-forward), the drift watcher,
rename/placement launch-behind, the queue gate, the spacing stamp,
and GUI log tailing. `clicked` / `gave-up` remain in
`login_status.py` as legacy outcomes only — a stale file holding
one still parses; nothing writes them anymore.

## 86d820c — Click events in the GUI log, configurable timings, and the 2FA dismiss (2026-12-03)

Three things, one branch. (1) Clicking is now visible in the GUI
Event log: the status poll tails each running account's
`<name>.log` and mirrors just the supervisor's lines (auto-click
attempts, window found/skipped, drift stops, 2FA dismiss) into the
log, one line per attempt outcome — the game/Proton output never
reaches it — and the login-status file carries a second line with
the reason, so a give-up reads "gave-up: click budget spent, 3
missed clicks" and an exit reads "exited: game exited (rc=1)"
instead of a bare outcome. (2) The timings are configurable and
relaxed a bit: the hunt poll is 5 s → 2 s (`GW2_HUNT_POLL_SECS`),
the activation rate-limit 30 s → 15 s
(`GW2_ACTIVATION_RETRY_SECS` — a refused activation was the
"dozens of seconds" wait between the window popping up and the
click; the trade-off is a refused request can re-ring the desktop
attention bell at most every 15 s now), the click retry interval
10 s → 5 s (`GW2_LOGIN_CLICK_RETRY_SECS`), and the gate timeout
(90 s) and click spacing (3 s) are now options too
(`GW2_LOGIN_GATE_TIMEOUT_SECS`, `GW2_LOGIN_CLICK_SPACING_SECS`),
all in config.sh and the Settings dialog with the usual
invalid-value fallbacks. (3) The 2FA signup prompt gets one
dismiss click: after a verified LOG IN click, the supervisor waits
`GW2_2FA_DISMISS_DELAY_SECS` (default 1 s) and clicks REMIND ME
LATER once — same activation, fresh geometry, and stacking check
as the login click, no size gate, no retry — and only after the
"clicked" status is written, so it never holds the next launch.
Its position is `GW2_2FA_BUTTON_OFFSET_FRAC` ("x,y" fractions of
the 1204x584 reference capture, measured 0.212,0.591 — the button
centre is (255, 345) px in that capture), applied with the
height-scaling anchor rule: the click is computed from the
window's top-left corner, scaled by live height / 584, never as
a width fraction of the live window, because the capture's right
edge is unclear (transparency). The delay is 1 s, not 5 s, on
purpose: the prompt sits on the READY screen, whose auto-play
fires ~5 s after the screen appears — and the verified LOG IN
click IS that screen appearing — so waiting the full 5 s would
miss it (range 0-5 s).

## 4df995c — Readiness-gated launch queue (Gw2Launcher's mechanism, ported) (2026-12-03)

Launches are now strictly sequential on login readiness, not just
slot availability. The queue worker waits for the previously started
supervisor's login phase to resolve before starting the next launch:
the supervisor writes `<runtime>/<name>.login-status` (`clicked` /
`gave-up` / `disabled` / `exited` / `window-never-found` / `error`)
exactly once per run, and the gate also releases when the supervisor
process exits or after 90 s — every wait has a timeout, so a dead
window can never wedge the queue. `GW2_MAX_CLIENTS` still caps
concurrently running games and `GW2_LAUNCH_DELAY` is still the
minimum gap between starts. A stale status file is cleared before
spawning. This is the fix for a dozen queued launches fighting for
foreground (refused activations, the attention-bell beep, missed
clicks, and logins tripping ArenaNet's per-IP throttle); 21 accounts
take longer wall-clock to all reach login, but each one lands.
Alongside it: a 3 s cross-account LOG IN click spacing backstop
(shared `<runtime>/.last-login-click` stamp); BoundsWatcher-style
drift correction that re-applies placement for up to 15 s when the
window drifts and aborts permanently on a user drag; launch-behind
(the window is renamed and placed only when a click attempt is
actually due, never on first sighting); and per-account temp
isolation (`TMP`/`TEMP` point at the Temp folder inside the
account's overlay prefix). No credential handling was added — the
click is still the only automation, and the geometric click itself
is unchanged. 257 tests pass (215 + 42 new), ruff clean.

## cf8c4a3 — Audit cleanup: anchor window search, apply Wine env options, fix supervisor/queue/grid edge cases, docs + polish (2026-12-01)

Three parallel read-only audits (correctness/bugs/security; code-vs-docs
consistency; polish/self-containedness), reconciled into one pass.
The two big finds: the window-name search in placement, activation, and
grid layout was unanchored, so account `alt` also matched `alt2`/`alt3`
— all three sites now search `^Guild Wars 2 - <name>$`; and 16
documented, dialog-editable Wine/Proton options (`WINEESYNC`,
`WINEFSYNC`, `WINEARCH`, `DXVK_LOG_LEVEL`, and the rest) were written
to config.sh but never reached the game — `load_config` now dumps them
and `game_env()` injects them into the Wine environment for the
supervisor and exclusive runs. Everything else is edge-case work:
supervisor exits nonzero when config load or both launch attempts fail;
kill/close validate the pid against /proc cmdline; grid layout errors
when nothing is arranged and rejects degenerate aspect ratios; the
Settings dialog no longer silently clamps untouched values; the
exclusive-run restore keeps the fresh login when the save move fails;
click verification distinguishes a gone window from a failed xdotool
read; Unmount overlays refuses a running account; the update worker is
no longer a daemon thread; stale pid files are detected by liveness;
Lutris import only copies safe export lines from inside the temp dir;
`reload_config` assigns only after the launcher builds; flags reject
`"`, `$`, backticks, and parentheses; Force quit no longer triggers a
supervisor relaunch; plus the small fixes (`_unquote_shell` backslashes,
empty XDG vars, `Gw2-64.exe` preferred, lock identity check, the
"different devices" error, rename/delete residue, bare `--supervisor`,
`setup_account` staging, `SingleInstanceLock.__enter__`, duplicate
config lines). Docs: the README table gains `GW2_THEME`, "once per
launch" becomes "up to 3 clicks", the pre-flight pattern matches
renamed windows, the xprop bullet, the exclusive-lock quote, the GUI
numbers (12 px handle, 300 px cap), and the status-bar wording are all
corrected; dead code (`BUTTON_HEIGHT`, `status_summary`,
`get_queued_names`) and the unreachable auto-click branch are out;
LICENSE gains the vloeibaarglas line; "Jerry's" leaves the code
comments; `.DS_Store` is ignored; and a minimal CI workflow
(`uv sync --dev`, `ruff check`, `pytest -q`) runs on push.
`images/grid_layout.png` (4.6 MB) was left alone — no png optimizer in
the sandbox. 215 tests pass (127 + 88 new), ruff clean.

## d0f286d — Configurable LOG IN retry interval, slim README, standalone framing (2026-12-01)

Three things, one branch (all three touch the README).

Retry interval is a config option now: GW2_LOGIN_CLICK_RETRY_SECS,
default 10 s (was a hardcoded 15 s constant). It follows the
GW2_AUTO_CLICK_LOGIN pattern exactly — CONFIG_DEFAULTS entry (so an
old config.sh gets it appended with the default), tail-block comment,
load_config parsing (unparsable / zero / negative fall back to 10 s),
a Settings-dialog int row (1–120 s), and a launcher attribute
(login_click_retry_secs) plumbed into LoginClickState, which falls
back to the 10 s constant when the value never reaches it. Nothing
else changed: the 15 s post-click verify poll, the 30 s activation
rate limit, the 3-click budget, and the 120 s deadline are untouched.

README rewritten slim (342 -> 265 lines): what the launcher is,
install/run, first run, the config table, first login, multiboxing,
no stored credentials, a short auto-click paragraph, Wayland, dev,
troubleshooting, credits, license. All mechanism detail moved to
the new ARCHITECTURE.md (package layout, processes, data on disk,
config system, launch flow, exclusive runs, window handling, the
full auto-click mechanism, single instance, GUI, safety, Wayland,
testing) — every claim verified against the code; nothing was
deleted, nothing invented.

The project is no longer presented as a fork of nunya83: the "fork
of nunya83/gw2-alt-gui" framing is gone from the README (and from
ARCHITECTURE.md's background section), replaced by an
Acknowledgements section crediting nunya83 — author of gw2-alt-gui,
the launcher this project originated from — and Iiridayn — author
of the gw2-linux-multibox-launcher script it builds on. CHANGES.md
history is untouched. (Detaching the fork on GitHub is a separate,
GitHub-side action; nothing here changes remotes or repo settings.)

The embedded screenshot is fresh: images/user_interface_pyside6.png
is now the redesigned UI (dark theme, 21 accounts), so the standing
"pre-redesign screenshot" note is gone too.

Tests: config (option present / auto-append / parse incl. invalid
fallbacks), LoginClickState (default 10, custom 5 respected, invalid
falls back), launcher attribute (default / custom / bogus / zero /
negative).

## 1a5a8d4 — Check the stacking order before clicking LOG IN (2026-12-01)

The geometric click had one hole left: nothing verified the click
point was actually visible. A covered window keeps its geometry,
so neither the activation nor the movement check could see
occlusion — and a real pointer click lands on whatever is topmost
at those coordinates, so a window covering the LOG IN button would
have taken the click instead of the game.

Fix: immediately before the click, and on the exact point that
will be clicked, the attempt now reads the root window's
_NET_CLIENT_LIST_STACKING (EWMH, bottom-to-top) and walks down
from the top to the game window. The first window above the game
window whose rectangle contains the click point is the coverer:
no click happens, and the log names it ("LOG IN button covered by
'Firefox' (window 777); will retry") — a "not yet", retried on
the next attempt, which re-raises and re-checks. Only windows
that can actually cover the point count: minimized windows
(_NET_WM_STATE_HIDDEN) and windows on another virtual desktop are
skipped, while sticky windows (_NET_WM_DESKTOP 0xFFFFFFFF, on all
desktops) count. No second windowactivate is issued inside the
check — the raise already happened in _ensure_active, and
re-raising would bypass its 30 s rate limit and re-ring the
attention bell. The check is cheap: only windows above the game
window are inspected, the walk stops at the first coverer, and
only a window whose rectangle actually contains the point costs a
state/desktop read.

Fail open, by design: an unreadable stacking list (xprop missing,
property absent, unparsable), a game window absent from it, or an
unreadable per-window state all mean "no coverer found" and the
click proceeds exactly as before, with nothing extra logged.
Native Wayland windows do not appear in X11's stacking list, so a
Wayland window covering the button cannot be detected by this
check — documented in the module docstring and the README; the
raise + retry + size verification still bound that case.

Nineteen tests in tests/test_login_click_stacking.py (stub X11
world): uncovered / coverer above / coverer below / not
overlapping / hidden / other desktop / sticky / topmost wins /
stacking unreadable / game absent from the list / check uses the
final click point (both directions) / name unreadable falls back
to the window id, plus parsing unit tests for the stacking list,
current desktop, and window visibility.
## 07fbd9a — Fix: the hunt must find the RENAMED window, or clicks never retry (2026-11-30)

The geometric click's first miss logged "retrying (click 1 of 3)"
and then nothing — no second attempt, ever. Root cause: the hunt
loop renames the window it finds to "Guild Wars 2 - <name>" on first
sighting, but the hunt searched `xdotool search --name "^Guild Wars
2$"` — an exact match that never matches again after the rename. So
on every later 5 s pass the supervisor found no window, skipped the
click block entirely, and the retry state sat there forever; the
"gave up" path never fired either, because maybe_click_login was
never called again to check the deadline. A confirmed first click
hid the bug — it sets done and the loop idles correctly — which is
why the single-account test passed and only a multi-account launch
with a miss exposed it.

Fix: the hunt now searches `_window_search_pattern(name)` —
`^Guild Wars 2( - <name>)?$` — matching the login window before and
after the rename. The optional group matches only this account's
renamed window (another account's "Guild Wars 2 - <other>" does not
match), and the PID-ancestry check still disambiguates ownership, so
including the renamed name cannot steal another account's window.
Four tests: unrenamed matches, own renamed matches, other accounts
rejected (including the "alt" / "alt34" prefix traps), name escaped.

## 6bfd687 — Fix unreadable text under the forced-light theme (2026-12-01)

Jerry, on CachyOS with View → Theme → Light: the menu bar text was
white and unreadable, same for the "Accounts" title, and the Filter
input kept a dark background. Root cause, one mechanism for all three:
the stylesheet set `color: $text` only on `QPushButton`, and
`QMainWindow, QDialog` set a background but no foreground — so every
other piece of text was painted from the application palette, which on
Jerry's dark desktop is white, on top of the forced-light background.

- Menu bar: `QMenuBar` / `QMenuBar::item` now carry `color: $text`,
  and the dropdown `QMenu` finally has rules at all (surface
  background, theme text, selected-item and separator styling).
- "Accounts" title (and the Settings dialog's row labels and title,
  and message-box text): a plain `QLabel { color: $text; }` rule, plus
  `color: $text` on `QMainWindow, QDialog` so the foreground cascades.
  The ID rules (`#muted`, `#hint`, `#section`, `#badge`) still win for
  their roles.
- Filter input: new `QLineEdit` rule — `background: $input_bg` (white
  on light schemes, card surface on dark ones), `color: $text`. Only
  QLineEdit is styled; QComboBox/QSpinBox stay native so they keep
  their arrows (see the theme.py docstring).
- Audit, same class of bug: the Event Log (`QTextEdit#log`) had a
  surface background but no colour, so its plain-text lines were
  palette-white on light — now `color: $text`. The tree cells already
  paint with `theme.text` via the delegate, the header/sidebar/footer
  labels already use `$muted`, and buttons already use `$text`, so
  those needed nothing. The fixes are all scheme-driven, so the
  mirror case (forced-Dark on a light desktop) is fixed the same way.
- Left as-is on purpose: dialog combo boxes and spin boxes keep their
  native dark pill + white text under a forced-light theme — readable,
  just not white; styling them would drop their native arrows. The
  Filter placeholder ("Filter accounts…") is still the desktop
  palette's placeholder grey on white — a hint, not body text.
- Tests: new `tests/test_theme_stylesheet.py` (Qt-free, reads the
  `_QSS` string from theme.py's source — PySide6 cannot be imported
  here): asserts the menu-bar / label / log / input rules exist and
  that every `$variable` in the template is supplied by
  `stylesheet()`. 98 tests pass, ruff clean.

## 47581b7 — Single-instance guard: second copy refuses to start (2026-12-01)

The GUI launcher now takes a non-blocking exclusive `fcntl.flock` on
`launcher.lock` in the runtime dir (`GW2_ALT_RUNTIME_DIR`, default
`~/.cache/gw2alts/`) and holds it for the whole process lifetime. A
second launch prints "Another copy of gw2-alt-gui is already running.
Use the running launcher window." to stderr and exits 1 instead of
opening another window. The lock lives in a new Qt-free module
(`src/gw2_alt_gui/single_instance.py`), taken in `__main__.py` after
config is loaded and before any window is created. No stale lock is
possible: the kernel releases the flock when the holder dies, and the
PID written into the lock file is diagnostics only — this is not the
O_EXCL + PID scheme in `safety.ExclusiveLock`, which stays reserved
for exclusive base-prefix operations. The fd is O_CLOEXEC so the
long-lived supervisor children the launcher spawns cannot inherit it
and keep the lock alive after the GUI dies. Bypassed paths:
`--supervisor` (per-account children the launcher itself spawns),
`--help` never takes the lock. If the lock file
cannot be set up at all (unwritable runtime dir), the launcher warns
on stderr and starts unguarded rather than refusing to launch — the
guard is best-effort, and the launcher needs that dir writable for
its core work anyway. No attempt is made to raise or activate the
already-running window.

## 80edbd5 — Reflow the menu bar; View → Theme (System / Light / Dark) (2026-12-01)

The menu bar now follows Jerry's structure — Accounts, Layout,
Settings, View — with every old item moved, none dropped:

- **Accounts:** Add account… / Rename… / Delete… · Select all /
  Select running / Clear selection (same slots as the footer
  quick-selects, which stay).
- **Layout:** Save window position / Reset window position (were
  Placement → Capture / Clear Placement) · Grid layout (sidebar
  button, same handler).
- **Settings:** Settings… / Open config.sh (were Config → Settings /
  Edit Config).
- **View:** Refresh / Event log (were View → Refresh / Log) · Filter
  accounts (focuses the header filter box and selects its text, so
  typing replaces it) · Theme ▸ System / Light / Dark.

Theme is new behaviour, not just a menu move. The choice persists as
`GW2_THEME` in config.sh (`"system"` | `"light"` | `"dark"`, default
`"system"`; old configs get it appended by `ensure_config_complete`,
unknown values fall back to `"system"` in `load_config`). It applies
live on selection — no restart — via `apply_theme()`, which rebuilds
the `Theme`, re-applies the stylesheet to the window and any open
Settings / log dialogs, re-points the list delegate at the new theme
object, and re-renders. It is read at startup from the loaded config,
and the submenu is a radio group with exactly one item checked. The
same choice is in the Settings dialog (new generic `"choice"` kind,
a non-editable combo holding value/label pairs). A theme saved from
the dialog also applies live: `reload_config()` now applies the theme
when the saved value differs. Forcing Light / Dark is real, not a
flag: `Theme(scheme=...)` bases the neutrals on a fixed light
(`#eff0f1` / `#232627`) or dark (`#31363b` / `#fcfcfc`) palette
instead of the application palette, while the accent shades still
branch on light/dark as before. The scheme vocabulary
(`THEME_SCHEMES`, `normalize_theme_scheme`) lives in the Qt-free
`constants.py`, so config.py and the tests use it without importing
Qt. README updated (new menu names, Theme bullet).

## 3e9d1a1 — Geometric LOG IN click: fixed offset in the 1120x976 login window, no screenshot (2026-12-01)

The login window is always fixed-size 1120x976 (min == max) and the
login form has not changed in a decade, so the click is just window
measurement plus a fixed fractional offset — no screenshot, no image
matching, nothing to calibrate, and no matching step to fail on a
multi-account launch.

- The offset is measured from Jerry's real captures, not guessed,
  and expressed as fractions of the window size: the white "LOG IN"
  text centre in the black capture is (122, 584); the orange button
  face in the art screenshot maps to (129.5, 585) in the same
  1120x976 coordinates (the white screenshot is a crop of the window
  at offset (35, 198) — confirmed by the input fields and the
  progress bar landing on exactly the same rows under that shift).
  The fractions (x = 122/1120, y = 584/976) reproduce (122, 584)
  exactly at the gated size, in the middle of a ~137 px wide
  clickable face, and the click applies them to the live geometry.
  The old stripped fraction (0.105w/0.634h, y=619) was NOT reused:
  its y is 34 px below the measured button. The fractions are for
  robustness of the click math, not a licence to click other-sized
  windows: the 1120x976 size gate still applies.
- Click ONLY when the window is the 1120x976 login window (8 px
  tolerance, the one xdotool geometry has always carried), active,
  and freshly measured; abort if it moved since the check. The
  patcher needs no size test: the supervisor already tells patcher
  from game by the owning process's cmdline (Gw2.exe vs
  Gw2-64.exe), and Jerry's flow has no separate patcher window.
- Verification without a screenshot: after the click, the window
  size is polled until it leaves 1120x976 (the game leaves the
  fixed-size login window) or 15 s pass; a window still at the
  login size retries, max 3 clicks per launch, 15 s apart. A window
  that is gone entirely counts as left. Same 120 s deadline from
  first successful activation, same activation rate-limit.
- The beep: a refused `windowactivate` (focus-stealing prevention
  while the user is busy) marks the window "demands attention", and
  re-issuing that request every 15 s re-rings the desktop's
  attention bell. The request is skipped entirely when the window
  is already active, issued at most once per attempt and then
  polled for effect, and rate-limited across attempts (30 s).
- Retries, bounded: a click whose post-click check still sees the
  button is no longer terminal. The settle before verification is
  3 s, so a slow login transition is not mistaken for a miss, and a
  still-visible button retries from fresh geometry, at most 3
  clicks per launch. After 3, the launch gives up with the
  saved-login hint.
- Geometry is re-read immediately before the click and the attempt
  aborts (no click) if the window moved, so a click never lands at
  stale coordinates. Log lines name the window geometry the click
  coordinates were derived from, so the log can check the math.
- Supervisor messages go to the terminal AND the per-account log
  via `sup_log()` (the `disabled` line is emitted after the first
  game launch so the log's once-per-attempt truncation cannot wipe
  it). The GUI Log window still only shows GUI-process events.
  Behind `GW2_AUTO_CLICK_LOGIN` (default off). 81 tests pass, ruff
  clean.

## 0d33461 — Refactored GUI design: theme, filter, sidebar, Settings cards (2026-12-01)

Jerry's refactored design for the main window and Settings dialog,
folded in as-is (files supplied by him). New module
`src/gw2_alt_gui/gui/theme.py`: one palette-derived colour set and one
stylesheet, so the launcher follows the desktop's light/dark scheme
instead of forcing its own; only the green/amber/blue/red accents are
fixed. Inputs (line edits, spin boxes, combos, check boxes) are left
native on purpose — styling their box model through QSS drops Qt's
native arrows and indicators.

- **Main window** (`gui/main_window.py`, rewritten): filter box +
  Add account in the header, live summary ("N accounts · M running ·
  K queued") under the title, action sidebar as a card
  (232–300 px, Launch / Windows / Maintenance sections, 38 px rows),
  footer with hint/selection info and Select all / Running / Clear
  quick-selects. Status is a coloured dot (green running, amber
  queued, blue mounted, muted stopped) painted by a custom delegate,
  which also elides long text and keeps the 38 px row height through
  the 2-second refresh. Columns: Account stretches, Status / Last
  launched are Fixed, sized from the font in `_fit_columns`
  ("Running (Configure)" + dot + padding, "59 minutes ago" + padding)
  — no Stretch on Last launched, no hard-coded pixel widths. The
  Last launched cell is still relative-only; the absolute time lives
  in the tooltips, unchanged. The splitter handle is a 12 px invisible
  gutter, stretch factors (list 1, sidebar 0). All handlers, the menu
  bar, the log window, double-click-to-focus, and the Wayland warning
  are unchanged behaviourally (verified by diff: every handler body
  identical modulo whitespace).
- **Filter**: substring match on the account name (case-insensitive).
  Hidden rows are deselected immediately, and Select all / Running
  act on visible rows only, so a bulk action can never hit an account
  the user cannot see. Launching uses the current selection, which
  can only ever contain visible rows.
- **Settings dialog** (`gui/dialog.py`, rewritten): options grouped
  into cards by section, fixed control widths (text 300 / aspect 150
  / number 110, 32 px inputs), restart options shown as a badge
  instead of "(restart)" in the label. A `_NoWheelUnlessFocused`
  event filter stops the mouse wheel silently editing a spin box or
  combo the cursor passes over inside the scroll area. The save path
  (read / validate / write / reload into the running launcher) is
  unchanged — `_read_row`, `_formatted`, `_plain`, `_save` identical
  modulo whitespace.
- **Superseded layout work removed, not kept in parallel**: the
  `_PaddedItemDelegate` + 16 px buffer, `ACTIONS_PANEL_MAX_WIDTH`,
  all-`ResizeToContents` columns, and the 6 px splitter handle from
  the layout-scaling fixes are gone, replaced by the delegate +
  `_fit_columns` + sidebar cap above. Buttons are no longer fixed at
  `BUTTON_HEIGHT` (30 px); heights come from the theme stylesheet
  (34 px min-height, 26 px for link buttons). The old status bar is
  gone — its summary lives in the header now. `status_summary()` in
  `queue.py` and `BUTTON_HEIGHT` in `constants.py` are unreferenced
  after this change and left in place.
- The embedded screenshot in the README still shows the
  pre-redesign UI and needs a fresh CachyOS capture.
- 55 tests pass, ruff clean. The GUI is verified by compile + ruff +
  diff review only — it is not importable headlessly in this sandbox
  (no Qt EGL libs), so the new layout still needs one look on
  CachyOS.

## 73f8c65 — Identify the game window by process cmdline, not size; hunt for the life of the game (2026-12-01)

Root cause, confirmed live by Jerry: the login window itself is
fixed-size — `xprop` reports minimum 1120x976 AND maximum 1120x976 —
so the old `_is_game_window()` heuristic (min==max = patcher, skip)
rejected the real game window every time. The window appeared ~3-5 s
after launch, well inside the hunt, so this was never a timing
problem; xdotool found the window on every poll and the supervisor
skipped it, with nothing in the log to show for it.

- **Game vs patcher is now decided by the owning process's cmdline.**
  `_is_game_window()` reads `/proc/<window-pid>/cmdline` and accepts
  the window iff it names the game exe (`Gw2-64.exe`,
  case-insensitive). The patcher is a different wine process
  (`Gw2.exe`), so the cmdline discriminates them; size cannot. Only
  the window PID's own cmdline is checked — patcher and game are
  siblings under the same Proton/umu tree, so ancestor cmdlines are
  shared and don't discriminate. An unreadable cmdline, or one
  naming no `.exe`, never skips the window: skipping a real game
  window is the failure; accepting a patcher only risks a cosmetic
  rename, which is logged and harmless.
- **The hunt has no time cap any more.** The old loop ran 36 x 5 s =
  180 s and then never looked for a window again while the game kept
  running. It now polls for as long as the game process is alive;
  once the window is found and rename + placement are done, it idles (sleep + proc check) until
  exit. The retry-once-on-nonzero-exit structure, pid-file
  behaviour, and rename/placement-once-per-attempt are unchanged.
- **The silence is gone.** A first-sighting line (`Found game window
  <wid> for <name>.`) goes to the terminal AND `<name>.log` via
  `sup_log`; a skipped window logs once per attempt with the wid and
  the cmdline exe it runs (`Skipped non-game window ...: process
  runs Gw2.exe (not Gw2-64.exe).`); an ancestry miss logs once per
  attempt with wid/pid/target pid; and the "xdotool never saw a
  window" warning now goes through `sup_log` instead of a bare
  `print`, so it lands in the file too.
- Tests: new `tests/test_supervisor.py` (cmdline parsing on fake
  bytes, match / case-insensitive match / patcher / unreadable) — 55 tests pass, ruff clean.

## 874495c — Compact Last Launched column to relative time only (2026-12-01)

The three columns still filled ~50% of the screen after the layout
fixes, and the width was content width: every Last Launched cell
rendered the relative time PLUS the absolute timestamp, e.g.
"3 hours ago (11/30/26, 3:39 PM)" — ~235 px at the widest, against
~130 px for Status ("Running (Configure)") and ~120 px for Account
Name (header-dominated). Measured with DejaVu Sans 13 px, before
~520 px total, after ~390 px.

- The cell shows the relative time only now: "just now",
  "3 hours ago", "2 days ago", "Never"
  (`tracking.format_last_launched`). The stamp building moved into
  `format_last_launched_absolute()` ("11/30/26, 3:39 PM", None when
  never launched), reused by the tooltips.
- The exact time lives in the tooltips instead: the Status-column
  tooltip keeps its placement line and gains the absolute time as a
  second line ("Window: 1920x1080+0+0\nLast launched: 11/30/26,
  3:39 PM"), and hovering the Last Launched cell shows it too.
- No panel constraint added: after the shortening the columns are
  ~390 px of genuine content, and the panel stretching past that is
  empty space at the tree's right edge by design (splitter stretch
  factors from `76ef6f2`). Capping the list widget would strand dead
  space in the window — the actions panel is capped at 240 px, so
  spare width would have nowhere to go. No column mode changed
  (all three stay `ResizeToContents`), the 16 px buffer stays, the
  `.launched` stamp data and its write/read rules are untouched —
  display only.
- Tests: `tests/test_tracking.py` updated to the relative-only cell
  text, plus a test that the cell contains no parenthesis and one
  for the absolute stamp format. README Last Launched line updated.

## aadb3b8 — Layout scaling fixes: cap actions panel, buffer auto-sized columns, draggable splitter (2026-12-01)

Three window-scaling complaints from Jerry running the merged main
on CachyOS, all in `gui/main_window.py`:

- **Right-side buttons no longer stretch with the window.** The
  actions panel now has a maximum width of 240 px
  (`ACTIONS_PANEL_MAX_WIDTH`): widest button label "Configure (first
  login)" measures ~139 px in DejaVu Sans 10pt (a wide metric) +
  5 px button padding each side + ~4 px frame + ~11 px group-box
  margin each side + 10 px panel margin ≈ 185 px, rounded up to 240
  for larger fonts / HiDPI rounding. Buttons stay full panel width
  *within* the capped panel. Splitter stretch factors are now
  (tree 1, actions 0), so extra window width goes to the list.
- **Auto-sized columns get breathing room.** Status was hugging its
  text. A `_PaddedItemDelegate` now adds 16 px
  (`TREE_COLUMN_BUFFER_PX`) to every cell's size hint — the buffer
  lives in the size hint ResizeToContents measures, so it survives
  the 2-second status refresh and every content change with no
  widths re-applied by hand. The header gets 8 px per side via
  `QHeaderView::section` stylesheet padding, which feeds the
  header's section size hint the same way. No hard-coded column
  widths anywhere.
- **Last Launched no longer eats the spare width, and the divider
  is draggable again.** Column 2 changed from `Stretch` to
  `ResizeToContents` (sized to its longest "x ago (date, time)"
  string + the same buffer), so leftover space sits empty at the
  tree's right edge instead of inside the column. The splitter
  handle is now 6 px wide (Qt's 1 px default is near-impossible to
  grab — the likely reason the panel felt frozen), with opaque
  resize and `childrenCollapsible` off so neither panel can be
  dragged away to nothing. The actions panel's floor is its
  content-derived minimum (~190 px), which is what the divider
  stops at on that side; initial split is [800, 240].
- 45 tests pass, ruff clean.

## aa6d582 — Login-click follow-ups: supervisor lines to per-account log, auto-sized columns (2026-12-01)

Two small fixes, landed ahead of the auto-click feature:

- **Supervisor messages now reach the per-account log.** New
  `sup_log()` helper in `supervisor.py` prints AND appends to
  `<name>.log` (append-only, never truncates, never raises). The
  GUI Log window still only shows GUI-process events — supervisor
  messages cannot appear there; README says so.
- **Account-list columns auto-size.** The Account Name column used
  `Stretch` plus fixed 200/250 px Status / Last Launched columns, so
  the name column ate all the extra width. At this commit Account
  Name and Status are `ResizeToContents` and Last Launched is
  `Stretch`, so the leftover width goes to the date column. (The
  next commit, `76ef6f2`, changed Last Launched to
  `ResizeToContents` too — the Stretch left a giant gap inside the
  column.)
- 45 tests pass, ruff clean.

## 021ea9e — Remove Delay (s) field from the UI; delay comes from config only (2026-12-01)

- The Launch-panel Delay (s) field is gone: it was only a per-batch
  override of `GW2_LAUNCH_DELAY`, and the delay now comes from
  `config.sh` alone. Run always passes `GW2Launcher.launch_delay`
  (`GW2_LAUNCH_DELAY`, default 5, clamped >= 0) to the queue.
  Change the delay in Config → Settings or by editing `config.sh`;
  a Settings save still reloads it into the running launcher with
  no restart.
- Deleted `delay_input` (the QLineEdit) and `sync_delay_field()` from
  the main window, and the re-sync call in the Settings dialog's save
  path. `enqueue_launches()` and the queue worker are unchanged — the
  caller now always passes the config value.
- Wording updated in `CONFIG_DEFAULT_COMMENTS`, the Settings-dialog
  help text for `GW2_LAUNCH_DELAY`, the `load_settings` comment, and
  the README queued-launching paragraph. The fork entry below still
  describes the field as it used to work; that is history.
- Tests: new `tests/test_launcher.py` — `launch_delay` tracks
  `GW2_LAUNCH_DELAY` (custom value, 5.0 default, negative clamped
  to 0, garbage falls back to 5.0). 45 tests pass, ruff clean.

## 1fbae5b — README: uv is recommended, not the only way to run; drop old-code language (2026-11-30)

- uv is the recommended path, but any Python 3.11+ environment with
  PySide6 works (`pip install -e .`, then `gw2-alt-gui` or
  `python -m gw2_alt_gui`). Removed the "only entry point" claim and
  the notes about the old script / Tkinter fallback; same cleanup in
  the CHANGES.md UV-refactor section below. No code change.

## e679048 — Fix Settings booleans: unchecking a checkbox now records a change (2026-12-01)

- `format_option_value()` formatted every bool as `"1"` because the
  dialog passes plain values as the strings `"1"`/`"0"` and `"0"` is
  truthy in Python, so unchecking a non-optional bool
  (`WINEESYNC`, `WINEFSYNC`, `WINE_LARGE_ADDRESS_AWARE`,
  `__GL_SHADER_DISK_CACHE` / `__GL_SHADER_DISK_CACHE_SKIP_CLEANUP`,
  `GW2_DISABLE_WAYLAND_WARNING`) silently recorded no change.
  String values are now interpreted explicitly. Adds a regression
  test. 43 tests pass, ruff clean.
- This fixes the issue the refactor entry below used to list as a
  known latent issue "deliberately not fixed here".

## a10fb8c — Verify UV refactor: no-Tkinter regression test, README xprop + Tk note (2026-12-01)

- Adds the `test_no_tkinter_references` test the refactor brief
  required (it was missing: 41 tests, none of them grep-level).
  Fixes two README gaps found on re-verification: xprop was a
  requirement but unlisted, and the Tkinter-fallback removal had no
  one-line note. Corrects the CHANGES.md claim that the README "no
  longer references Tkinter".
- Independent re-verification of `0c2c19d`, all passing: `uv lock
  --check` + `uv sync` clean; 42 pytest pass, ruff check clean,
  compileall clean; `gw2-alt-gui --help` exits 0; supervisor dispatch
  needs no Qt. AST inventory old-vs-new: only Tk-only names dropped
  (`GW2TkWindow`, `SettingsDialogTk`, `_ToolTip`, `_cancel`/`_hide`/
  `_show`, `create_widgets`, `get_selected_list`);
  `reload_launcher_config` moved to `GW2Window.reload_config()`;
  `get_monitors`, `update_batch_worker`, `is_valid_account_name` all
  verified live and kept. Generated `config.sh` tail byte-identical
  old vs new. No `tkinter`/`USE_PYSIDE`/`--tk`/`Tk` references in
  `src/` or README (one deliberate capital-T "Tkinter" in the README
  removal note).

## c365738 — Refactor gw2-alt-gui into a uv project with modules; drop Tkinter fallback (2026-12-01)

Single 3,166-line `gw2-alt-gui.py` becomes the `gw2_alt_gui` package
under `src/`, with declarative `pyproject.toml` + `uv.lock` and a
`gw2-alt-gui` console script. No behaviour change for valid accounts
on a working setup; the entry point and the code layout change,
everything the launcher does does not.

### UV project

- `pyproject.toml` (declarative): `[project]` name `gw2-alt-gui`,
  `requires-python >=3.11`, dependency `PySide6`,
  `[project.scripts] gw2-alt-gui = "gw2_alt_gui.__main__:main"`,
  hatchling build, `[tool.ruff]` + `[tool.pytest.ini_options]`;
  `uv.lock` committed; `.python-version` pins 3.12; `.gitignore` covers
  `.venv/`, `__pycache__/`, `*.pyc`.
- Entry point: run `uv sync && uv run gw2-alt-gui` (or
  `uv run python -m gw2_alt_gui`). Any Python 3.11+ environment with
  PySide6 installed works too (`pip install -e .`, then `gw2-alt-gui`).
  The launch queue spawns supervisors as
  `python -m gw2_alt_gui --supervisor <name>` instead of re-execing a
  script path, so it works from the installed console script too.
- `__main__.py` dispatches `--supervisor` before importing Qt, so the
  supervisor process imports no GUI toolkit at all. `--help`
  prints usage and exits 0 without touching a display.

### Modules (`src/gw2_alt_gui/`, src layout)

- `constants.py` — paths, `BUTTON_HEIGHT`, `DEBUG`.
- `events.py` — in-memory event log.
- `proc.py` — subprocess wrappers with DEBUG logging.
- `safety.py` — account-name validation, `ExclusiveLock`,
  `safe_unmount`, `backup_existing`, memory-limit command.
- `config.py` — config defaults, Settings option table, `load_config`,
  `settings.json` load/save, shell quoting, Lutris import. It never
  imports Qt: the Lutris prompt goes through `ensure_config_exists()`
  callbacks supplied by `__main__`, and the Settings-save reload moved
  to `GW2Window.reload_config()` (it builds a `GW2Launcher`, which
  `config.py` cannot import without a cycle).
- `launcher.py` — `GW2Launcher` + `get_drive` / `get_game_exe`.
- `supervisor.py` — `supervisor_main`, `_is_game_window`.
- `queue.py` — launch queue + worker, Configure markers, status helpers,
  `update_batch_worker`.
- `placement.py` — window placement capture/apply.
- `tracking.py` — last-launched record/read/format.
- `windows.py` — xdotool helpers, `get_monitors`, grid layout.
- `gui/dialog.py` — Qt `SettingsDialog` only.
- `gui/main_window.py` — Qt `GW2Window` only.
- `tests/` — pytest smoke tests that run with no display and no game
  (validation, shell-quote round-trip, defaults single-source, geometry
  parsing, last-launched formatting). 41 tests pass, ruff clean.

### Removed

- **GUI is Qt (PySide6) only:** PySide6 is the only GUI and a hard
  dependency.
- **Duplicated config defaults removed:** `CONFIG_TAIL_DEFAULTS` listed
  the same five options as `CONFIG_DEFAULTS` with a comment begging to
  keep them in sync. One list is now the source of truth;
  `CONFIG_TAIL_NAMES` holds only the tail option *names*, and
  `_config_tail_lines()` renders their values from `CONFIG_DEFAULTS`.
  Generated `config.sh` output is byte-identical.
- **`reload_launcher_config()` removed from `config.py`** (moved, not
  dropped): it built a `GW2Launcher`, which would have made `config.py`
  import `launcher.py` while `launcher.py` reads config paths — a cycle.
  The same code now lives as `GW2Window.reload_config()`.

### Kept, verified live (not dead code)

- `get_monitors()` — called by `perform_grid_layout()`; kept in
  `windows.py`.
- `update_batch_worker()` — called by both GUIs' Update action; kept in
  `queue.py`.
- `is_valid_account_name()` — called by `GW2Launcher.list_accounts()`
  to skip planted bad names; kept in `safety.py`.
- `check_reqs()` — called at GUI startup and supervisor startup; kept.
- Lutris auto-detect, all safety fixes, queued launching, placement,
  last-launched, event log, menu bar, Settings dialog, grid layout,
  config auto-append, memory limits, `_addons` support, retry-once.
- `settings.json` filename and `config.sh` format unchanged, so
  Jerry's existing placement data and config keep working.

## 46cca28 — Fork gw2-alt-gui: safety fixes, queued launching, placement, last-launched, redesigned UI, config-first settings (2026-11-30)

One squashed commit of all fork work on top of upstream `d286f79`
(nunya83/gw2-alt-gui). Built 2026-11-25 from nunya83/gw2-alt-gui @
`d286f79` and Iiridayn/gw2-linux-multibox-launcher (506-line
`gw2-alt.sh`); the fix plan and audit it implements live at
`~/workspace/goals/gw2-multi-alt-launcher-fixed-copy/files/fix-plan.md`
and `~/workspace/gw2-alt-gui-audit.md`. READMEs, LICENSE, images, and
upstream attribution are preserved as-is, except a short "fixed copy"
note added to `gw2-alt-gui/README.md`. No behaviour change for valid
account names on a working X11 setup other than the safety checks;
the GUI layout, Lutris import, and Configure/Run/Update flows are
unchanged (at this commit).

### Safety fixes vs upstream (`gw2-alt-gui.py`)

- Account-name validation: new `validate_account_name()` /
  `is_valid_account_name()`, `^[A-Za-z0-9_-]+$`, reject leading `-`,
  empty, `..`, `/`, whitespace. Enforced at every entry point (Add
  Account prompt in both Qt and Tk, `create_account_marker`,
  `rename_account`, `delete_account`, `setup_account`,
  `cleanup_account`, `close_account`, `kill_account`,
  `run_exclusive`, `supervisor_main`, `activate_window`,
  `launch_batch_worker`). `list_accounts()` skips on-disk `*.dat`
  stems that fail validation, so a planted bad name can never flow
  into path/xdotool operations. All `xdotool search --name "Guild
  Wars 2 - {name}"` calls use `re.escape(name)`; the supervisor's
  window search already used `--pid` ancestry and keeps doing so.
- Exclusive-mode lockfile: new `ExclusiveLock`
  (`using_base_install.lock`, same name as upstream), created with
  `O_EXCL`, records the holder pid, reclaims a lock whose pid is
  dead, refuses a second concurrent Configure/Update, released only
  by its holder. `run_exclusive()` acquires the lock and refuses
  while the account is running in an overlay (pid file present or
  mountpoint live).
- Supervisor guaranteed cleanup: `supervisor_main` rewritten with
  SIGTERM/SIGINT handlers raising `_SupervisorShutdown`,
  `try/finally`, and an `atexit` backstop (guarded so cleanup runs
  exactly once). Cleanup order: terminate the game process if alive
  → `wineserver -k` → `cleanup_account()` (unmount, verified) →
  remove pid file. New `safe_unmount()`: normal `fusermount -u`,
  lazy `-uz` fallback, returns True only once the path is no longer
  a mountpoint. `cleanup_account()` now runs `wineserver -k` first,
  raises instead of silently deleting when the unmount fails, and
  deletes upper/work dirs only after a verified unmount (orphaned
  upper/work dirs without a mountpoint are still removed). A setup
  failure after a successful mount unmounts before `.err` is
  written.
- Safe `.bak` handling in `run_exclusive`: split into a locking
  wrapper + `_run_exclusive_locked()`; stranded `Local.dat.bak` /
  `GFXSettings.*.bak` are moved to a timestamped backup via
  `backup_existing()` — never overwritten. Whole swap+run wrapped in
  `try/finally` (`_restore_exclusive_files`) so any failure restores
  the real files; restore moves them back (`shutil.move`), never
  copies, so no stale `.bak` accumulates. Retry-once on nonzero game
  exit (upstream behaviour) added here too.
- Startup checks: `check_reqs()` is now actually called — at GUI
  startup (both Qt and Tk windows) and at supervisor startup. It
  also checks the wine binary and gives install hints in its error
  messages. Wayland: GUI warns at startup on a Wayland session; the
  supervisor warns if xdotool never sees a game window during the
  run, with the decisive pre-flight command. (Session type alone is
  not treated as decisive.)
- Restored upstream features: per-account RAM caps —
  `load_config()` now reads `GW2_MEMORY_MAX` / `GW2_MEMORY_HIGH` /
  `GW2_MEMORY_SWAP` from `config.sh`;
  `build_memory_limit_cmd()` builds the `systemd-run --user --scope`
  prefix (with a clear warning when the cgroup memory controller is
  not delegated); the supervisor launches wine under it. `_addons`
  overlay support in `setup_account()`: `data_dir/_addons` is copied
  into the overlay's `.../Guild Wars 2/addons/`. Retry-once on
  nonzero game exit in both `run_exclusive()` and the supervisor
  launch loop. Launcher-vs-game window distinction: new
  `_is_game_window()` checks `WM_NORMAL_HINTS` via `xprop`
  (fixed-size min==max = launcher/patcher, skipped) in the
  supervisor's window hunt.
- Smaller items: `USER` env — new `current_username()` (getpass →
  `$USER`/`$LOGNAME` → home-dir name), all `os.environ['USER']` uses
  replaced. `save_settings()` is atomic (write temp + `os.replace`).
  `kill_account()` runs `wineserver -k` for the overlay after
  SIGTERM. `launch_batch_worker()` preserves the `--tk` flag when
  re-execing the supervisor. Clear error when the template GFX file
  is missing (instead of a bare `FileNotFoundError` from
  `shutil.copy`). Stale mountpoint dir treated as not-mounted:
  `setup_account()` moves a non-mounted runtime dir aside
  (timestamped) instead of copying files into a plain directory;
  `poll_status()` (both UIs) reports "Mounted (Idle)" only when the
  path is actually a mountpoint. Supervisor always writes the pid
  file once the game process exists (wine pid immediately, replaced
  by the real game pid when found), even if the window never
  appears.

### Safety fixes vs upstream (`gw2-alt.sh`)

- Validate and quote `$1`: new `validate_name()`, same character
  class as the GUI plus the pre-existing "may not start with `_`"
  rule. Called in the main dispatch loop (replacing the old `_`-only
  check) and at the top of `setup()`, `runexclusive()`, `run()`, and
  `remove()` (defense in depth — `remove()` is also called from
  `run()`'s timeout path). All `$1` uses were already quoted; none
  are now unvalidated.
- Drive mismatch refuses: the `rm -r "$GW2_ALT_RUNTIME_DIR"` on drive
  mismatch is gone; the script now refuses with instructions and
  exits 1, leaving the runtime dir intact.
- Trap in `run()`: new `_run_interrupted()` — `wineserver -k`, drop
  the pid file, `remove()` the overlay. Installed as an INT/TERM trap
  at the top of `run()`, cleared on normal exit — matching
  `runexclusive`'s existing trap.
- `.bak` timestamped-backup rule: `runexclusive()` moves a
  pre-existing `Local.dat.bak` to a timestamped backup before staging,
  and restores with `mv` instead of `cp` so no stale `.bak`
  accumulates.
- `setname` timeout: `setname()` now gives up after 120 s
  (overridable via `GW2_ALT_SETNAME_TIMEOUT`, for tests) with a
  warning that names the Wayland-driver possibility, instead of
  looping forever.
- `list()` handles names with spaces: rewritten without `xargs` —
  globs `*.dat` (nullglob + nocaseglob), one name per line through
  `sort | paste`.
- Also: `GW2_WINE_USER` falls back to `id -un` when `$USER` is
  unset. Exclusive lockfile: a lock whose pid is dead is now
  reclaimed as stale instead of blocking forever (same rule as the
  GUI lock).

### Queued launching, event log, config flags

- `GW2_MAX_CLIENTS` (config.sh, default 4): max game clients running
  at once. Read as an int in `load_config`, clamped to >= 1, default
  4 when missing or invalid. Written into the default config and the
  Lutris import output.
- Queued multi-launch: Run appends the selected accounts to a shared
  queue served by a single worker thread; the worker starts the next
  supervisor only when fewer than `GW2_MAX_CLIENTS` supervisors are
  alive, keeping the launch delay between starts. A slot frees when a
  supervisor process exits (closed, crashed, or setup-failed). Run
  while a queue is draining appends to it; already-queued/running
  accounts are skipped. New "Stop Queue" button clears pending
  launches (running games are left alone). Queued accounts show
  "Queued" in the list. Queue applies to Run only; Configure stays
  exclusive, Update unchanged.
- `GW2_DISABLE_WAYLAND_WARNING` (config.sh, default "0"): set to "1"
  to hide the Wayland/xdotool warning at startup (both Qt and Tk).
- Event logger (replaces the transient-popup idea): a "Log" button in
  the toolbar opens a non-modal, scrollable, live-updating log window
  with timestamped events — launches, supervisor exits, close/kill/
  cleanup, configure, update, add/rename/delete, grid layout, queue
  events. In-memory session log.
- Help removed: Help button, both `show_help` methods, and
  `HELP_TEXT`.
- Delete confirmation: already present in both GUIs (Qt `QMessageBox`
  question, Tk `askyesno`) — verified, no change needed.

### Placement, last-launched, UI redesign, config-first

- Per-account window placement: Capture Placement saves the running
  game window's position/size; it is restored on the next launch.
  Placement lives in a per-item tooltip (Qt) / the status bar (Tk),
  not in the Status cell.
- Skip 0-byte `.dat` markers when staging `Local.dat`: a fresh
  account's 0-byte marker used to be copied over as a 0-byte
  `Local.dat`, which the game cannot open ("unable to open archive
  file"). Both staging sites (Configure and Run) now copy only when
  the `.dat` exists AND is non-empty, so a fresh account starts with
  no `Local.dat` and the typer-free manual login saves a real one back
  on close.
- Last-launched tracking: the supervisor writes
  `~/.cache/gw2alts/<name>.launched` (ISO-8601 UTC) only after the
  game window is renamed to `Guild Wars 2 - <name>` AND a follow-up
  search finds that window alive under the new name. Configure,
  spawn-only, and stuck-on-Initializing launches do not count.
  Displayed as relative time floored to the nearest unit ("just now",
  "N minute(s)/hour(s)/day(s) ago") plus "(MM/DD/YY, h:MM AM/PM)"
  local time, or "Never". Rename moves the stamp, delete removes it.
- Status: Configure runs show "Running (Configure)" instead of
  "Stopped" (module-level `_CONFIGURING` set + lock, cleared in
  `run_blocking`'s finally); Run still shows "Running", queued
  accounts "Queued".
- UI audit + redesign: 980x560 window (min 780x430) in both GUIs;
  toolbar grouped by task with separators and tooltips; action panel
  split into titled Launch / Maintenance groups; plain-language labels
  ("Configure (first login)", "Update game files", "Close window",
  "Force quit", "Unmount overlays", "Delay (s):"); Status 200px /
  Last Launched 250px columns; double-click hint under the list; live
  status bar ("N accounts · M running · K queued" + selected account's
  saved placement); log window monospace with Clear + Close.
- Button standardization: every button 30px high in both GUIs,
  uniform width per container (panel buttons full width, toolbar row
  shared equally).
- Grid Layout screen/aspect-ratio moved to config.sh:
  `GW2_GRID_SCREEN` (default 0) and `GW2_GRID_AR` (default "16:9");
  the controls were removed from both GUIs; Grid Layout reads config.
- Config auto-append: missing known `GW2_*` exports are appended
  with defaults under a "# Options added by the launcher" header at
  startup and on Lutris import. Existing values — even non-default —
  and comments are preserved byte-for-byte; commented-out lines count
  as present; a second run appends nothing.
- Settings dialog: one row per `config.sh` option (29 rows: Launcher
  / Grid layout / Memory limits / Wine environment /
  Lutris-GPU-optional), config.sh path shown in the header; checkbox
  for booleans, spinbox for integers, decimal spinbox for the launch
  delay, editable dropdown for the aspect ratio, text for
  paths/commands/flags. Save writes changed values to `config.sh` on
  disk (live line updated in place, commented line replaced in place,
  missing line appended, values shell-quoted so paths with spaces
  round-trip), reloads into the running launcher with no restart, and
  logs option names only, never values. Cancel discards. Validation:
  `GW2_MAX_CLIENTS` >= 1, `GW2_GRID_SCREEN` >= 0, aspect ratio must
  match N:M, flags reject `/` and newlines. Only
  `GW2_DISABLE_WAYLAND_WARNING` is labelled "takes effect on next
  restart". Both GUIs widened to 1080x560 (min 980x430). The Delay
  field is not in the dialog.
- Menu bar: the top toolbar row is replaced by a menu bar (Qt
  `QMenuBar` / Tk `Menu`) with dropdown groups Account (Add Account /
  Rename / Delete), Placement (Capture Placement / Clear Placement),
  Config (Settings / Edit Config), View (Refresh / Log). Every item
  calls the same handler its button called. No keyboard shortcuts.
- Launch delay moved to config.sh as `GW2_LAUNCH_DELAY` (default
  "5"). The Launch-panel Delay field stays as a per-batch override
  only (initializes from config, never writes `config.sh`);
  `settings.json` `launch_delay` persistence removed — config.sh is
  the single source of truth. The field re-syncs after a Settings
  save. (The Delay field itself was removed later, `592e4d9`.)
- The auto-login typer and all keyring/credential functionality were
  built, then removed at the maintainer's direction — the launcher
  stores no passwords and types no credentials; first login is manual
  through Configure.

## Upstream base

- nunya83/gw2-alt-gui @ `d286f79` ("Updated Readme", 2026-03-20) and
  Iiridayn/gw2-linux-multibox-launcher — the code this fork started
  from. Upstream history (`d286f79`, `d6a6131`, `86625af`) is in the
  log below the fork commits.
