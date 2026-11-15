import json
import sys

import httpx
import pytest

import evaluation.benchmark as benchmark_module
from backend.analyzers.core import AnalyzerResponseError
from backend.api.schemas import IncidentCreate, TriageResult
from evaluation.benchmark import (
    MeteredOllamaAnalyzer,
    TokenUsage,
    format_summary,
    model_report,
    percentile,
    tokens_per_second,
    warm_up,
)
from evaluation.runner import EvaluationCase


def make_case(case_id: str, expected: dict) -> EvaluationCase:
    return EvaluationCase(
        id=case_id,
        input=IncidentCreate(
            title="No carga el panel",
            description="El panel devuelve un error.",
            components=["frontend"],
        ),
        expected=expected,
    )


def make_result(
    category: str = "bug",
    severity: str = "medium",
    priority: str = "medium",
    confidence: str = "high",
) -> TriageResult:
    return TriageResult(
        category=category,
        severity=severity,
        priority=priority,
        summary="El panel falla",
        affected_components={"frontend"},
        missing_information=set(),
        justification="Es un defecto funcional",
        confidence=confidence,
    )


class StubAnalyzer:
    def __init__(
        self,
        results: list[TriageResult],
        usages: list[TokenUsage | None],
    ) -> None:
        self.results = results
        self.pending_usages = usages
        self.usages: list[TokenUsage | None] = []

    def analyze(self, incident: IncidentCreate) -> TriageResult:
        self.usages.append(self.pending_usages.pop(0))
        return self.results.pop(0)


def make_client(handler) -> httpx.Client:
    return httpx.Client(transport=httpx.MockTransport(handler))


def test_tokens_per_second_converts_ollama_usage() -> None:
    assert tokens_per_second(None) is None
    assert tokens_per_second({"eval_count": 0, "eval_duration_ns": 0}) is None
    assert tokens_per_second({"eval_count": 100, "eval_duration_ns": 2_000_000_000}) == 50.0


def test_percentile_matches_the_runner_interpolation() -> None:
    assert percentile([], 0.50) is None
    assert percentile([3.0, 1.0, 2.0], 0.50) == 2.0
    assert percentile([7.0], 0.95) == 7.0
    assert percentile(list(range(1, 13)), 0.95) == pytest.approx(11.45)


def test_model_report_aggregates_metrics_throughput_and_detail() -> None:
    cases = [
        make_case(
            "matching",
            {
                "category": "bug",
                "severity": "medium",
                "priority": "medium",
                "missing_information": [],
                "confidence": "high",
            },
        ),
        make_case(
            "mismatching",
            {
                "category": "feature",
                "severity": "low",
                "priority": "low",
                "missing_information": [],
                "confidence": "high",
            },
        ),
    ]
    analyzer = StubAnalyzer(
        results=[make_result(), make_result()],
        usages=[
            {"eval_count": 100, "eval_duration_ns": 2_000_000_000},
            None,
        ],
    )

    report = model_report("stub", cases, analyzer=analyzer)

    assert report["model"] == "stub"
    assert report["metrics"]["total"] == 2
    assert report["metrics"]["category_accuracy"] == 0.5
    assert report["throughput"]["measured_cases"] == 1
    assert report["throughput"]["tokens_per_second_p50"] == 50.0
    assert report["cases"][0]["mismatches"] == []
    assert report["cases"][0]["tokens_per_second"] == 50.0
    assert report["cases"][1]["mismatches"]
    assert report["cases"][1]["tokens_per_second"] is None


def test_format_summary_reports_tokens_or_unavailable() -> None:
    cases = [
        make_case(
            "matching",
            {
                "category": "bug",
                "severity": "medium",
                "priority": "medium",
                "missing_information": [],
                "confidence": "high",
            },
        ),
    ]
    analyzer = StubAnalyzer(
        results=[make_result()],
        usages=[{"eval_count": 100, "eval_duration_ns": 2_000_000_000}],
    )
    report = model_report("stub", cases, analyzer=analyzer)
    summary = format_summary(report)
    assert "stub" in summary
    assert "complete=1/1" in summary
    assert "tps_p50=50.0" in summary

    analyzer_without_usage = StubAnalyzer(results=[make_result()], usages=[None])
    report_without_usage = model_report("stub", cases, analyzer=analyzer_without_usage)
    assert "tps=unavailable" in format_summary(report_without_usage)


def ollama_payload(content: str, **extra: object) -> dict:
    return {"message": {"content": content}, **extra}


def test_warm_up_runs_a_discarded_call_and_returns_milliseconds() -> None:
    analyzer = StubAnalyzer(
        results=[make_result()],
        usages=[{"eval_count": 10, "eval_duration_ns": 1_000_000_000}],
    )

    cold_start = warm_up(analyzer)

    assert cold_start >= 0.0
    assert analyzer.results == []
    assert len(analyzer.usages) == 1


def test_model_report_ignores_usage_recorded_during_warm_up() -> None:
    cases = [
        make_case(
            "matching",
            {
                "category": "bug",
                "severity": "medium",
                "priority": "medium",
                "missing_information": [],
                "confidence": "high",
            },
        ),
    ]
    analyzer = StubAnalyzer(
        results=[make_result(), make_result()],
        usages=[
            {"eval_count": 10, "eval_duration_ns": 1_000_000_000},
            {"eval_count": 100, "eval_duration_ns": 2_000_000_000},
        ],
    )
    warm_up(analyzer)

    report = model_report("stub", cases, analyzer=analyzer)

    assert report["metrics"]["total"] == 1
    assert report["throughput"]["measured_cases"] == 1
    assert report["cases"][0]["eval_count"] == 100
    assert report["cases"][0]["tokens_per_second"] == 50.0


def test_format_summary_includes_cold_start_when_measured() -> None:
    cases = [
        make_case(
            "matching",
            {
                "category": "bug",
                "severity": "medium",
                "priority": "medium",
                "missing_information": [],
                "confidence": "high",
            },
        ),
    ]
    analyzer = StubAnalyzer(
        results=[make_result()],
        usages=[{"eval_count": 100, "eval_duration_ns": 2_000_000_000}],
    )
    report = model_report("stub", cases, analyzer=analyzer)
    report["cold_start_ms"] = 58_406.0

    assert "cold=58406ms" in format_summary(report)


def valid_content() -> str:
    return json.dumps(
        {
            "category": "bug",
            "severity": "medium",
            "priority": "medium",
            "summary": "El panel falla",
            "affected_components": ["frontend"],
            "missing_information": [],
            "justification": "Es un defecto funcional",
            "confidence": "high",
        },
    )


def test_main_writes_report_with_cold_start_and_summary(tmp_path, monkeypatch, capsys) -> None:
    cases = [
        make_case(
            "matching",
            {
                "category": "bug",
                "severity": "medium",
                "priority": "medium",
                "missing_information": [],
                "confidence": "high",
            },
        ),
    ]

    def factory(model: str) -> StubAnalyzer:
        assert model == "stub:1b"
        return StubAnalyzer(
            results=[make_result(), make_result()],
            usages=[
                {"eval_count": 10, "eval_duration_ns": 1_000_000_000},
                {"eval_count": 100, "eval_duration_ns": 2_000_000_000},
            ],
        )

    monkeypatch.setattr(benchmark_module, "MeteredOllamaAnalyzer", factory)
    monkeypatch.setattr(benchmark_module, "load_dataset", lambda path: cases)
    output = tmp_path / "report.json"
    summary = tmp_path / "report.txt"
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "benchmark",
            "--models",
            "stub:1b",
            "--output",
            str(output),
            "--summary",
            str(summary),
        ],
    )

    benchmark_module.main()

    payload = json.loads(output.read_text(encoding="utf-8"))
    report = payload["models"]["stub:1b"]
    assert payload["warmup"] is True
    assert report["cold_start_ms"] >= 0.0
    assert report["throughput"]["measured_cases"] == 1
    assert report["cases"][0]["tokens_per_second"] == 50.0
    assert "complete=1/1" in summary.read_text(encoding="utf-8")
    assert "stub:1b" in capsys.readouterr().out


def test_metered_analyzer_records_usage() -> None:
    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json=ollama_payload(
                valid_content(),
                eval_count=120,
                eval_duration=3_000_000_000,
            ),
        )

    analyzer = MeteredOllamaAnalyzer(
        base_url="http://ollama.test",
        client=make_client(handler),
    )
    analyzer.analyze(
        IncidentCreate(title="Panel", description="Falla", components=["frontend"]),
    )

    assert analyzer.usages == [{"eval_count": 120, "eval_duration_ns": 3_000_000_000}]
    assert tokens_per_second(analyzer.usages[0]) == 40.0


def test_metered_analyzer_ignores_missing_usage() -> None:
    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=ollama_payload(valid_content()))

    analyzer = MeteredOllamaAnalyzer(
        base_url="http://ollama.test",
        client=make_client(handler),
    )
    analyzer.analyze(
        IncidentCreate(title="Panel", description="Falla", components=["frontend"]),
    )

    assert analyzer.usages == [None]


def test_metered_analyzer_records_none_on_invalid_body() -> None:
    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=b"not-json")

    analyzer = MeteredOllamaAnalyzer(
        base_url="http://ollama.test",
        client=make_client(handler),
    )

    with pytest.raises(AnalyzerResponseError):
        analyzer.analyze(
            IncidentCreate(title="Panel", description="Falla", components=["frontend"]),
        )

    assert analyzer.usages == [None]
