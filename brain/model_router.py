"""Choose which model/engine handles a given kind of request."""
import threading

from brain.response_engine import ResponseEngine, build_provider
from brain.token_manager import TokenManager
from config import settings


class ModelRouter:
    """Maps task kinds (default, plan, code, fast) to engines sharing one provider."""

    def __init__(self, provider=None, default_model=None, fast_model=None, plan_model=None):
        self.provider = provider or build_provider()
        base = default_model or settings.MODEL_NAME
        self.models = {
            "default": base,
            "code": base,
            "plan": plan_model or settings.PLAN_MODEL or base,
            "fast": fast_model or settings.FAST_MODEL or base,
        }
        self.token_manager = TokenManager()
        self._engines = {}
        self._lock = threading.Lock()

    def engine(self, kind="default"):
        kind = kind if kind in self.models else "default"
        with self._lock:
            if kind not in self._engines:
                self._engines[kind] = ResponseEngine(
                    self.provider, self.models[kind], token_manager=self.token_manager)
            return self._engines[kind]

    def describe(self):
        return {"provider": self.provider.name, "models": dict(self.models),
                "tokens_used_estimate": self.token_manager.used}
