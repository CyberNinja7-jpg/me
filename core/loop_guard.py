"""Loop guard: stops an agent that repeats itself or keeps failing."""
import hashlib
import json
from collections import Counter, deque


class LoopGuard:
    """record() returns None, ("warn", message) or ("stop", reason)."""

    def __init__(self, warn_repeats=3, stop_repeats=5, stop_consecutive_failures=6, window=16):
        self.warn_repeats = warn_repeats
        self.stop_repeats = stop_repeats
        self.stop_failures = stop_consecutive_failures
        self.recent = deque(maxlen=window)
        self.consecutive_failures = 0

    @staticmethod
    def _sig(tool, args, observation):
        blob = json.dumps([tool, args, observation[:500]], sort_keys=True, default=str)
        return hashlib.sha1(blob.encode()).hexdigest()

    def record(self, tool, args, ok, observation):
        self.consecutive_failures = 0 if ok else self.consecutive_failures + 1
        sig = self._sig(tool, args, observation)
        self.recent.append(sig)
        repeats = Counter(self.recent)[sig]
        if repeats >= self.stop_repeats:
            return "stop", f"stuck in a loop: '{tool}' returned the same result {repeats} times"
        if self.consecutive_failures >= self.stop_failures:
            return "stop", f"{self.consecutive_failures} tool calls in a row failed"
        if repeats >= self.warn_repeats:
            return "warn", (f"You have called '{tool}' with the same arguments {repeats} times and got the same "
                            f"result. Change your approach (read the error, inspect other files, or finish).")
        if self.consecutive_failures >= 3:
            return "warn", "Several calls in a row failed. Re-read the errors and try a different approach."
        return None

    def reset(self):
        self.recent.clear()
        self.consecutive_failures = 0
