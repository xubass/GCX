"""Bound concurrent project jobs. Only a single Gemini turn can be outstanding."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import secrets
import time

from .instance import FileLock
from .parallel import AutoLimit, DEFAULT_LIMIT, MAX_CONCURRENT
from .state import holding_instructions, queue_ready

DESKTOP_CALLS = {"tick", "autoConnect", "reconnect", "inspect", "bind", "connectChat"}


class Scheduler:
    """One controller thread owns admission decisions. Workers only update their own store."""

    def __init__(self, home):
        self.home = home
        self.limit = DEFAULT_LIMIT
        self.tuner = None
        self.desktop = ThreadPoolExecutor(max_workers=1, thread_name_prefix="gcx-gemini")
        self.codex = ThreadPoolExecutor(max_workers=MAX_CONCURRENT, thread_name_prefix="gcx-codex")
        self.admitted = {}  # project -> (job, lock)
        self.waiting = {}   # insertion order, independent of which project is visible
        self.gate = FileLock(home/"project-admission.lock")
        self.external = set()
        self.client = FileLock(home/"gemini-desktop.lock")
        self.identity = secrets.token_hex(10)
        self.owner = self.last = None
        self.chat_active = None
        self.chat_check = None
        self.work_check = None
        self.chat_linked = False
        self.live_chat_model = ""
        self.next_chat_check = 0
        self.cleanup = []
        self.stopping = False
        self.wake = lambda: None

    def set_limit(self, count):
        if count == "auto":
            if self.tuner is None:
                self.tuner = AutoLimit()
                self.limit = DEFAULT_LIMIT
            return
        if type(count) is not int or not 1 <= count <= MAX_CONCURRENT:
            raise ValueError("Choose a whole number from 1 to 32.")
        self.tuner = None
        self.limit = count

    @staticmethod
    def needs_slot(project, state):
        if state["phase"]=="queued" and getattr(project,"sync_read",None):
            return False
        if state["phase"] in {"running", "sending"}:
            return True
        return project.linked and (state["phase"]=="waiting" or (
            not state["paused"] and state["phase"] in {"queued","report","run"} and not holding_instructions(state)))

    def admit(self, states):
        for group in (self.waiting, self.admitted):
            for p in list(group):
                state = states[p]
                job = group[p] if group is self.waiting else group[p][0]
                if job != state["job"] or not self.needs_slot(p, state):
                    item = group.pop(p)
                    if group is self.admitted:
                        item[1].close()
        for p, state in states.items():
            if self.needs_slot(p, state) and p not in self.admitted:
                self.waiting.setdefault(p, state["job"])
        if self.tuner:
            self.limit = self.tuner.adjust(self.limit, len(self.admitted), bool(self.waiting))
        if not self.waiting or len(self.admitted)>=self.limit or not self.gate.acquire():
            return
        free = []
        occupied = 0
        try:
            # Also check GCX windows started independently by the CLI. Advisory
            # names on unlocked slots are ignored after a crash.
            self.external.clear()
            # Other windows may have larger limits. Check all existing leases,
            # but create only the slots we can use and allocate low numbers first.
            for n in reversed(range(MAX_CONCURRENT)):
                slot = FileLock(self.home/f"project-slot-{n}.lock")
                if n >= self.limit and not slot.path.exists():
                    continue
                if slot.acquire():
                    free.append(slot)
                else:
                    occupied += 1
                    self.external.add(Path(slot.owner()))
            for p in list(self.waiting):
                if not free or occupied >= self.limit:
                    break
                if self.overlaps(p):
                    continue
                free[-1].identify(p.store.key)
                self.admitted[p] = (self.waiting.pop(p), free.pop())
                occupied += 1
        finally:
            for slot in free:
                slot.close()
            self.gate.close()

    def overlaps(self, project):
        path = Path(project.store.key)
        occupied = self.external | {Path(p.store.key) for p in self.admitted}
        return any(path in other.parents or other in path.parents for other in occupied)

    def release_window(self, desktop):
        if desktop is not None:
            self.cleanup.append(self.desktop.submit(desktop.close))

    def desktop_busy(self, projects):
        # Project.poll can clear a completed handshake one pulse before
        # _schedule_desktop releases its lease. Do not race that transition.
        # Visiting the quota page can leave the editor without its model
        # picker just as a Codex report is ready. Keep it on the work chat.
        return self.client.handle is not None or bool(self.cleanup) or bool(self.admitted) or any(
            p.recovery_reason or p.chat_turn or (p.pending and p.pending[0] in DESKTOP_CALLS) for p in projects)

    def chat_status(self, connected, model=""):
        # The indicator describes the shared desktop, never a saved workspace
        # binding. A closed client must go grey even with old replies on disk.
        self.chat_linked = connected
        self.live_chat_model = model if connected else ""
        self.next_chat_check = time.monotonic()+5

    def _track(self, project, action, future):
        project.pending = (action, future)
        # Wake the controller on completion. Only the controller changes
        # project state or releases a desktop/slot lease.
        future.add_done_callback(lambda _: self.wake())

    def _start(self, project, action, fn, *args, passive=False):
        if not self.client.acquire():
            return
        if self.client.owner()!=self.identity:
            # A second console may have navigated since our previous tick.
            # Idle polling must never pull the desktop away from that console.
            if passive and self.last is not None:
                self.client.close()
                return
            self.client.identify(self.identity)
            self.last = None
        if action=="tick" and self.last is not project:
            project.restore = True
        self.owner = project
        self._track(project, action, self.desktop.submit(fn, *args))
        self.last = None if action=="connectChat" else project
        if self.chat_linked:
            self.chat_status(False)
            self.next_chat_check=0

    def _tick(self, p, state, *, passive=False):
        self._start(p, "tick", p.tick, state["chat"], self.admitted.get(p, (None,))[0],
                    passive=passive)
        if p.pending:
            p.poll_key=(state["job"],state["phase"])

    def _schedule_desktop(self, current, states, now, *, draining=False):
        if self.work_check:
            project, state, future = self.work_check
            if future.done():
                self.work_check = None
                self.client.close()
                if project is current:
                    project.finish_watch(state,future)
                    if project.linked:
                        self.last = project
                self.wake()
            return
        if self.chat_check:
            if self.chat_check.done():
                future,self.chat_check=self.chat_check,None
                self.client.close()
                try:
                    self.chat_status(*future.result())
                except Exception:
                    self.chat_status(False)
                self.wake()
            return
        # Hold the desktop from before a send through both matching reply samples.
        # This also serializes first-time handshakes and native window restoration.
        if self.chat_active:
            p,future=self.chat_active
            if future.done():
                self.chat_active=None
                self.client.close()
                p.finish_chat(future)
                self.wake()
            return
        self.cleanup = [f for f in self.cleanup if not f.done()]
        if self.cleanup:
            return
        if self.owner:
            p = self.owner
            if p.pending and p.pending[1] is not None and p.pending[0] in DESKTOP_CALLS:
                return
            if p.linked and not p.pending and (states[p]["phase"]=="waiting" or (p.await_status and not draining)):
                if now>=p.next_tick:
                    self._tick(p, states[p])
                return
            self.owner = None
            self.client.close()
            # Yield at least one event-loop iteration before re-acquiring.
            # Another console may already be queued on this desktop.
            return

        if draining:
            # Collect replies to existing requests. Never admit a new work step,
            # send a receipt or run a queued connection while preparing to exit.
            for p, state in states.items():
                if p.linked and state["phase"]=="waiting" and not p.pending:
                    if now>=p.next_tick:
                        self._tick(p, state)
                    return
            self._schedule_chat(states)
            return

        # Recovered turns take priority over switching the desktop to a new chat.
        for p in self.admitted:
            if states[p]["phase"]=="waiting" and not p.pending:
                if now>=p.next_tick:
                    self._tick(p, states[p])
                return
        for p in states:
            if p.pending and p.pending[1] is None and now>=p.retry_at:
                self._start(p, p.pending[0], p.operation)
                return

        for p, state in states.items():
            if p.pending or not p.linked:
                continue
            if now<p.retry_at:
                continue
            # A newly queued CLI request or a result can arrive while the
            # previous idle scan is finishing. Its delay belongs to that scan.
            if now<p.next_tick and p.poll_key==(state["job"],state["phase"]):
                continue
            if (p in self.admitted and state["phase"] in {"queued","report"}) or (
                    queue_ready(state) and not state["paused"]) or state.get("show_status"):
                self._tick(p, state)
                return
        # Ordinary replies use the same exclusive desktop lease but no Codex
        # slot. A running work step may finish while a chat is on screen.
        if self._schedule_chat(states):
            return
        # Observers run last, off the controller thread, without a Codex slot.
        if current.chat_mode and current.started and not current.pending and now>=self.next_chat_check:
            if self.client.acquire():
                self.chat_check=self.desktop.submit(current.inspect_chat_status)
                self.chat_check.add_done_callback(lambda _: self.wake())
            return
        if now>=current.next_watch and current.can_watch(states[current]):
            if self.client.acquire():
                state = states[current]
                future = self.desktop.submit(current.check_saved,state)
                self.work_check = current,state,future
                future.add_done_callback(lambda _: self.wake())
            return
        # No round-robin navigation of inactive chats. Keep the selected
        # conversation available for direct commands when there is no other work.
        if (current.linked and not current.chat_mode and not current.pending and now>=current.next_tick
                and not getattr(current,"sync_read",None)
                and current not in self.waiting and states[current]["phase"] not in {"run","running"}
                and not holding_instructions(states[current])):
            self._tick(current, states[current], passive=True)

    def _schedule_chat(self, states):
        for p in states:
            if not p.chat_turn:
                continue
            if self.client.acquire():
                self.client.identify(self.identity)
                self.last=None
                future=self.desktop.submit(p.converse)
                self.chat_active=p,future
                future.add_done_callback(lambda _: self.wake())
            return True
        return False

    def drain(self, current, states):
        self._schedule_desktop(current, states, time.monotonic(), draining=True)
        return (self.work_check or self.chat_check or self.chat_active or self.cleanup or
                any(p.chat_turn or (p.pending and p.pending[1] is not None)
                    or state["phase"] in {"running","sending"}
                    or (state["phase"]=="waiting" and p.linked and not p.pending)
                    for p,state in states.items()))

    def schedule(self, current, states):
        if self.stopping:
            return
        self.admit(states)
        for p, state in states.items():
            if p.pending:
                continue
            if p in self.admitted and state["phase"]=="run" and not state["paused"] and not p.await_status:
                self._track(p, "codex", self.codex.submit(p.router.run_step, state, p.stop))
        self._schedule_desktop(current, states, time.monotonic())

    def close(self, projects):
        self.stopping = True
        self.desktop.shutdown(wait=True)
        self.codex.shutdown(wait=True)
        try:
            for p in projects:
                if p.router.desktop is not None:
                    p.router.desktop.close()
        finally:
            for _, lock in self.admitted.values():
                lock.close()
            self.admitted.clear()
            self.client.close()
