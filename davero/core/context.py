"""Sandbox state and runtime context (config + adapters + control plane + LLM)."""
from __future__ import annotations

import copy
import json
from pathlib import Path

from .control import ControlPlane
from .llm import LLM

ROOT = Path(__file__).resolve().parents[2]


def load_sample_data(folder: Path) -> dict:
    if not (folder / "tabs.json").exists():
        # Sample data is generated, not stored in the repo: build it on first use.
        import runpy
        runpy.run_path(str(ROOT / "tools" / "build_sample_data.py"), run_name="__main__")
    store: dict = {}
    for f in sorted(folder.glob("*.json")):
        store[f.stem] = json.loads(f.read_text())
    store["contract_texts"] = {f.name: f.read_text() for f in sorted((folder / "contracts").glob("*.txt"))}
    store.setdefault("writes", [])
    store.setdefault("outbox", [])
    return store


class SandboxState:
    """Everything the sandbox remembers between CLI calls."""

    def __init__(self, store: dict, queue=None, decided=None, audit=None):
        self.store = store
        self.queue = queue or []
        self.decided = decided or []
        self.audit = audit or []

    @classmethod
    def fresh(cls, data_dir: Path | None = None) -> "SandboxState":
        return cls(load_sample_data(data_dir or ROOT / "sample_data"))

    @classmethod
    def load(cls, path: Path, data_dir: Path | None = None) -> "SandboxState":
        if not path.exists():
            return cls.fresh(data_dir)
        d = json.loads(path.read_text())
        return cls(d["store"], d["queue"], d["decided"], d["audit"])

    def save(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"store": self.store, "queue": self.queue, "decided": self.decided,
                                    "audit": self.audit}, indent=1, default=str))

    def export_audit(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("\n".join(json.dumps(e, default=str) for e in self.audit) + "\n")


class Context:
    def __init__(self, config: dict, state: SandboxState, llm: LLM | None = None, tabs_client=None, usage_client=None):
        from ..adapters.factory import build_adapters

        self.config = copy.deepcopy(config)
        self.state = state
        self.llm = llm or LLM()
        self.adapters = build_adapters(state.store, self.config, tabs_client, usage_client)
        self.control = ControlPlane(self.config, state)
        self.output_dir = Path(self.config.get("output_dir", ROOT / "outputs"))


def load_config(path: Path) -> dict:
    return json.loads(Path(path).read_text())
