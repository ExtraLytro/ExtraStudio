"""The app's side of the splash screen (studio/splash.py, which runs as its own process).

Starts before Qt and numpy load, so this file must import nothing heavy. The splash is only
decoration: if it can't start or goes away, the app opens without it.
"""
import os
import subprocess
import sys
import threading


def command():
    if getattr(sys, "frozen", False):
        return [sys.executable, "--splash"]
    return [sys.executable, "-m", "studio", "--splash"]


class Splash:
    def __init__(self, args=None):
        self.shown = threading.Event()          # it's on screen
        self.leaving = threading.Event()        # it has begun to fade, or is gone
        self.process = None
        if sys.platform == "darwin" and args is None:   # would add a second icon to the Dock
            self.leaving.set()
            return
        try:
            self.process = subprocess.Popen(
                args or command(), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                cwd=os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
                if not getattr(sys, "frozen", False) else None)
        except OSError:
            self.leaving.set()
            return
        threading.Thread(target=self._listen, daemon=True).start()

    def _listen(self):
        try:
            if self.process.stdout.readline():  # "shown", or nothing when it has died
                self.shown.set()
                self.process.stdout.readline()  # "leaving"
        except (OSError, ValueError):
            pass
        self.leaving.set()

    def step(self, name, start, end, seconds):
        """Say what is loading now, where the ring goes from and to (0 to 1), and about how
        long that takes."""
        if self.process is None or self.process.stdin.closed:
            return
        try:
            self.process.stdin.write(f"{name}|{start}|{end}|{seconds}\n".encode())
            self.process.stdin.flush()
        except OSError:
            pass

    def finish(self):
        """Everything has loaded: the splash closes its ring and fades."""
        if self.process is None:
            return
        try:
            self.process.stdin.close()
        except OSError:
            pass

    def stop(self):
        """The app is closing: don't leave the splash behind."""
        self.finish()
        if self.process is not None and self.process.poll() is None:
            self.process.terminate()
