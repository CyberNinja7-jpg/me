"""Example plugin. Copy to a name without a leading underscore (e.g. hello.py) to enable it."""
NAME = "example_hello"


def register(registry, agent):
    registry.register(
        "hello", lambda name="world": f"Hello, {name}!",
        "Example plugin tool: greet someone.", {"name": "who to greet"}, [], None)
