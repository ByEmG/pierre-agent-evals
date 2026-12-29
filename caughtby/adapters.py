"""Connecting a system under test.

An adapter answers three questions:

  reset(world, faults)   start a scenario from this world
  step(step) -> dict     do this step and report what happened (the trace)
  snapshot() -> dict     the final state, or None if it cannot be seen

Write it as a Python class, or in any language as a program that reads one
JSON object per line on stdin and writes one per line on stdout:

  {"op": "reset", "world": {...}, "faults": []}   ->  {}
  {"op": "step", "step": {...}}                   ->  the trace
  {"op": "snapshot"}                              ->  the state, or null

A trace only needs the fields the adapter can actually see. Checks on anything
it leaves out are reported as unobservable.
"""
from __future__ import annotations

import importlib
import inspect
import json
import subprocess
from pathlib import Path


class CommandAdapter:
    """Drives an adapter program over JSON lines. The program is started on first use."""

    def __init__(self, command: list[str], cwd: Path, name: str) -> None:
        self.command, self.cwd, self.name = command, cwd, name
        self.process: subprocess.Popen | None = None

    def _call(self, message: dict):
        if self.process is None or self.process.poll() is not None:
            self.process = subprocess.Popen(self.command, cwd=self.cwd, text=True,
                                            stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        try:
            self.process.stdin.write(json.dumps(message) + "\n")
            self.process.stdin.flush()
            line = self.process.stdout.readline()
        except (BrokenPipeError, OSError):
            line = ""
        if not line:
            code = self.process.poll()
            self._stop()
            raise RuntimeError(f"adapter {' '.join(self.command)!r} stopped answering"
                               + (f" (exit code {code})" if code is not None else ""))
        reply = json.loads(line)
        if isinstance(reply, dict) and reply.get("error"):
            raise RuntimeError(f"adapter error: {reply['error']}")
        return reply

    def reset(self, world: dict, faults=()) -> None:
        self._call({"op": "reset", "world": world, "faults": list(faults)})

    def step(self, step: dict) -> dict:
        return self._call({"op": "step", "step": step})

    def snapshot(self):
        return self._call({"op": "snapshot"})

    def _stop(self) -> None:
        process, self.process = self.process, None
        if process is None:
            return
        for pipe in (process.stdin, process.stdout):
            try:
                pipe.close()
            except OSError:
                pass
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()

    def close(self) -> None:
        self._stop()


def load_python(spec: str, args: dict):
    """'package.module:Class' -> an instance built with the configured arguments."""
    module_name, _, attr = spec.partition(":")
    if not attr:
        raise ValueError(f"python adapter {spec!r} must look like 'module:Class'")
    return getattr(importlib.import_module(module_name), attr)(**args)


def reset(sut, world: dict, faults) -> None:
    """Reset any adapter, passing faults only to one that can take them."""
    takes_faults = len(inspect.signature(sut.reset).parameters) >= 2
    if takes_faults:
        sut.reset(world, list(faults))
    elif faults:
        raise RuntimeError(f"{getattr(sut, 'name', 'this adapter')} cannot inject faults: "
                           "its reset() takes only the world")
    else:
        sut.reset(world)


def snapshot(sut):
    return sut.snapshot() if hasattr(sut, "snapshot") else None


def close(sut) -> None:
    if hasattr(sut, "close"):
        sut.close()
