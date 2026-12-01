"""Break a goal into ordered, trackable steps."""
from brain import prompts
from brain.response_engine import extract_json


class Planner:
    def __init__(self, router, max_steps=8):
        self.router = router
        self.max_steps = max_steps

    def plan(self, goal, extra=""):
        prompt = prompts.fill(prompts.PLAN_PROMPT, goal=goal, extra=extra)
        try:
            raw = self.router.engine("plan").ask(prompt)
        except Exception:
            return [goal]
        return self.parse(raw, goal)

    def parse(self, raw, goal):
        data = extract_json(raw)
        steps = None
        if isinstance(data, dict):
            steps = data.get("steps")
        if not isinstance(steps, list):
            steps = [ln.strip(" -*0123456789.)") for ln in str(raw).splitlines()
                     if ln.strip() and ln.strip()[0] in "-*0123456789"]
        steps = [str(s).strip() for s in (steps or []) if str(s).strip()]
        return steps[:self.max_steps] or [goal]
