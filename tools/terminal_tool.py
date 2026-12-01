"""Tool wrapper around execution.terminal."""


class TerminalTool:
    def __init__(self, terminal):
        self.terminal = terminal

    def run_command(self, command, timeout=None):
        t = int(float(timeout)) if timeout else None
        return self.terminal.run(command, timeout=t).to_text()
