import json
import sys
import time
import threading
from pathlib import Path
from typing import Optional

BASE_DIR = (
    Path(sys.executable).resolve().parent
    if getattr(sys, "frozen", False)
    else Path(__file__).resolve().parent.parent
)
DEFAULT_STATS_FILE = BASE_DIR / "model_stats.json"


class ModelStats:
    """Tracks real-world EWMA latency and decayed failure rates per Gemini model."""

    HALF_LIFE_SEC = 600.0  # 10-minute decay for past failures
    EWMA_ALPHA = 0.35

    def __init__(self, stats_path: Optional[Path] = None):
        self.stats_path = Path(stats_path) if stats_path is not None else DEFAULT_STATS_FILE
        self._lock = threading.Lock()
        self._data: dict[str, dict] = {}
        self.load()

    def load(self):
        with self._lock:
            if not self.stats_path.exists():
                self._data = {}
                return
            try:
                raw = json.loads(self.stats_path.read_text(encoding="utf-8"))
                self._data = raw if isinstance(raw, dict) else {}
            except Exception as e:
                print(f"[ModelStats] Error loading stats: {e}")
                self._data = {}

    def save(self):
        with self._lock:
            self._save_unlocked()

    def _save_unlocked(self):
        try:
            self.stats_path.parent.mkdir(parents=True, exist_ok=True)
            tmp_path = self.stats_path.with_suffix(".tmp")
            tmp_path.write_text(
                json.dumps(self._data, indent=2, ensure_ascii=False),
                encoding="utf-8",
            )
            tmp_path.replace(self.stats_path)
        except Exception as e:
            print(f"[ModelStats] Error saving stats: {e}")

    def reset(self):
        with self._lock:
            self._data = {}
            try:
                if self.stats_path.exists():
                    self.stats_path.unlink()
            except Exception as e:
                print(f"[ModelStats] Error removing stats file: {e}")

    def _ensure_entry(self, model: str) -> dict:
        if model not in self._data or not isinstance(self._data[model], dict):
            self._data[model] = {
                "ewma_ttft": None,
                "ewma_total": None,
                "success_count": 0,
                "fail_overload": 0,
                "fail_quota": 0,
                "fail_timeout": 0,
                "recent_fail_rate": 0.0,
                "last_fail_ts": 0.0,
                "last_ok_ts": 0.0,
            }
        return self._data[model]

    @classmethod
    def _decayed_fail_rate(cls, entry: dict, now: float) -> float:
        rate = float(entry.get("recent_fail_rate", 0.0) or 0.0)
        last_fail = float(entry.get("last_fail_ts", 0.0) or 0.0)
        if rate <= 0.0 or last_fail <= 0.0:
            return 0.0
        age = max(0.0, now - last_fail)
        return rate * (0.5 ** (age / cls.HALF_LIFE_SEC))

    def record_success(self, model: str, ttft: float, total: float, now: Optional[float] = None):
        ts = time.time() if now is None else now
        ttft_val = max(0.01, float(ttft))
        total_val = max(0.01, float(total))
        with self._lock:
            entry = self._ensure_entry(model)
            prev_ttft = entry.get("ewma_ttft")
            prev_total = entry.get("ewma_total")
            entry["ewma_ttft"] = (
                ttft_val
                if prev_ttft is None
                else (1.0 - self.EWMA_ALPHA) * float(prev_ttft) + self.EWMA_ALPHA * ttft_val
            )
            entry["ewma_total"] = (
                total_val
                if prev_total is None
                else (1.0 - self.EWMA_ALPHA) * float(prev_total) + self.EWMA_ALPHA * total_val
            )
            entry["success_count"] = int(entry.get("success_count", 0)) + 1
            decayed = self._decayed_fail_rate(entry, ts)
            entry["recent_fail_rate"] = round(decayed * 0.7, 4)
            entry["last_ok_ts"] = ts
            self._save_unlocked()

    def record_failure(self, model: str, err_kind: str, now: Optional[float] = None):
        ts = time.time() if now is None else now
        with self._lock:
            entry = self._ensure_entry(model)
            if err_kind == "switch_model":
                entry["fail_quota"] = int(entry.get("fail_quota", 0)) + 1
            elif err_kind == "timeout":
                entry["fail_timeout"] = int(entry.get("fail_timeout", 0)) + 1
            else:
                entry["fail_overload"] = int(entry.get("fail_overload", 0)) + 1

            decayed = self._decayed_fail_rate(entry, ts)
            entry["recent_fail_rate"] = round(min(1.0, 0.45 + 0.55 * decayed), 4)
            entry["last_fail_ts"] = ts
            self._save_unlocked()

    def get_score(
        self,
        model: str,
        is_primary: bool = False,
        now: Optional[float] = None,
    ) -> Optional[float]:
        ts = time.time() if now is None else now
        with self._lock:
            entry = self._data.get(model)
            if not entry:
                return None
            decayed = self._decayed_fail_rate(entry, ts)
            ewma_ttft = entry.get("ewma_ttft")
            if ewma_ttft is None:
                if decayed <= 0.05:
                    return None
                base = 2.0 * (1.0 + 3.0 * decayed)
            else:
                base = float(ewma_ttft) * (1.0 + 3.0 * decayed)
            if is_primary:
                base *= 0.85
            return base

    def rank_models(
        self,
        ordered_models: list[str],
        primary: str,
        now: Optional[float] = None,
    ) -> list[str]:
        """Ranks models by EWMA latency & decayed failures, preserving cold-start order."""
        ts = time.time() if now is None else now
        if not self._data:
            return list(ordered_models)

        scored: list[tuple[float, int, str]] = []
        any_score = False
        for idx, model in enumerate(ordered_models):
            is_prim = model == primary
            s = self.get_score(model, is_primary=is_prim, now=ts)
            if s is not None:
                any_score = True
                sort_val = s
            else:
                # Untested model neutral baseline: keeps user primary preferred over untested backups
                sort_val = (1.8 * (0.85 if is_prim else 1.0)) + idx * 0.01
            scored.append((sort_val, idx, model))

        if not any_score:
            return list(ordered_models)

        scored.sort(key=lambda item: (item[0], item[1]))
        return [m for _, _, m in scored]
