"""Dependency installation and deployment. Both need network and explicit approval.

The deployment command comes from configuration (RAHL_DEPLOY_COMMAND), never from the model.
"""
from config import settings


class DeployTool:
    def __init__(self, policy, terminal):
        self.policy = policy
        self.terminal = terminal

    def plan_install(self, path="."):
        """Commands needed to install the project's dependencies, detected from its manifest files."""
        base = self.policy.resolve_path(path)
        rel = self.policy.relative(base)
        prefix = "" if rel == "." else f"cd {rel} && "
        cmds = []
        if (base / "requirements.txt").exists():
            cmds.append(f"{prefix}python3 -m venv .venv && {prefix}.venv/bin/pip install -r requirements.txt")
        if (base / "package.json").exists():
            cmds.append(f"{prefix}npm {'ci' if (base / 'package-lock.json').exists() else 'install'}")
        if (base / "go.mod").exists():
            cmds.append(f"{prefix}go mod download")
        if (base / "Cargo.toml").exists():
            cmds.append(f"{prefix}cargo fetch")
        return cmds

    def install_dependencies(self, path="."):
        cmds = self.plan_install(path)
        if not cmds:
            return "No dependency manifest found (requirements.txt, package.json, go.mod, Cargo.toml)."
        out = []
        for c in cmds:
            r = self.terminal.run(c, timeout=600, network=True)
            out.append(f"$ {c}\n{r.to_text()}")
            if not r.ok:
                break
        return "\n\n".join(out)

    def deploy(self):
        cmd = settings.DEPLOY_COMMAND
        if not cmd:
            return "No deployment configured. Set RAHL_DEPLOY_COMMAND in .env."
        r = self.terminal.run(cmd, timeout=900, network=True)
        out = [f"$ {cmd}\n{r.to_text()}"]
        if r.ok and settings.DEPLOY_VERIFY_COMMAND:
            v = self.terminal.run(settings.DEPLOY_VERIFY_COMMAND, timeout=300, network=True)
            out.append(f"$ {settings.DEPLOY_VERIFY_COMMAND}\n{v.to_text()}")
            out.append("VERIFIED" if v.ok else "DEPLOYED BUT VERIFICATION FAILED")
        elif r.ok:
            out.append("DEPLOYED (no verification command configured, so success is unverified)")
        else:
            out.append("DEPLOYMENT FAILED")
        return "\n".join(out)
