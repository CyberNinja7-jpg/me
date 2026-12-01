"""Desktop window (tkinter). Falls back with a clear message if tkinter is unavailable."""
import threading

try:
    import tkinter as tk
    from tkinter import scrolledtext
except Exception:  # pragma: no cover - depends on the platform
    tk = None


class DesktopApp:
    def __init__(self, agent):
        self.agent = agent

    @staticmethod
    def available():
        return tk is not None

    def run(self):
        if tk is None:
            raise RuntimeError("tkinter is not available here; use the CLI chat instead (python main.py)")
        root = tk.Tk()
        root.title("RAHL")
        log = scrolledtext.ScrolledText(root, width=100, height=30, state="disabled", wrap="word")
        log.pack(fill="both", expand=True, padx=6, pady=6)
        entry = tk.Entry(root)
        entry.pack(fill="x", padx=6, pady=(0, 6))
        busy = {"v": False}

        def write(text):
            def _do():
                log.configure(state="normal")
                log.insert("end", text + "\n")
                log.see("end")
                log.configure(state="disabled")
            root.after(0, _do)

        def on_event(kind, data):
            if kind == "plan":
                write("Plan: " + " | ".join(data["steps"]))
            elif kind == "tool":
                write(f"> {data['tool']} {str(data['args'])[:120]}")
            elif kind == "observation":
                first = (data["text"].strip().splitlines() or [""])[0][:120]
                write(f"   {'ok' if data['ok'] else 'FAILED'}: {first}")

        self.agent.set_event_handler(on_event)

        def work(goal):
            try:
                r = self.agent.run(goal)
                write(("DONE: " if r.success else "NOT FINISHED: ") + r.final)
            except Exception as e:
                write(f"Error: {e}")
            finally:
                busy["v"] = False

        def submit(_=None):
            goal = entry.get().strip()
            if not goal or busy["v"]:
                return
            entry.delete(0, "end")
            write(f"\nGoal: {goal}")
            busy["v"] = True
            threading.Thread(target=work, args=(goal,), daemon=True).start()

        entry.bind("<Return>", submit)
        tk.Button(root, text="Run", command=submit).pack(pady=(0, 6))
        write(f"RAHL ready. Workspace: {self.agent.workspace}")
        root.mainloop()
