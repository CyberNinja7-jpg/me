"""Discover and load plugins from plugins/installed/*.py.

A plugin is a Python file defining:
    NAME = "my_plugin"                      # optional
    def register(registry, agent): ...      # add tools with registry.register(...)
Files whose names start with "_" are ignored (see _example_plugin.py).
"""
import importlib.util
from pathlib import Path


class PluginManager:
    def __init__(self, plugin_dir=None):
        self.plugin_dir = Path(plugin_dir) if plugin_dir else Path(__file__).parent / "installed"
        self.loaded = {}
        self.errors = {}

    def discover(self):
        if not self.plugin_dir.is_dir():
            return []
        return sorted(p for p in self.plugin_dir.glob("*.py") if not p.name.startswith("_"))

    def load(self, path, registry, agent=None):
        path = Path(path)
        spec = importlib.util.spec_from_file_location(f"rahl_plugin_{path.stem}", path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        if not hasattr(module, "register"):
            raise AttributeError(f"{path.name} has no register(registry, agent) function")
        module.register(registry, agent)
        name = getattr(module, "NAME", path.stem)
        self.loaded[name] = path
        return name

    def load_all(self, registry, agent=None):
        for path in self.discover():
            try:
                self.load(path, registry, agent)
            except Exception as e:  # a broken plugin must never take the agent down
                self.errors[path.name] = f"{type(e).__name__}: {e}"
        return list(self.loaded)
