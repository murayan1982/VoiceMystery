"""Bounded subprocess ownership for isolated voice providers."""

from collections.abc import Callable
import subprocess
from threading import Lock


class AudioWorker:
    def __init__(self) -> None:
        self._lock = Lock()
        self._closing = False
        self._children: set[subprocess.Popen] = set()

    def stop(self) -> bool:
        with self._lock:
            self._closing = True
            children = tuple(self._children)
        for process in children:
            if process.poll() is None:
                self._kill(process)
        with self._lock:
            self._children = {process for process in self._children if process.poll() is None}
            return not self._children

    @staticmethod
    def _kill(process: subprocess.Popen) -> None:
        try:
            process.kill()
        except ProcessLookupError:
            pass

    def run(
        self, launch: Callable[[], subprocess.Popen], data: bytes, *, timeout: float,
    ) -> subprocess.CompletedProcess | None:
        with self._lock:
            if self._closing:
                return None
        process = launch()
        try:
            with self._lock:
                self._children.add(process)
                closing = self._closing
            if closing:
                # A worker starting during shutdown never receives its input.
                return None
            output, _ = process.communicate(data, timeout=timeout)
            return subprocess.CompletedProcess(process.args, process.returncode, stdout=output)
        finally:
            try:
                if process.poll() is None:
                    self._kill(process)
                    process.wait(timeout=1)
            finally:
                for pipe in (process.stdin, process.stdout):
                    if pipe is not None:
                        pipe.close()
                if process.poll() is not None:
                    with self._lock:
                        self._children.discard(process)
