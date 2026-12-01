"""Assemble and trim the context sent to the model."""
from brain.token_manager import TokenManager


class ContextManager:
    def __init__(self, system_prompt, token_manager=None, max_observation_chars=6000):
        self.system = system_prompt
        self.tokens = token_manager or TokenManager()
        self.max_observation_chars = max_observation_chars
        self.messages = []

    def add_user(self, text):
        self.messages.append({"role": "user", "content": text})

    def add_assistant(self, text):
        self.messages.append({"role": "assistant", "content": text or "(empty)"})

    def add_observation(self, tool, text, ok=True):
        text = str(text)
        if len(text) > self.max_observation_chars:
            half = self.max_observation_chars // 2
            text = text[:half] + "\n...[output truncated]...\n" + text[-half:]
        label = "Observation" if ok else "ERROR observation"
        self.add_user(f"{label} from {tool}:\n{text}")

    def build(self):
        """Return (system, messages) trimmed to budget with same-role messages merged."""
        trimmed = self.tokens.trim(self.messages)
        merged = []
        for m in trimmed:
            if merged and merged[-1]["role"] == m["role"]:
                merged[-1] = {"role": m["role"], "content": merged[-1]["content"] + "\n\n" + m["content"]}
            else:
                merged.append(dict(m))
        if merged and merged[0]["role"] != "user":
            merged.insert(0, {"role": "user", "content": "(start)"})
        return self.system, merged

    def token_count(self):
        return self.tokens.count_messages(self.messages)

    def summary(self):
        return f"{len(self.messages)} messages, ~{self.token_count()} tokens"
