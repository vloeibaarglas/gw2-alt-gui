"""One Launch action: per-account launch plans turned into a batch.

The user presses a single Launch button. This module decides, from
on-disk state only (no network, no game), what each selected account
needs, so the user never has to pick a launch mode:

  ready          read-only (-shareArchive): no disk growth, any number
                 of accounts, the steady state.
  needs-refresh  writable launch under the copy-up tripwire, so the
                 client can patch its own Local.dat. The client stays
                 up as the session; nothing is launched twice. The
                 tripwire (not this module) is what guarantees the
                 ~94 GB archive is never duplicated into an overlay.
  not-set-up     refused: needs Configure (first login).
  holds-own-game-copy
                 refused until the leftover overlay copy of the game
                 archive (crash residue) is removed.

Anything that must happen to the SHARED base first — an interrupted
update, corrupt base state, or the tripwire's base-behind halt (the
client tried to patch the archive itself) — is reported as
``needs_update``: the caller updates the base once, then launches.
That is the whole answer to "allow patching without duplicating game
files per account": per-account patching is limited to the account's
own login file, and archive patching happens once, on the base.

Pure module: no Qt, no subprocesses. The launcher supplies the plan
for each account (``launcher.launch_plan``); the caller supplies which
accounts are already running or queued.
"""
from dataclasses import dataclass, field


@dataclass
class LaunchBatch:
    """Resolution of one Launch click."""
    # Names, in the order they should be started. Refresh launches
    # start first so a stale base is discovered before any read-only
    # client is spawned against it.
    refresh: list = field(default_factory=list)
    read_only: list = field(default_factory=list)
    # (name, LaunchPlan) pairs that cannot launch as things stand.
    not_set_up: list = field(default_factory=list)
    needs_reset: list = field(default_factory=list)
    # Names skipped because they are already running or queued.
    already_active: list = field(default_factory=list)
    # Why the shared base must be updated before anything launches,
    # or None. When set, refresh/read_only are still filled in so the
    # caller can resume the same batch after a successful update.
    needs_update: str | None = None
    plans: dict = field(default_factory=dict)

    @property
    def launchable(self):
        return list(self.refresh) + list(self.read_only)

    @property
    def count(self):
        """Accounts a Launch click would start (after any update or
        reset the batch asks for)."""
        return (len(self.refresh) + len(self.read_only)
                + len(self.needs_reset))

    def notes(self):
        """What the click will do beyond a plain launch, as short
        phrases ("3 will refresh login first")."""
        notes = []
        if self.needs_update is not None:
            notes.append("game update needed first")
        elif self.refresh:
            notes.append(f"{len(self.refresh)} will refresh login first")
        if self.needs_reset and self.needs_update is None:
            notes.append(f"{len(self.needs_reset)} need cleanup first")
        if self.not_set_up:
            notes.append(f"{len(self.not_set_up)} not set up")
        return notes

    def short_label(self):
        """Button text: always short enough for the sidebar."""
        n = self.count
        return "Launch selected" if n == 0 else f"Launch {n}"

    def hint(self):
        """The plan sentence shown under the button ("" when the
        click is a plain launch)."""
        notes = self.notes()
        if not notes:
            return ""
        text = "; ".join(notes)
        return text[0].upper() + text[1:] + "."

    def label(self):
        """Full one-line form: "Launch 21 (3 will refresh login
        first)" (event log, accessibility, tests)."""
        notes = self.notes()
        base = self.short_label()
        if self.count and notes:
            return f"{base} ({'; '.join(notes)})"
        return base

    def tooltip(self):
        """One line per account: what Launch will do and why."""
        lines = []
        if self.needs_update is not None:
            lines.append(f"Update needed first: {self.needs_update}")
        for name in self.refresh:
            lines.append(f"{name}: refresh login (writable launch) — "
                         f"{self.plans[name].why}")
        for name in self.read_only:
            lines.append(f"{name}: ready (read-only launch)")
        for name, plan in self.needs_reset:
            lines.append(f"{name}: {plan.why} — it will be removed "
                         "after you confirm")
        for name, plan in self.not_set_up:
            lines.append(f"{name}: not set up — {plan.why}")
        for name in self.already_active:
            lines.append(f"{name}: already running or queued")
        return "\n".join(lines)


def resolve_launch_batch(launcher, names, active=(), state=None,
                         force_refresh=False):
    """Resolve `names` into a LaunchBatch.

    `active` are names already running/queued (skipped, never
    relaunched). `state` is the BaseState to plan against (the
    launcher loads it when None; corrupt state then plans as
    "blocked", which asks for an update). `force_refresh` makes every
    launchable account a writable refresh — the "Refresh login"
    action for an account whose login failed ambiguously with a
    current stamp, where the plan alone would say read-only.
    """
    batch = LaunchBatch()
    active = set(active)
    base_behind = bool(state is not None and state.base_behind)
    for name in names:
        if name in active:
            batch.already_active.append(name)
            continue
        plan = launcher.launch_plan(name, state=state)
        batch.plans[name] = plan
        if plan.state == "blocked":
            # Corrupt state, interrupted update, unknown epoch: all
            # remedied by a successful Update on the base.
            if batch.needs_update is None:
                batch.needs_update = plan.why
            continue
        if plan.state == "not-set-up":
            batch.not_set_up.append((name, plan))
        elif plan.state == "holds-own-game-copy":
            batch.needs_reset.append((name, plan))
        elif plan.state == "needs-refresh" or force_refresh:
            batch.refresh.append(name)
        else:
            batch.read_only.append(name)
    if base_behind and batch.needs_update is None \
            and (batch.refresh or batch.read_only or batch.needs_reset):
        batch.needs_update = (
            "a refresh launch tried to patch the game archive inside "
            "its own overlay and was stopped so the archive would "
            "not be duplicated")
    return batch


def format_plan_lines(batch):
    """Event-log lines for the resolved plans (one per account)."""
    lines = []
    for name, plan in batch.plans.items():
        lines.append(plan.log_line(name))
    return lines
