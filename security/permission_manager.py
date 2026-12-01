"""Check actions against granted permissions."""
from config.permissions import PRESETS, Permission


class PermissionDenied(Exception):
    """Raised when an action needs a permission that was not granted."""


class PermissionManager:
    def __init__(self, granted=None, preset="standard"):
        if granted is None:
            granted = PRESETS.get(preset, PRESETS["readonly"])
        self._granted = set(granted)

    def has(self, permission):
        return Permission(permission) in self._granted

    def require(self, permission):
        permission = Permission(permission)
        if permission not in self._granted:
            raise PermissionDenied(
                f"permission '{permission.value}' is not granted "
                f"(granted: {', '.join(sorted(p.value for p in self._granted)) or 'none'})")

    def grant(self, permission):
        self._granted.add(Permission(permission))

    def revoke(self, permission):
        self._granted.discard(Permission(permission))

    def granted(self):
        return sorted(p.value for p in self._granted)

    def restricted(self, allowed):
        """A copy limited to the intersection of what is granted and what `allowed` lists (for specialist agents)."""
        return PermissionManager(granted=self._granted & {Permission(a) for a in allowed})
