"""Benchmark Ollama models with the shared evaluation metrics and token throughput.

The regular runner measures quality and wall-clock latency. This helper repeats the
same cases against several models and also records the generation throughput that
Ollama reports in ``eval_count`` / ``eval_duration``.
"""

from __future__ import annotations

import argparse
import json
import time
from dataclasses import asdict
from pathlib import Path
from typing import Any, Protocol

import httpx

from backend.analyzers.core import OllamaAnalyzer
from backend.api.schemas import IncidentCreate, TriageResult
from evaluation.runner import (
    DEFAULT_DATASET,
    EvaluationCase,
    evaluate_cases,
    load_dataset,
    metrics_from_outcomes,
)
from evaluation.runner import percentile as runner_percentile

TokenUsage = dict[str, int]

WARMUP_INCIDENT = IncidentCreate(
    title="El buscador tarda en responder",
    description=(
        "La búsqueda de incidencias tarda más de diez segundos con pocos registros y "
        "el resto de pantallas responde con normalidad."
    ),
    components=["backend"],
)


def tokens_per_second(usage: TokenUsage | None) -> float | None:
    """Convert Ollama's token count and nanosecond duration into tokens/second."""
    if not usage:
        return None
    duration_ns = usage.get("eval_duration_ns", 0)
    if duration_ns <= 0:
        return None
    return usage["eval_count"] / (duration_ns / 1_000_000_000)


def percentile(values: list[float], fraction: float) -> float | None:
    """Return the runner's interpolated percentile, or None for an empty list."""
    if not values:
        return None
    return runner_percentile(values, fraction)


class MeteredAnalyzer(Protocol):
    """Analyzer that exposes the token usage of each completed call."""

    usages: list[TokenUsage | None]

    def analyze(self, incident: IncidentCreate) -> TriageResult: ...


class MeteredOllamaAnalyzer(OllamaAnalyzer):
    """Ollama adapter that keeps the usage metadata of the last response."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.usages: list[TokenUsage | None] = []
        self._last_usage: TokenUsage | None = None

    def analyze(self, incident: IncidentCreate) -> TriageResult:
        self._last_usage = None
        try:
            return super().analyze(incident)
        finally:
            self.usages.append(self._last_usage)

    def _post(self, payload: dict) -> httpx.Response:
        response = super()._post(payload)
        try:
            body = response.json()
        except ValueError:
            self._last_usage = None
            return response
        eval_count = body.get("eval_count")
        eval_duration = body.get("eval_duration")
        if (
            isinstance(eval_count, int)
            and isinstance(eval_duration, int)
            and eval_count > 0
            and eval_duration > 0
        ):
            self._last_usage = {
                "eval_count": eval_count,
                "eval_duration_ns": eval_duration,
            }
        return response


def model_report(
    model: str,
    cases: list[EvaluationCase],
    analyzer: MeteredAnalyzer | None = None,
) -> dict[str, Any]:
    """Run one model over the cases and return metrics, throughput and detail.

    Any usage recorded before the call (for example by :func:`warm_up`) is ignored.
    """
    active = analyzer or MeteredOllamaAnalyzer(model=model)
    first_usage = len(active.usages)
    outcomes = evaluate_cases(active, cases)
    metrics = metrics_from_outcomes(outcomes)
    usages = active.usages[first_usage:]
    throughputs = [value for value in map(tokens_per_second, usages) if value is not None]
    detail: list[dict[str, Any]] = []
    for outcome, usage in zip(outcomes, usages, strict=True):
        detail.append(
            {
                "id": outcome.id,
                "expected": outcome.expected,
                "actual": outcome.actual,
                "mismatches": list(outcome.mismatches),
                "latency_ms": outcome.latency_ms,
                "error": outcome.error,
                "eval_count": usage["eval_count"] if usage else None,
                "tokens_per_second": tokens_per_second(usage),
            },
        )
    return {
        "model": model,
        "metrics": asdict(metrics),
        "throughput": {
            "tokens_per_second_p50": percentile(throughputs, 0.50),
            "tokens_per_second_p95": percentile(throughputs, 0.95),
            "tokens_per_second_mean": (
                sum(throughputs) / len(throughputs) if throughputs else None
            ),
            "measured_cases": len(throughputs),
        },
        "cases": detail,
    }


def warm_up(analyzer: MeteredAnalyzer, incident: IncidentCreate = WARMUP_INCIDENT) -> float:
    """Discard one call so the model is loaded before the timed cases start.

    Ollama loads the weights on the first request, which costs tens of seconds on
    CPU. Returns that cold-start latency in milliseconds.
    """
    started = time.perf_counter()
    analyzer.analyze(incident)
    return (time.perf_counter() - started) * 1000


def format_summary(report: dict[str, Any]) -> str:
    """Render a compact human-readable summary for one model."""
    metrics = report["metrics"]
    throughput = report["throughput"]
    complete = sum(1 for case in report["cases"] if not case["mismatches"])
    cold_start = report.get("cold_start_ms")
    cold = f"cold={cold_start:.0f}ms " if cold_start is not None else ""
    tps_p50 = throughput["tokens_per_second_p50"]
    tps_p95 = throughput["tokens_per_second_p95"]
    tps = (
        f"tps_p50={tps_p50:.1f} tps_p95={tps_p95:.1f}"
        if tps_p50 is not None and tps_p95 is not None
        else "tps=unavailable"
    )
    return (
        f"{report['model']}: "
        f"category={metrics['category_accuracy']:.3f} "
        f"severity={metrics['severity_accuracy']:.3f} "
        f"priority={metrics['priority_accuracy']:.3f} "
        f"missing={metrics['missing_information_accuracy']:.3f} "
        f"confidence={metrics['confidence_accuracy']:.3f} "
        f"complete={complete}/{metrics['total']} "
        f"valid={metrics['valid_responses']}/{metrics['total']} "
        f"{cold}"
        f"p50={metrics['latency_ms_p50']:.0f}ms "
        f"p95={metrics['latency_ms_p95']:.0f}ms "
        f"{tps}"
    )


def main() -> None:
    parser = argparse.ArgumentParser(description="Benchmark Ollama models")
    parser.add_argument(
        "--dataset",
        type=Path,
        default=DEFAULT_DATASET,
        help="Path to a JSON evaluation dataset",
    )
    parser.add_argument(
        "--models",
        nargs="+",
        required=True,
        help="Ollama model tags to benchmark, for example qwen2.5:3b",
    )
    parser.add_argument("--output", type=Path, required=True, help="JSON report path")
    parser.add_argument(
        "--summary",
        type=Path,
        help="Optional text summary path",
    )
    parser.add_argument(
        "--warmup",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="Load each model with a discarded call before measuring (default: on)",
    )
    args = parser.parse_args()

    cases = load_dataset(args.dataset)
    reports: dict[str, dict[str, Any]] = {}
    for model in args.models:
        analyzer = MeteredOllamaAnalyzer(model=model)
        cold_start = warm_up(analyzer) if args.warmup else None
        report = model_report(model, cases, analyzer=analyzer)
        report["cold_start_ms"] = cold_start
        reports[model] = report
    payload = {
        "dataset": str(args.dataset),
        "warmup": args.warmup,
        "models": reports,
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(
        json.dumps(payload, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    summary = "\n".join(format_summary(report) for report in reports.values())
    if args.summary is not None:
        args.summary.write_text(summary + "\n", encoding="utf-8")
    print(summary)


if __name__ == "__main__":
    main()
