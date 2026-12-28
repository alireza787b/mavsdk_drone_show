"""One short admission lock shared by native requests, transfers and the scheduler."""
import os
import threading

from .native_context import SelectedNativeContext
from .companion_software_sync import SoftwareCandidate


class NativeWorkAdmission:
    def __init__(self, process_boot_id=None):
        self.lock = threading.Lock()
        self.active = 0
        self.fenced = False
        self.formation_claim = None
        self.process_boot_id = process_boot_id
        self._pid = os.getpid()
        self.stop = None
        self.running = None
        self._selected = None

    def begin(self, *, request=False):
        with self.lock:
            if self.fenced or (request and self.process_boot_id is not None and self.running is None):
                return False
            self.active += 1
            return True

    def end(self):
        with self.lock:
            self.active -= 1

    def finish_pull(self, result):
        # A failed/cancelled storage operation may already have selected a row.
        # Publish only a completed pull's selection before releasing its admission.
        with self.lock:
            selected = result["selected"] if result is not None else None
            key = (selected["revision"], selected["digest"]) if selected else None
            if result is None or key != self._selected:
                self._selected = key if result and result["state"] in {"selected", "unchanged"} else None
            self.active -= 1

    def matches_candidate_locked(self, config, candidate):
        if self.process_boot_id is None:
            return candidate is None
        software = isinstance(candidate, SoftwareCandidate)
        context = candidate.context if software else candidate
        if (self._pid != os.getpid() or self.running is not config or config is None
                or (self.stop is not None and self.stop.is_set()) or not isinstance(context, SelectedNativeContext)):
            return False
        working = config.native_context
        return (context.process_boot_id == self.process_boot_id == working.process_boot_id
                and (context.hw_id, context.mode) == (working.hw_id, working.mode)
                and (context.revision, context.digest) == self._selected
                and (context == working if software else context.digest != working.digest))
