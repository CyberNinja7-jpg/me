"""Count tokens and enforce budgets."""
from config import settings


class TokenManager:
    """Cheap token estimation (about 4 characters per token) and context trimming."""

    def __init__(self, budget=None):
        self.budget = budget or settings.CONTEXT_TOKEN_BUDGET
        self.used = 0

    @staticmethod
    def estimate(text):
        return (len(text) + 3) // 4 if text else 0

    def count_messages(self, messages):
        return sum(self.estimate(m.get("content", "")) + 4 for m in messages)

    def truncate(self, text, max_tokens):
        limit = max(max_tokens, 1) * 4
        if len(text) <= limit:
            return text
        head = int(limit * 0.6)
        tail = limit - head
        return text[:head] + "\n...[truncated]...\n" + text[-tail:]

    def trim(self, messages, budget=None):
        """Keep the first message (the goal) plus as many recent messages as fit."""
        budget = budget or self.budget
        if not messages or self.count_messages(messages) <= budget:
            return list(messages)
        first = dict(messages[0])
        first["content"] = self.truncate(first["content"], budget // 3)
        rest = messages[1:]
        used = self.count_messages([first])
        kept = []
        for m in reversed(rest):
            cost = self.estimate(m.get("content", "")) + 4
            if used + cost > budget:
                break
            kept.append(m)
            used += cost
        kept.reverse()
        if not kept and rest:
            last = dict(rest[-1])
            last["content"] = self.truncate(last["content"], budget // 3)
            kept = [last]
        out = [first]
        if len(kept) < len(rest):
            out.append({"role": "user", "content": "[earlier steps omitted to save context]"})
        return out + kept

    def record(self, tokens):
        self.used += tokens
