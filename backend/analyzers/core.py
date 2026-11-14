from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from typing import Protocol

import httpx

from backend.api.schemas import IncidentCreate, TriageResult
from backend.domain.models import (
    AnalysisConfidence,
    IncidentCategory,
    IncidentPriority,
    IncidentSeverity,
)
from backend.infrastructure.config import get_settings


class IncidentAnalyzer(Protocol):
    def analyze(self, incident: IncidentCreate) -> TriageResult:
        """Return a deterministic domain result without handling persistence."""


class AnalyzerProviderUnavailableError(Exception):
    """The configured analyzer provider cannot be reached."""


class AnalyzerTimeoutError(Exception):
    """The configured analyzer provider exceeded its timeout."""


class AnalyzerResponseError(Exception):
    """The analyzer provider returned an unusable result."""


class AnalyzerConfigurationError(Exception):
    """The configured analyzer backend is not supported."""


def _normalize(text: str) -> str:
    """Lowercase text and remove accents so rules are language-stable."""
    decomposed = unicodedata.normalize("NFKD", text)
    without_accents = "".join(
        character for character in decomposed if not unicodedata.combining(character)
    )
    return " ".join(without_accents.lower().split())


def _matches(text: str, pattern: str) -> bool:
    return re.search(pattern, text) is not None


@dataclass(frozen=True)
class _Signal:
    name: str
    pattern: str
    weight: int = 1


_CATEGORY_SIGNALS: dict[str, tuple[_Signal, ...]] = {
    "performance": (
        _Signal("latencia", r"\blatenc", 2),
        _Signal("lentitud", r"\blent(?:itud|amente|o|a|os|as)\b", 2),
        _Signal("tardanza", r"\btard(?:a|an|anza|o|aron|aba|aban)\b", 2),
        _Signal("rendimiento", r"\brendimiento", 2),
        _Signal("performance", r"\bperformance\b|\bslow\b", 2),
        _Signal("lentitud comparativa", r"\bdespacio\b|\bmas lento\b|\bva lento\b", 2),
        _Signal("timeout", r"\btimeout\b|\btiempo de espera", 2),
        _Signal(
            "duración",
            r"\b\d+(?:[.,]\d+)?\s*(?:ms|milisegundos|s|segundos|minutos)\b",
            1,
        ),
        _Signal("consumo", r"\bmemoria|\bcpu\b", 1),
    ),
    "configuration": (
        _Signal("configuración", r"\bconfig", 2),
        _Signal(
            "configuración incorrecta",
            r"\bconfig\w*\s+(?:incorrect|invalid|errone)\w*",
            2,
        ),
        _Signal("variables de entorno", r"\bvariable|\bentorno\b|\b\.env\b", 2),
        _Signal("database_url", r"database_url", 3),
        _Signal("conexión", r"\bconexion|\bconect", 2),
        _Signal("postgres", r"\bpostgres", 2),
        _Signal("despliegue", r"\bdespliegue|\bdeploy", 1),
        _Signal("credenciales", r"\bcredencial|\bcontrasen", 2),
    ),
    "documentation": (
        _Signal("documentación", r"\bdocument(?:acion|al)\b", 2),
        _Signal("readme", r"\breadme\b", 2),
        _Signal("docs", r"\bdocs?\b", 2),
        _Signal("guía", r"\bguia|\bmanual\b|\btutorial\b", 3),
        _Signal("instrucciones", r"\binstruccion", 2),
    ),
    "feature": (
        _Signal("solicitud", r"\bsolicit", 3),
        _Signal("exportación", r"\bexport", 2),
        _Signal("añadir", r"\banad|\bagreg|\bincluir\b", 2),
        _Signal("permitir", r"\bpermit", 2),
        _Signal("mejora", r"\bmejora|\bfuncionalidad\b|\bfeature\b", 2),
        _Signal("sería útil", r"\bseria util|\bpodria", 2),
    ),
    "bug": (
        _Signal("error", r"\berror", 2),
        _Signal("fallo", r"\bfall", 2),
        _Signal(
            "no funciona",
            r"\bno funciona|\bno carga\b|\bno responde|\bno se puede",
            2,
        ),
        _Signal("no recibe", r"\bno recib", 2),
        _Signal("no conecta", r"\bno conect", 2),
        _Signal(
            "elemento ausente",
            r"\bno aparece|\bno se muestra|\bno visible|\bdesaparec",
            3,
        ),
        _Signal("no se guarda", r"\bno se guard", 2),
        _Signal(
            "exposición de datos",
            r"\b(?:datos|facturas|pedidos|informacion|documentos|archivos) de otr[ao]"
            r"|\bcuenta ajena|\bacceso indebido|\bfuga de datos",
            2,
        ),
        _Signal("excepción", r"\bexcepcion|\bexception\b", 2),
        _Signal("cierre", r"\bcrash\b|\bcierr", 3),
        _Signal(
            "http 5xx",
            r"\berror(?:es)?(?:\s+http)?\s+5\d{2}\b|\bhttp\s+5\d{2}\b"
            r"|\bcodigo\s+5\d{2}\b",
            1,
        ),
        _Signal("incorrecto", r"\bincorrect|\broto\b|\bdefecto", 1),
        _Signal("corrupto", r"\bcorrupt", 2),
    ),
}

# Deterministic tie-break: bug reports win ties, feature requests lose them.
_CATEGORY_TIE_BREAK = ("bug", "configuration", "performance", "documentation", "feature")

_CRITICAL_IMPACT = (
    r"\bperdida de datos|\bdatos perdidos|\bcorrupcion|\bseguridad\b"
    r"|\bvulnerabilidad|\bcaida\b|\bno disponible|\bse cierra"
    r"|\bcierre de la aplicacion|\bcrash\b|\bcritico\b"
    r"|\b(?:datos|facturas|pedidos|informacion|documentos|archivos) de otr[ao]"
    r"|\bcuenta ajena|\bacceso indebido|\bfuga de datos"
)
_HIGH_IMPACT = (
    r"\btodos los usuarios|\btodo el mundo|\btoda la organizacion"
    r"|\berror(?:es)?(?:\s+http)?\s+5\d{2}\b|\bhttp\s+5\d{2}\b"
    r"|\bbloquea|\bno recib|\btardan|\btarda\b|\bdemora"
    r"|\binterrupcion|\bafecta a todos|\bmuy lento|\bgravemente"
    r"|\bpierden\b|\bse pierde|\bno se guard|\bcambios sin guardar"
)
_MEDIUM_IMPACT = (
    r"\berror|\bincorrect|\bfall|\bno conect|\bproblema|\bdegradad"
    r"|\blent(?:o|a|os|as|itud)\b|\bparcial|\bno funciona|\bno se puede"
    r"|\bdespacio\b|\bmas lento\b|\bno aparece|\bno se muestra"
    r"|\bno visible|\bdesaparec"
)
_URGENT_IMPACT = (
    r"\btodos los usuarios|\btodo el mundo|\btoda la organizacion"
    r"|\bcaida\b|\bno disponible|\bperdida de datos|\bdatos perdidos"
    r"|\bseguridad\b|\bvulnerabilidad|\burgente|\bcuanto antes"
    r"|\bbloqueante"
    r"|\b(?:datos|facturas|pedidos|informacion|documentos|archivos) de otr[ao]"
    r"|\bcuenta ajena|\bacceso indebido|\bfuga de datos"
)
_CONNECTIVITY_IMPACT = r"\bconect|\bconexion|\bdatabase_url|\bdespliegue|\bcredencial"

_UNCERTAINTY = (
    r"\ba veces|\bocasional|\bintermitente|\besporadic"
    r"|\bno hay metricas|\bno hay trazas|\bsin metricas|\bsin trazas"
    r"|\bno se sabe|\bno esta claro|\bno tenemos logs"
)

_MISSING_LABELS = {
    "latency": "latencia observada",
    "percentage": "porcentaje de peticiones afectadas",
    "timing": "momento en que ocurre",
    "correlation": "identificador de correlación",
    "observability": "logs o métricas disponibles",
}

_STEPS_PLACEHOLDERS = {"n/a", "na", "none", "ninguno", "no aplica", "no procede"}


class FakeAnalyzer:
    """Deterministic, explainable baseline based on normalized signal matching."""

    def analyze(self, incident: IncidentCreate) -> TriageResult:
        text = _normalize(
            " ".join(
                (
                    incident.title,
                    incident.description,
                    incident.actual_behavior or "",
                ),
            ),
        )

        category, category_signals, category_scores = self._classify_category(text)
        severity, impact_signals = self._classify_severity(text, category)
        priority = self._classify_priority(
            text,
            category,
            severity,
        )
        missing_information = self._missing_information(incident, text, category)
        confidence = self._confidence(
            missing_information,
            category_scores,
            severity,
        )

        return TriageResult(
            category=IncidentCategory(category),
            severity=IncidentSeverity(severity),
            priority=IncidentPriority(priority),
            summary=f"Análisis determinista de: {incident.title}",
            affected_components=set(incident.components or []),
            missing_information=set(missing_information),
            justification=self._justification(
                category,
                category_signals,
                severity,
                impact_signals,
                priority,
                missing_information,
            ),
            confidence=AnalysisConfidence(confidence),
        )

    @staticmethod
    def _classify_category(
        text: str,
    ) -> tuple[str, list[str], dict[str, int]]:
        scores: dict[str, int] = {}
        matched: dict[str, list[str]] = {}
        for category, signals in _CATEGORY_SIGNALS.items():
            hits = [signal for signal in signals if _matches(text, signal.pattern)]
            scores[category] = sum(signal.weight for signal in hits)
            matched[category] = [signal.name for signal in hits]

        best_score = max(scores.values(), default=0)
        if best_score == 0:
            return "bug", [], scores

        candidates = [name for name, score in scores.items() if score == best_score]
        category = min(
            candidates,
            key=lambda name: _CATEGORY_TIE_BREAK.index(name),
        )
        return category, matched[category], scores

    @staticmethod
    def _classify_severity(text: str, category: str) -> tuple[str, list[str]]:
        if _matches(text, _CRITICAL_IMPACT):
            return "critical", ["impacto crítico"]
        if _matches(text, _HIGH_IMPACT):
            return "high", ["impacto alto"]
        if category in {"feature", "documentation"}:
            return "low", ["sin señales de impacto alto"]
        if _matches(text, _MEDIUM_IMPACT):
            return "medium", ["impacto medio"]
        return "medium", ["sin señales de impacto"]

    @staticmethod
    def _classify_priority(
        text: str,
        category: str,
        severity: str,
    ) -> str:
        if _matches(text, _URGENT_IMPACT):
            return "urgent"
        if severity in {"critical", "high"}:
            return "high"
        if severity == "medium":
            if category == "configuration" and _matches(
                text,
                _CONNECTIVITY_IMPACT,
            ):
                return "high"
            return "medium"
        if category == "documentation":
            return "medium"
        return "low"

    @staticmethod
    def _missing_information(
        incident: IncidentCreate,
        text: str,
        category: str,
    ) -> list[str]:
        missing: list[str] = []

        steps = (incident.steps_to_reproduce or "").strip().lower()
        if category in {"bug", "performance", "configuration"} and (
            not steps or steps in _STEPS_PLACEHOLDERS
        ):
            missing.append("steps_to_reproduce")

        if not (incident.environment or "").strip():
            missing.append("environment")

        if not _matches(text, _UNCERTAINTY):
            return missing

        concepts = {
            "latency": r"\b\d+(?:[.,]\d+)?\s*(?:ms|milisegundos|s|segundos|minutos)\b",
            "percentage": r"\b\d+(?:[.,]\d+)?\s*%|\bporcentaje",
            "timing": (
                r"\ba las\b|\bdesde las\b|\bfecha\b|\bhora exacta"
                r"|\bventana temporal|\bfranja|\bpico de"
            ),
            "correlation": (
                r"\bcorrelacion|\btrace.?id|\brequest.?id"
                r"|\bid de peticion|\bidentificador de"
            ),
        }
        for name, pattern in concepts.items():
            if not _matches(text, pattern):
                missing.append(_MISSING_LABELS[name])

        explicitly_absent = r"\bno hay (?:logs|metricas|trazas)|\bsin (?:logs|metricas|trazas)"
        available = r"\blogs?\b|\bmetricas?\b|\btrazas?\b|\bmonitorizacion|\bobservabilidad"
        if _matches(text, explicitly_absent) or not _matches(text, available):
            missing.append(_MISSING_LABELS["observability"])

        return missing

    @staticmethod
    def _confidence(
        missing_information: list[str],
        category_scores: dict[str, int],
        severity: str,
    ) -> str:
        if missing_information:
            return "medium"
        ordered = sorted(category_scores.values(), reverse=True)
        top = ordered[0] if ordered else 0
        second = ordered[1] if len(ordered) > 1 else 0
        if top == 0:
            return "medium" if severity in {"high", "critical"} else "low"
        if top == second:
            return "medium"
        return "high"

    @staticmethod
    def _justification(
        category: str,
        category_signals: list[str],
        severity: str,
        impact_signals: list[str],
        priority: str,
        missing_information: list[str],
    ) -> str:
        category_reason = (
            f"señales de categoría: {', '.join(category_signals)}"
            if category_signals
            else "sin señales específicas, se aplica la categoría por defecto"
        )
        impact_reason = (
            f"impacto {', '.join(impact_signals)}" if impact_signals else "sin señales de impacto"
        )
        missing_reason = (
            f"faltan datos: {', '.join(missing_information)}"
            if missing_information
            else "no faltan datos obligatorios"
        )
        return (
            f"Categoría {category} ({category_reason}); "
            f"severidad {severity} ({impact_reason}); "
            f"prioridad {priority}; {missing_reason}."
        )


_TRIAGE_RUBRIC = """Eres un sistema de triaje de incidencias de software.
Clasifica la incidencia con esta rúbrica y responde solo con un objeto JSON válido que cumpla
exactamente el esquema. No inventes datos que no aparezcan en la incidencia.

CATEGORÍA (elige exactamente una):
- bug: el comportamiento contradice el esperado o el declarado. Incluye errores, crashes,
  regresiones, datos que no se guardan, elementos que deberían existir y no aparecen y accesos
  indebidos a datos.
- configuration: la causa es un ajuste, variable de entorno, credencial, despliegue o conexión
  mal configurados; el defecto no está en la lógica de la aplicación.
- performance: latencia, throughput o consumo de recursos degradados. Incluye timeouts por
  lentitud.
- documentation: README, guía, manual o documentación incorrecta, desactualizada o ausente.
- feature: se pide una capacidad nueva o un cambio de comportamiento que antes no existía.
Precedencia en casos mixtos: bug > configuration > performance > documentation > feature.
Una exposición de datos o el acceso a datos de otra cuenta es bug. Una petición de algo nuevo es
feature aunque mencione documentación o configuración.

SEVERIDAD (impacto, no urgencia):
- critical: pérdida o corrupción de datos, exposición de datos, brecha de seguridad, caída total,
  bloqueo de todos los usuarios, crash o cierre inesperado de la aplicación.
- high: flujo principal roto o gravemente degradado para muchos usuarios o sin workaround;
  latencia medida de varios segundos en un flujo principal; riesgo alto de datos; error 5xx
  generalizado.
- medium: degradación parcial, workaround disponible, afecta a un subconjunto de usuarios, o fallo
  de configuración que bloquea un entorno no productivo o un único servicio.
- low: cosmético, documentación, petición menor o sin impacto operativo.
No subas a high o critical sin evidencia de ese impacto.

PRIORIDAD (orden de atención, distinta de severidad):
- urgent: severidad critical con incidente activo, seguridad o pérdida de datos, todos los
  usuarios bloqueados, o flujo principal roto para todos los usuarios en producción (por ejemplo,
  un 5xx generalizado).
- high: severidad high, configuración que impide conectar o bloquea un entorno, o medium con
  dependencia bloqueante o plazo inmediato.
- medium: trabajo normal con workaround o documentación incorrecta o desactualizada.
- low: petición menor sin impacto operativo (por ejemplo, una feature cosmética).
- Regla fija: una incidencia de categoría configuration en la que la aplicación o un servicio no
  conecta, no arranca o queda inoperativo por la configuración siempre lleva priority = high.
No uses urgent para una petición de feature sin impacto operativo.

MISSING_INFORMATION:
- Devuelve solo campos que falten y que cambiarían el triaje. Si no falta nada imprescindible,
  devuelve [].
- No pidas un dato que ya aparezca en title, description, steps_to_reproduce, actual_behavior,
  expected_behavior, environment o components. Cuenta también lo que se deduce de forma directa:
  si la descripción dice qué ocurre, no pidas actual_behavior; si el resultado esperado es obvio
  (guardar debe guardar, el listado debe mostrar el filtro), no pidas expected_behavior; si los
  pasos indican cómo reproducirlo, no pidas steps_to_reproduce.
- No pidas un campo solo porque no venga como clave separada. `actual_behavior` y
  `expected_behavior` suelen deducirse de `description` y `steps_to_reproduce`; si el texto ya
  explica qué ocurre y qué debería ocurrir, no los incluyas.
- Ejemplo: title "Error 500 al guardar el perfil", description "Al guardar se devuelve 500 para
  todos", steps "Editar y guardar" y environment "Producción" → missing_information = [].
- Ejemplo: title "Cierre con más de 10.000 registros", description "La aplicación se cierra al
  trabajar con más de 10.000 registros", steps "Cargar y abrir la vista" → missing_information = [].
- Valores permitidos: steps_to_reproduce, actual_behavior, expected_behavior, frequency,
  affected_users, environment, error_message, temporal_window, latency_observed,
  percentage_affected, logs, observability, correlation_id.
- Si la incidencia ya describe qué pasa, qué se esperaba y cómo reproducirlo, devuelve [].
- No inventes campos ni pidas información genérica.

CONFIDENCE:
- high: categoría, severidad y prioridad se deducen de evidencia explícita y no falta información
  imprescindible.
- medium: hay inferencia o ambigüedad menor, o missing_information no está vacío.
- low: faltan hechos clave o el reporte es contradictorio.
- Si missing_information no está vacío, confidence nunca es high.

SALIDA:
- Un único objeto JSON, sin markdown ni texto adicional.
- category, severity, priority y confidence deben usar exactamente uno de estos valores:
  category: bug, feature, documentation, configuration, performance.
  severity: low, medium, high, critical.
  priority: low, medium, high, urgent.
  confidence: low, medium, high.
- summary: una frase breve en español.
- affected_components: solo componentes mencionados en la incidencia.
- justification: explica la evidencia concreta; no inventes.
"""

_TRIAGE_EXAMPLES: tuple[dict[str, str], ...] = (
    {
        "role": "user",
        "content": (
            '{"title":"Error 500 al guardar el perfil","description":"Al guardar el perfil '
            'se devuelve un error HTTP 500 para todos los usuarios.","steps_to_reproduce":'
            '"Editar el perfil y pulsar Guardar.","environment":"Producción",'
            '"components":["backend","profile"]}'
        ),
    },
    {
        "role": "assistant",
        "content": (
            '{"category":"bug","severity":"high","priority":"urgent","summary":"Error 500 al '
            'guardar el perfil para todos los usuarios.","affected_components":["backend",'
            '"profile"],"missing_information":[],"justification":"El fallo afecta al flujo '
            "principal de todos los usuarios en producción; los pasos y el comportamiento están "
            'descritos.","confidence":"high"}'
        ),
    },
    {
        "role": "user",
        "content": (
            '{"title":"Cierre de la aplicación con más de 10.000 registros","description":"La '
            'aplicación se cierra al trabajar con más de 10.000 registros.","steps_to_reproduce":'
            '"Cargar más de 10.000 registros y abrir la vista.","environment":"Producción",'
            '"components":["frontend","backend"]}'
        ),
    },
    {
        "role": "assistant",
        "content": (
            '{"category":"bug","severity":"critical","priority":"high","summary":"La aplicación '
            'se cierra con más de 10.000 registros.","affected_components":["frontend","backend"],'
            '"missing_information":[],"justification":"Un cierre inesperado es impacto crítico; '
            'los pasos y el contexto están descritos.","confidence":"high"}'
        ),
    },
    {
        "role": "user",
        "content": (
            '{"title":"Solicitud de exportación CSV","description":"Se solicita poder exportar '
            'los resultados en formato CSV.","steps_to_reproduce":"N/A","environment":'
            '"Producción","components":["reports"]}'
        ),
    },
    {
        "role": "assistant",
        "content": (
            '{"category":"feature","severity":"low","priority":"low","summary":"Se solicita '
            'exportar resultados en CSV.","affected_components":["reports"],'
            '"missing_information":[],"justification":"Es una capacidad nueva sin impacto '
            'operativo; el alcance está descrito.","confidence":"high"}'
        ),
    },
)


class OllamaAnalyzer:
    """Analyzer adapter for a local Ollama server."""

    def __init__(
        self,
        base_url: str | None = None,
        model: str | None = None,
        timeout_seconds: float | None = None,
        client: httpx.Client | None = None,
    ) -> None:
        settings = get_settings()
        self._base_url = (base_url or settings.ollama_base_url).rstrip("/")
        self._model = model or settings.ollama_model
        self._timeout = timeout_seconds or settings.ollama_timeout_seconds
        self._client = client

    def analyze(self, incident: IncidentCreate) -> TriageResult:
        payload = {
            "model": self._model,
            "stream": False,
            "think": False,
            "format": TriageResult.model_json_schema(),
            "options": {"temperature": 0, "num_predict": 512},
            "messages": [
                {
                    "role": "system",
                    "content": _TRIAGE_RUBRIC,
                },
                *_TRIAGE_EXAMPLES,
                {
                    "role": "user",
                    "content": self._incident_prompt(incident),
                },
            ],
        }

        try:
            response = self._post(payload)
        except httpx.TimeoutException as error:
            raise AnalyzerTimeoutError(
                f"Ollama timed out after {self._timeout} seconds",
            ) from error
        except (httpx.ConnectError, httpx.NetworkError) as error:
            raise AnalyzerProviderUnavailableError(
                f"Ollama is unavailable at {self._base_url}",
            ) from error
        except httpx.HTTPStatusError as error:
            raise AnalyzerProviderUnavailableError(
                f"Ollama returned HTTP {error.response.status_code}",
            ) from error

        try:
            content = response.json()["message"]["content"]
            result = TriageResult.model_validate_json(content)
            if result.missing_information and result.confidence is AnalysisConfidence.HIGH:
                result = result.model_copy(
                    update={"confidence": AnalysisConfidence.MEDIUM},
                )
            return result
        except (KeyError, TypeError, ValueError) as error:
            raise AnalyzerResponseError(
                "Ollama returned a response that does not match TriageResult",
            ) from error

    def _post(self, payload: dict) -> httpx.Response:
        if self._client is not None:
            response = self._client.post(
                f"{self._base_url}/api/chat",
                json=payload,
                timeout=self._timeout,
            )
            response.raise_for_status()
            return response

        with httpx.Client(timeout=self._timeout) as client:
            response = client.post(
                f"{self._base_url}/api/chat",
                json=payload,
            )
            response.raise_for_status()
            return response

    @staticmethod
    def _incident_prompt(incident: IncidentCreate) -> str:
        return (
            "Analiza esta incidencia y devuelve category, severity, priority, summary, "
            "affected_components, missing_information, justification y confidence.\n\n"
            f"{incident.model_dump_json(exclude_none=True)}"
        )
