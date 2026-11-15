# Evaluación

La evaluación es offline y vive en `evaluation/`: `runner.py` ejecuta un analizador sobre un dataset JSON y calcula
métricas reproducibles. No depende de FastAPI ni de la API en marcha. Los tests del proyecto usan el backend
determinista y nunca llaman a Ollama.

Para el comportamiento de `FakeAnalyzer` y `OllamaAnalyzer`, consulta
[architecture.md](architecture.md#analizadores-fakeanalyzer-y-ollama). Para instalar el proyecto y ejecutar la suite,
consulta [development.md](development.md#tests-y-validaciones).

## Conjuntos de datos

Hay varios conjuntos con propósitos distintos:

- `evaluation/data/incidents.json`: 28 casos de desarrollo, usados para ajustar las reglas.
- `evaluation/data/incidents-holdout.json`: 12 casos del primer holdout. Se usó para detectar el fallo de credenciales,
  así que después de corregirlo ya no es una referencia ciega.
- `evaluation/data/incidents-regression.json`: 12 casos que encontraron falsos positivos durante esta iteración
  (“documento” interpretado como documentación, guías que mencionan configuración). Se conserva como regresión.
- `evaluation/data/incidents-holdout-v2.json`: 12 casos escritos después de los cambios y ejecutados una sola vez. Es la
  referencia más honesta de generalización de esta iteración.
- `evaluation/data/incidents-holdout-v3.json`: 12 casos escritos y etiquetados con la rúbrica final, commiteados antes de
  ejecutarse. Es la validación ciega del prompt con rúbrica; no se usó para ajustarlo. Después se reutilizó para comparar
  modelos pequeños, así que para esa decisión funciona como conjunto de selección y no como holdout ciego.

`load_dataset` valida el fichero antes de puntuar: rechaza arrays vacíos, IDs duplicados y etiquetas que no tengan
exactamente las cinco claves `category`, `severity`, `priority`, `missing_information` y `confidence`, con enums válidos
y `missing_information` como lista de strings únicos. Un dataset mal formado falla al cargarse en lugar de contarse como
fallo del analizador.

## Comandos

```powershell
python -m evaluation
python -m evaluation --dataset evaluation/data/incidents-holdout-v2.json
python -m evaluation --dataset evaluation/data/incidents-regression.json
python -m evaluation --dataset evaluation/data/incidents-holdout.json
python -m evaluation --verbose
python -m evaluation --summary
python -m evaluation --summary --dataset evaluation/data/incidents-holdout-v2.json
python -m evaluation --backend fake --compare-with ollama --summary
```

`--verbose` imprime en `stderr` el resultado por caso y los campos que no coinciden. `--summary` imprime en `stderr` un
resumen legible (accuracy, macro-F1, calibración de confianza, errores por categoría esperada y principales
confusiones). En ambos casos el JSON de métricas permanece en `stdout` para poder redirigirlo. La salida se fuerza a
UTF-8. Si rediriges desde PowerShell y aparecen acentos corruptos, ejecuta antes
`[Console]::OutputEncoding = [Text.UTF8Encoding]::new()` (y lo mismo para `$OutputEncoding`); en pantalla no hace falta.

`evaluation.benchmark` es una herramienta aparte: compara varios modelos de Ollama con el mismo dataset y añade
tokens por segundo. Sus comandos y su formato se detallan en [Regenerar los artefactos](#regenerar-los-artefactos).

## Resultados del baseline `FakeAnalyzer`

Las métricas de calidad son reproducibles; solo varía la latencia. Una ejecución reciente del baseline `FakeAnalyzer`
produce:

| Conjunto | Casos | Category | Severity | Priority | Missing info | Confidence | Errores |
|---|---:|---:|---:|---:|---:|---:|---:|
| Desarrollo (ajuste) | 28 | 1.000 | 1.000 | 1.000 | 1.000 | 0.893 | 0 |
| Holdout original (ya no es referencia ciega) | 12 | 1.000 | 1.000 | 1.000 | 1.000 | 1.000 | 0 |
| Regresión | 12 | 1.000 | 0.917 | 1.000 | 1.000 | 1.000 | 0 |
| Holdout v2 (post-cambios) | 12 | 1.000 | 0.917 | 0.917 | 1.000 | 0.917 | 0 |
| Holdout v3 (ciego, con rúbrica en Ollama) | 12 | 0.833 | 0.583 | 0.333 | 0.583 | 0.583 | 0 |

## Métricas del JSON

Además de la accuracy, el JSON incluye:

- `category_macro_f1`, `severity_macro_f1` y `priority_macro_f1`.
- `per_class`: precisión, recall, F1 y soporte por clase.
- `confusion_matrix`: matriz esperado × predicho por campo.
- `missing_information_precision`, `missing_information_recall` y `missing_information_f1` en micro.
- `latency_ms_p50` y `latency_ms_p95`.
- `confidence_calibration`: para cada nivel (`low`, `medium`, `high`), número de casos, casos totalmente correctos y
  accuracy. Sirve para comprobar si la confianza declarada se corresponde con los aciertos reales.
- `errors_by_category`: número de fallos agrupados por la categoría esperada, para localizar qué clases concentran el
  error.

## Comparación entre backends

`--compare-with` ejecuta dos backends sobre el mismo conjunto y compara resultados. El backend de `--backend` es la
referencia y `--compare-with` el candidato; deben ser distintos. Imprime mejoras, empeoramientos, cambios entre fallos
y deltas de accuracy, macro-F1, latencia y errores. En este modo el JSON cambia de forma: incluye `baseline.metrics`,
`candidate.metrics`, `deltas` y `cases` (con `cases.detail` por caso: esperado, resultado y fallos de cada backend). Es
la forma reproducible de responder si Ollama mejora al baseline:

```powershell
python -m evaluation --backend fake --compare-with ollama --summary
```

Ese comando sí necesita Ollama levantado; los tests siguen sin llamar al LLM.

## Lectura del holdout v2

En el holdout v2, la categoría acierta 12/12 y los dos fallos son ilustrativos: “no está disponible” no activa la
criticidad porque la regla solo reconoce “no disponible”, y un bug sin señal léxica clara queda en confianza `low`
frente a `medium`. No se ajustaron las reglas después de ver ese resultado. En desarrollo, la confianza `medium` acierta
2/2 y `high` 23/26; los tres desacuerdos son casos etiquetados como `medium` que el motor considera `high`.

Un acierto de enum exige igualdad exacta. `missing_information` se compara como conjunto, porque el orden no
forma parte del contrato; las métricas de precisión/recall/F1 permiten distinguir entre olvidar un concepto y añadir uno
de más. `summary` y
`justification` no se puntúan por similitud de texto libre.

El 1.000 de desarrollo es optimista porque esas reglas se ajustaron con ese conjunto. Los holdouts tienen 12 casos: un
solo fallo mueve la accuracy unos 8 puntos, así que los resultados deben leerse como una señal de robustez del
baseline, no como una estimación precisa. Para Ollama, con el runtime ya disponible:

```powershell
python -m evaluation --backend ollama
```

## Comparación real `fake` frente a `ollama` (`qwen3.5:4b`)

Ejecutada el 30 de octubre de 2026 sobre `evaluation/data/incidents-holdout-v2.json` (12 casos), con:

- Modelo `qwen3.5:4b` (Q4_K_M, 4.2B) servido por Ollama en local.
- Equipo de desarrollo: Intel Core i7-1255U, 32 GB de RAM, gráficos Intel Iris Xe. La latencia depende del hardware.
- Comando:
  `python -m evaluation --backend fake --compare-with ollama --dataset evaluation/data/incidents-holdout-v2.json --summary`
- Artefactos: `evaluation/results/ollama-vs-fake-holdout-v2.json` (detalle por caso) y
  `evaluation/results/ollama-vs-fake-holdout-v2.txt` (resumen). Se versionan como snapshot de referencia de esa
  ejecución; se regeneran solo con el comando de la sección siguiente y no son datos de runtime.

| Backend | Category | Severity | Priority | Missing info | Confidence | Macro-F1 cat / sev / prio | p50 | p95 | Errores | Casos completos |
|---|---:|---:|---:|---:|---:|---|---:|---:|---:|---:|
| `fake` | 1.000 | 0.917 | 0.917 | 1.000 | 0.917 | 1.000 / 0.889 / 0.914 | 0.14 ms | 1.23 ms | 0 | 10/12 |
| `ollama` | 0.833 | 0.583 | 0.417 | 0.083 | 0.167 | 0.853 / 0.586 / 0.250 | 19 167.57 ms | 21 738.72 ms | 0 | 0/12 |

Deltas de Ollama respecto al fake: category `-0.167`, severity `-0.333`, priority `-0.500`, missing `-0.917`,
confidence `-0.750`; macro-F1 `-0.147 / -0.303 / -0.664`; p50 `+19 167.43 ms`; p95 `+21 737.49 ms`. De los 12 casos,
Ollama no mejora ninguno, empeora 10 y cambia otros 2 sin llegar a acertarlos completos. Dos ejecuciones consecutivas
dieron las mismas métricas de calidad; la latencia p50 varió entre 19.2 s y 22.4 s.

| Caso | Esperado (cat / sev / prio) | Ollama (cat / sev / prio) | Fallos |
|---|---|---|---|
| `invoice-download-permission` | bug / critical / urgent | bug / high / high | sev, prio, missing, conf |
| `form-values-not-persisted` | bug / high / high | bug / high / high | missing, conf |
| `filter-dropdown-missing` | bug / medium / medium | bug / medium / medium | missing, conf |
| `report-export-timeout` | performance / high / high | performance / high / high | missing, conf |
| `database-url-missing` | configuration / medium / high | configuration / critical / high | sev |
| `cors-header-not-configured` | configuration / medium / high | bug / high / high | cat, sev, missing, conf |
| `dark-theme-request` | feature / low / low | feature / low / medium | prio, missing, conf |
| `changelog-guide-outdated` | documentation / low / medium | documentation / medium / low | sev, prio, missing, conf |
| `delete-account-request` | feature / low / low | feature / low / medium | prio, missing, conf |
| `api-502-after-deploy` | bug / high / urgent | performance / critical / high | cat, sev, prio, missing, conf |
| `memory-growth-after-update` | performance / critical / urgent | performance / critical / high | prio, missing, conf |
| `search-results-outdated` | bug / medium / medium | bug / medium / high | prio, missing |

El patrón dominante no parece ser un problema de comprensión: Ollama acierta la categoría en 10 de 12 casos, pero no
sigue el contrato campo a campo:

- **`missing_information`:** añade datos faltantes en 11 de 12 casos. En `filter-dropdown-missing` llega a devolver una
  lista con `"Ninguna información faltante identificada en el reporte proporcionado."` en vez de `[]`. El prompt actual
  no define cuándo la lista debe quedar vacía ni limita su contenido a datos imprescindibles.
- **Confianza:** devuelve `medium` en 11 casos y `high` en 1, mientras que el esperado es `high` en 11 y `medium` en 1.
  Acierta el nivel en 2 de 12, pero ningún caso queda completamente correcto. La confianza no está calibrada contra el
  contrato.
- **Prioridad y severidad:** tiende a valores intermedios. Rebaja urgencias (`invoice`, `api-502` y `memory` pasan de
  `urgent` a `high`), sube peticiones `low` a `medium` (`dark-theme`, `delete-account`) y baja documentación `medium` a
  `low` (`changelog`). En severidad acierta 7 de 12.
- **Categoría:** es el campo que mejor resuelve (10 de 12). Falla donde los conceptos se solapan:
  `cors-header-not-configured` pasa de `configuration` a `bug` y `api-502-after-deploy` de `bug` a `performance`.
- **Latencia:** unos 19 s por caso en mediana y 22 s en p95, frente a 0.14 ms y 1.23 ms del fake. Es un coste relevante
  incluso si la calidad fuera equivalente.

La lectura honesta es que el adaptador actual de Ollama no compite con el baseline en este conjunto. No se cambió el
prompt ni las reglas después de ver estos resultados: hacerlo sobre el holdout v2 lo convertiría en un conjunto de
ajuste. El siguiente paso razonable es definir una rúbrica explícita (categorías, política de severidad/prioridad,
cuándo `missing_information` va vacío y cómo calibrar `confidence`), añadir ejemplos y validarla sobre un holdout nuevo
o con validación cruzada. Solo tendría sentido promover Ollama a backend por defecto si supera al fake con un coste de
latencia aceptable.

Limitaciones de esta comparación: 12 casos (un fallo mueve la accuracy unos 8 puntos), un único modelo y cuantización,
un único equipo, sin intervalos de confianza y con un prompt mínimo sin rúbrica ni ejemplos. El 10/12 del fake tampoco
es una estimación neutral: sus reglas se ajustaron con otros conjuntos. Los resultados describen este adaptador y este
conjunto, no el techo del modelo.

La petición manual usada para probar directamente `/api/chat` con `qwen3.5:4b` está en
[`examples/ollama-chat-request.json`](examples/ollama-chat-request.json). Es un ejemplo histórico de prueba, no el
payload que envía el backend: la aplicación usa el esquema completo de `TriageResult`, `num_predict: 512` y un mensaje
de sistema, construidos en `backend/analyzers/core.py`.

## Comparación real `fake` frente a `ollama` (`qwen2.5:14b`)

Ejecutada el 13 de noviembre de 2026 sobre el mismo holdout v2 (12 casos), con:

- Modelo `qwen2.5:14b` (Q4_K_M, 14.8B) servido por Ollama en local.
- Mismo equipo de desarrollo que la ejecución anterior. La latencia depende del hardware.
- Ejecución con el equipo despierto y la suspensión bloqueada.
- Comando:
  `python -m evaluation --backend fake --compare-with ollama --dataset evaluation/data/incidents-holdout-v2.json --summary`
- Artefactos: `evaluation/results/qwen2.5-14b-vs-fake-holdout-v2.json` (detalle por caso) y
  `evaluation/results/qwen2.5-14b-vs-fake-holdout-v2.txt` (resumen).

| Backend | Category | Severity | Priority | Missing info | Confidence | Macro-F1 cat / sev / prio | p50 | p95 | Errores | Casos completos |
|---|---:|---:|---:|---:|---:|---|---:|---:|---:|---:|
| `fake` | 1.000 | 0.917 | 0.917 | 1.000 | 0.917 | 1.000 / 0.889 / 0.914 | 0.16 ms | 2.02 ms | 0 | 10/12 |
| `ollama` | 0.833 | 0.583 | 0.583 | 0.000 | 0.083 | 0.870 / 0.473 / 0.575 | 39 493.05 ms | 55 963.70 ms | 0 | 0/12 |

Deltas de Ollama respecto al fake: category `-0.167`, severity `-0.333`, priority `-0.333`, missing `-1.000`,
confidence `-0.833`; macro-F1 `-0.130 / -0.416 / -0.339`; p50 `+39 492.92 ms`; p95 `+55 962.52 ms`; errores `+0`.
De los 12 casos, Ollama no mejora ninguno, empeora 10 y cambia otros 2 sin llegar a acertarlos completos.

| Caso | Esperado (cat / sev / prio) | Ollama (cat / sev / prio) | Fallos |
|---|---|---|---|
| `invoice-download-permission` | bug / critical / urgent | configuration / high / high | category, severity, priority, missing_information, confidence |
| `form-values-not-persisted` | bug / high / high | bug / high / high | missing_information, confidence |
| `filter-dropdown-missing` | bug / medium / medium | bug / low / medium | severity, missing_information, confidence |
| `report-export-timeout` | performance / high / high | performance / high / high | missing_information, confidence |
| `database-url-missing` | configuration / medium / high | configuration / low / medium | severity, priority, missing_information, confidence |
| `cors-header-not-configured` | configuration / medium / high | configuration / medium / high | missing_information, confidence |
| `dark-theme-request` | feature / low / low | feature / low / low | missing_information, confidence |
| `changelog-guide-outdated` | documentation / low / medium | documentation / low / low | priority, missing_information, confidence |
| `delete-account-request` | feature / low / low | feature / medium / medium | severity, priority, missing_information, confidence |
| `api-502-after-deploy` | bug / high / urgent | bug / high / urgent | missing_information, confidence |
| `memory-growth-after-update` | performance / critical / urgent | performance / high / urgent | severity, missing_information, confidence |
| `search-results-outdated` | bug / medium / medium | performance / medium / high | category, priority, missing_information |

El patrón es el mismo que con el 4b, pero con más latencia: acierta la categoría en 10 de 12, pero no sigue el contrato
campo a campo.

- **`missing_information`:** falla en los 12 casos. Añade dos o tres campos (`actual_behavior`, `expected_behavior`,
  `steps_to_reproduce`) incluso cuando la incidencia ya es accionable, en vez de devolver `[]`. La precisión es `0.000`
  y el recall `1.000`: no omite ningún campo esperado, pero siempre añade falsos positivos.
- **Confianza:** devuelve `medium` en los 12 casos. Solo acierta en el caso cuya etiqueta también es `medium`; el resto
  debería ser `high` o `low`.
- **Categoría y severidad:** acierta la categoría en 10 de 12 y la severidad en 7 de 12. Los errores se concentran en
  conceptos que se solapan (`invoice` pasa a `configuration`, `search` a `performance`) y en rebajar severidad.
- **Prioridad:** es el único campo que mejora respecto al 4b (0.417 → 0.583), pero sigue por debajo del fake.
- **Latencia:** mediana de 39.5 s en los 12 casos, con un rango de 35.3 s a 67.1 s. Es aproximadamente el doble que la
  mediana del 4b (19.2 s) y muy lejos de los 0.14 ms del fake.

Una primera pasada se descartó porque el equipo se suspendió durante la ejecución: la latencia registrada llegó a
~46 min y uno de los casos falló por timeout. El artefacto versionado corresponde a la repetición con el equipo despierto
y la suspensión bloqueada. Esa repetición terminó los 12 casos sin errores, así que el timeout no era determinista.

La lectura es que subir de 4B a 14B no arregla el problema principal: falta una rúbrica explícita para
`missing_information` y `confidence`. El 14b solo mejora prioridad, empata en categoría y severidad, y empeora missing y
confianza, con el doble de latencia. No hay datos para promoverlo a backend por defecto.

## Rúbrica del prompt y validación en desarrollo

El fallo diagnóstico del apartado anterior no era el tamaño del modelo, sino que el prompt mínimo no definía el
contrato. `OllamaAnalyzer` envía ahora un mensaje de sistema con una rúbrica explícita:

- Definición y precedencia de las cinco categorías.
- Política de severidad por impacto y de prioridad por urgencia, con reglas separadas.
- Lista cerrada de campos válidos para `missing_information` y la regla de no pedir datos ya descritos.
- Calibración de `confidence`, incluida la restricción de no devolver `high` si falta información.
- Tres pares de ejemplos few-shot sacados de `incidents.json`, nunca del holdout.

La incidencia se serializa con `exclude_none=True` para que los campos opcionales ausentes no aparezcan como `null` y el
modelo no los interprete como información que falta. No hay post-procesado que rellene campos: el único ajuste posterior
es bajar `confidence` a `medium` si el modelo devuelve `high` con `missing_information` no vacío.

Se hicieron dos iteraciones sobre los 28 casos de desarrollo, con `qwen2.5:14b`:

| Iteración | Category | Severity | Priority | Missing info | Confidence | Casos completos | p50 | p95 | Errores |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 1. Rúbrica | 1.000 | 0.964 | 0.679 | 0.964 | 0.857 | 14/28 | 34 988 ms | 41 515 ms | 0 |
| 2. Rúbrica ajustada | 1.000 | 0.929 | 0.929 | 0.964 | 0.857 | 21/28 | 34 650 ms | 40 872 ms | 0 |

La primera iteración ya arregló los dos fallos que el prompt mínimo no cubría: `missing_information` pasó de `0.000` a
`0.964` y la categoría quedó en `1.000`. La segunda corrigió tres reglas que el dataset de desarrollo etiqueta de forma
consistente: documentación es prioridad `medium`, una configuración que impide conectar es prioridad `high` y una
latencia medida de varios segundos es severidad `high`. Prioridad subió de `0.679` a `0.929` y los casos completos de
14 a 21.

Los siete desacuerdos que quedan en desarrollo son:

- `occasional-incident-creation-latency`: el esperado usa las etiquetas en español que genera `FakeAnalyzer`
  (`latencia observada`, `logs o métricas disponibles`); el modelo devuelve las claves canónicas en inglés. El concepto
  coincide, pero la comparación es exacta por conjunto, así que cuenta como fallo. Es una limitación de etiquetado del
  dataset, no del prompt.
- `login-500-all-users`: el modelo sube un 5xx generalizado a severidad `critical`; la etiqueta esperada es `high`.
- `cross-account-data-leak`: el modelo baja una exposición de datos a `high`; la etiqueta esperada es `critical`.
- `corrupt-export-files`, `editor-changes-not-saved` y `reports-slow-on-mondays`: el modelo devuelve `confidence=high`
  donde el esperado es `medium`. En los tres el texto es razonablemente explícito, así que el `medium` esperado refleja
  la incertidumbre interna del baseline, no una ambigüedad del reporte.
- `outdated-documentation-example`: prioridad `low` frente a `medium`, un residuo de la regla de documentación.

Estas métricas de desarrollo son optimistas por construcción: el prompt se ajustó con ese conjunto. La validación
honesta es el holdout v3, ejecutado una sola vez después de congelar la rúbrica y commitear el dataset.

## Validación ciega en holdout v3

Ejecutada el 14 de noviembre de 2026 sobre `evaluation/data/incidents-holdout-v3.json` (12 casos), con
`qwen2.5:14b`, la rúbrica congelada y el dataset commiteado antes de la ejecución. Una sola pasada, 12/12 casos
válidos, 0 errores y el equipo despierto con la suspensión bloqueada.

| Backend | Category | Severity | Priority | Missing info | Confidence | Macro-F1 cat / sev / prio | p50 | p95 | Errores | Casos completos |
|---|---:|---:|---:|---:|---:|---|---:|---:|---:|---:|
| `fake` | 0.833 | 0.583 | 0.333 | 0.583 | 0.583 | 0.867 / 0.592 / 0.319 | 0.14 ms | 1.05 ms | 0 | 1/12 |
| `ollama` | 1.000 | 0.833 | 0.833 | 0.750 | 0.833 | 1.000 / 0.792 / 0.829 | 36 663.25 ms | 43 452.97 ms | 0 | 6/12 |

Deltas de Ollama respecto al fake: category `+0.167`, severity `+0.250`, priority `+0.500`, missing `+0.167`,
confidence `+0.250`; macro-F1 `+0.133 / +0.200 / +0.509`; p50 `+36 663.12 ms`; p95 `+43 451.92 ms`. De los 12 casos,
Ollama mejora 6, empeora 1, cambia otros 4 sin llegar a acertarlos completos y mantiene 1.

| Caso | Esperado (cat / sev / prio) | Fake | Ollama | Fallos de Ollama |
|---|---|---|---|---|
| `payment-webhook-signature-bypass` | bug / critical / urgent | bug / medium / medium | bug / critical / urgent | — |
| `checkout-fails-after-deploy` | bug / high / urgent | bug / high / high | bug / high / urgent | — |
| `avatar-upload-fails-png` | bug / medium / medium | bug / high / high | bug / medium / medium | — |
| `export-button-does-nothing` | bug / medium / medium | feature / low / low | bug / medium / medium | missing_information, confidence |
| `dashboard-loads-in-12-seconds` | performance / high / high | performance / high / urgent | performance / high / high | — |
| `reports-slow-no-metrics` | performance / medium / medium | performance / medium / medium | performance / medium / medium | missing_information |
| `stripe-key-missing-in-staging` | configuration / medium / high | configuration / medium / medium | configuration / medium / high | — |
| `api-docs-outdated-auth` | documentation / low / medium | documentation / low / medium | documentation / low / low | priority |
| `slack-notifications-request` | feature / low / low | feature / low / low | feature / low / low | — |
| `bulk-import-request-vague` | feature / low / low | bug / critical / urgent | feature / low / low | missing_information, confidence |
| `order-history-data-loss` | bug / critical / urgent | bug / medium / medium | bug / high / high | severity, priority |
| `mobile-app-crashes-on-settings` | bug / critical / high | bug / critical / high | bug / high / high | severity |

La categoría queda en `1.000`: la rúbrica resuelve las confusiones que el prompt mínimo tenía en v2. Prioridad sube de
`0.333` a `0.833` y severidad de `0.583` a `0.833`. Los fallos restantes son de matiz, no de contrato:

- **`missing_information` (0.750):** acierta el conjunto exacto en 9 de 12. En `export-button-does-nothing` devuelve
  `frequency` en vez de `environment`; en `reports-slow-no-metrics` añade `affected_users` y `frequency`; en
  `bulk-import-request-vague` devuelve `[]` cuando falta el alcance esperado. Sigue siendo el campo más frágil.
- **Severidad:** infravalora una pérdida de datos (`order-history-data-loss` → `high`) y un crash limitado a Android 14
  (`mobile-app-crashes-on-settings` → `high`). La rúbrica dice que ambos son `critical`, pero el modelo los trata como
  impacto parcial por afectar a un subconjunto.
- **Prioridad:** solo falla en esos dos casos y en la documentación (`api-docs-outdated-auth` → `low`).
- **Confianza:** 10 de 12. Acierta `high` en 9 de 10; falla el `low` de `export-button-does-nothing`
  (devuelve `medium`) y el `medium` de `bulk-import-request-vague` (devuelve `high`).
- **Latencia:** p50 de 36.7 s, similar a la medición de v2. La rúbrica y los ejemplos no añaden coste apreciable.

Hay que leer esta comparación con cautela. El holdout v3 se etiquetó con la misma política que define la rúbrica, así
que mide adherencia al contrato, no una superioridad general del modelo. El fake aplica reglas léxicas y no cubre la
política semántica completa: no reconoce una exposición de datos como `critical/urgent`, ni una petición vaga como
`feature`, y por eso baja en v3. Además, el holdout es pequeño: un caso mueve la accuracy unos ocho puntos.

La decisión es mantener `FakeAnalyzer` como backend por defecto. Con la rúbrica, Ollama ya supera al baseline en casos
no vistos, pero 6/12 completos, un p50 de 37 s y los fallos de `missing_information` y severidad no justifican cambiar
el default ni el contrato de despliegue. Promoverlo exigiría más datos, medir latencia en el hardware de destino y
cerrar esos matices sin volver a ajustar sobre v3.

## Comparación de modelos pequeños en el holdout v3

Después de congelar la rúbrica, se compararon cuatro modelos pequeños con el 14b de referencia sobre los mismos 12
casos de `incidents-holdout-v3.json`. Se usó el mismo prompt, la misma rúbrica, `temperature: 0`, `num_predict: 512` y
`think: false`, en el mismo equipo (i7-1255U, 32 GB de RAM, inferencia al 100 % en CPU, contexto de 4096). Cada modelo
se precargó con una llamada descartada para que la latencia no incluyera la carga de pesos. Artefacto:
`evaluation/results/model-benchmark-holdout-v3.json` y su resumen `.txt`.

| Modelo | Category | Severity | Priority | Missing info | Confidence | Macro-F1 cat / sev / prio | Casos completos |
|---|---:|---:|---:|---:|---:|---|---:|
| `qwen2.5:14b` | 1.000 | 0.833 | 0.833 | 0.750 | 0.833 | 1.000 / 0.792 / 0.829 | 6/12 |
| `qwen3.5:4b` | 1.000 | 0.750 | 0.750 | 0.667 | 0.750 | 1.000 / 0.720 / 0.756 | 4/12 |
| `qwen3:4b` | 1.000 | 0.667 | 0.833 | 0.750 | 0.750 | 1.000 / 0.654 / 0.852 | 4/12 |
| `qwen2.5:3b` | 1.000 | 0.500 | 0.667 | 0.750 | 0.833 | 1.000 / 0.454 / 0.689 | 3/12 |
| `gemma3:4b` | 1.000 | 0.333 | 0.583 | 0.667 | 0.667 | 1.000 / 0.351 / 0.601 | 2/12 |
| `fake` (referencia) | 0.833 | 0.583 | 0.333 | 0.583 | 0.583 | 0.867 / 0.592 / 0.319 | 1/12 |

| Modelo | Arranque en frío | p50 | p95 | Tokens/s p50 | Respuestas válidas |
|---|---:|---:|---:|---:|---:|
| `gemma3:4b` | 53 138 ms | 10 744 ms | 12 521 ms | 9.2 | 12/12 |
| `qwen2.5:3b` | 46 146 ms | 12 883 ms | 15 835 ms | 11.0 | 12/12 |
| `qwen3:4b` | 74 378 ms | 18 063 ms | 22 348 ms | 7.2 | 12/12 |
| `qwen3.5:4b` | 62 352 ms | 24 624 ms | 27 516 ms | 8.4 | 12/12 |
| `qwen2.5:14b` | no medido | 36 663 ms | 43 453 ms | no medido | 12/12 |

El 14b se midió en la pasada de validación, sin precarga explícita y sin capturar tokens por segundo; su p50 y su p95
no muestran un pico de carga, así que se compara con la latencia en caliente de los modelos pequeños. Los 12 casos
fueron válidos y sin errores en los cinco modelos: el JSON estructurado no es el problema a este tamaño.

La categoría queda en `1.000` en todos los modelos. La rúbrica hace el trabajo: una vez que el prompt enumera las
reglas y los ejemplos, incluso un 3B sigue el contrato. Las diferencias aparecen donde el modelo tiene que **juzgar
impacto**, no etiquetar:

- **`gemma3:4b`** es el más rápido en caliente (10,7 s de mediana), pero su severidad (`0.333`) queda por debajo del
  `fake` (`0.583`) y solo completa 2/12. Su prioridad (`0.583`) supera el `0.333` del baseline, pero la rapidez no
  compensa la pérdida de calidad en el campo que decide la escalada. Descartado.
- **`qwen2.5:3b`** baja a 12,9 s de mediana y 11,0 tokens/s, pero su severidad (`0.500`) también queda por debajo del
  `fake`. Acierta el conjunto exacto de `missing_information` en 9 de 12, pero falla severidad y prioridad en los casos
  de impacto real: exposición de webhooks, pérdida de datos y crash móvil. No sirve para sustituir al baseline, y menos
  al 14b.
- **`qwen3:4b`** iguala al 14b en prioridad (`0.833`, con macro-F1 `0.852`) y cuesta 18,1 s, pero su severidad baja a
  `0.667` y su `missing_information_f1` es `0.000`: con precisión `1.00` y recall `0.00`, devuelve listas vacías en los
  tres casos que sí pedían información. Para un flujo con revisión humana, no preguntar nada es un fallo de producto, no
  un matiz.
- **`qwen3.5:4b`** es el mejor compromiso: 4/12 completos, severidad `0.750` y `missing_information_f1` `0.400`, igual
  que el 14b, con un p50 de 24,6 s. Falla tres casos que el 14b acierta (`checkout-fails-after-deploy` y
  `avatar-upload-fails-png` por severidad, y la prioridad de `dashboard-loads-in-12-seconds`) y acierta uno que el 14b
  falla (la severidad de `order-history-data-loss`). Es el único pequeño que no se hunde en severidad.

Dos cautelas antes de decidir:

- **Ruido de medición:** la inferencia cuantizada en CPU no es reproducible bit a bit aunque `temperature` sea 0. En
  una primera pasada sin precarga, `qwen3.5:4b` dio 5/12 completos y severidad `0.833`; al repetir con precarga dio
  4/12 y `0.750`. Es un caso de diferencia. Con 12 casos, un acierto mueve la accuracy unos ocho puntos, así que no se
  leen diferencias de un caso como señal.
- **Sesgo de selección:** v3 se usó primero para validar la rúbrica del 14b y ahora para elegir modelo. Para esta
  decisión ya no es un holdout ciego, y las cifras favorecen ligeramente a los modelos que se probaron después de ver
  los resultados del 14b. La comparación sirve para descartar candidatos y estimar coste, no como validación final.

La decisión es **no cambiar los valores por defecto**: `FakeAnalyzer` sigue siendo el backend de la aplicación y
`qwen2.5:14b` el `OLLAMA_MODEL` por defecto. Ningún modelo pequeño iguala los 6/12 del 14b, y los dos más rápidos
empeoran la severidad respecto al baseline. Si en el futuro la latencia de 37 s es el cuello de botella, el candidato a
promover es `qwen3.5:4b` —no `qwen2.5:3b` ni `gemma3:4b`—, y habría que validarlo en un holdout nuevo, no en v3.

La primera llamada de cada modelo, la que carga los pesos, costó 46,1 s en el 3B y entre 53,1 y 74,4 s en los 4B.
Ollama mantiene el modelo cargado cinco minutos por defecto, así que un servicio real pagaría ese coste tras cada
periodo de inactividad salvo que se ajuste `keep_alive` o se mantenga el modelo precargado.

## Modelo utilizado y alcance de la comparación

Se han medido cinco modelos locales, con el mismo prompt y el mismo equipo:

- `qwen3.5:4b` (Q4_K_M, 4.2B): `evaluation/results/ollama-vs-fake-holdout-v2.*` con el prompt mínimo y
  `evaluation/results/model-benchmark-holdout-v3.*` con la rúbrica.
- `qwen2.5:14b` (Q4_K_M, 14.8B): `evaluation/results/qwen2.5-14b-vs-fake-holdout-v2.*` con el prompt mínimo y
  `evaluation/results/qwen2.5-14b-vs-fake-holdout-v3.*` con la rúbrica.
- `qwen2.5:3b`, `qwen3:4b` y `gemma3:4b`: solo en `evaluation/results/model-benchmark-holdout-v3.*`, con la rúbrica.

No hay artefacto de otros modelos (`qwen2.5:7b`, `llama3.2:3b`, `phi4-mini`, `deepseek-r1`…), así que este documento no
publica sus cifras: serían estimaciones sin ejecución reproducible. Las mediciones de v2 son ejecuciones separadas y en
fechas distintas; la del 14b se hizo con la suspensión del equipo bloqueada para que la latencia no incluyera tiempo de
suspensión. El benchmark de modelos pequeños de v3 sí es una ejecución conjunta con el mismo prompt, dataset,
temperatura y equipo, pero el 14b se midió en una pasada anterior y sin tokens por segundo.

`OLLAMA_MODEL` acepta cualquier etiqueta instalada en Ollama. El valor por defecto es `qwen2.5:14b`: con la rúbrica es
el que mejor calidad da en v3 (6/12 casos completos, la mejor severidad y prioridad), aunque cuesta ~37 s de mediana por
caso. La comparación de modelos pequeños no cambia ese valor por defecto; para promover un modelo más rápido hace falta
un holdout nuevo que no se haya usado para elegir y cerrar los fallos de severidad y `missing_information`. Para
reproducir cada artefacto hay que fijar `OLLAMA_MODEL` al modelo correspondiente. Cambiar de modelo no cambia el
contrato de la API, pero cualquier comparación nueva debe ejecutarse y guardar su propio artefacto.

## Regenerar los artefactos

Para `qwen2.5:14b`, que es el valor por defecto actual:

```powershell
[Console]::OutputEncoding = [Text.UTF8Encoding]::new()
$OutputEncoding = [Text.UTF8Encoding]::new()
python -m evaluation --backend fake --compare-with ollama `
  --dataset evaluation/data/incidents-holdout-v2.json --summary `
  2> evaluation/results/qwen2.5-14b-vs-fake-holdout-v2.txt `
  > evaluation/results/qwen2.5-14b-vs-fake-holdout-v2.json
```

Para reproducir el artefacto histórico de `qwen3.5:4b`, fija el modelo antes de ejecutar:

```powershell
$env:OLLAMA_MODEL = "qwen3.5:4b"
python -m evaluation --backend fake --compare-with ollama `
  --dataset evaluation/data/incidents-holdout-v2.json --summary `
  2> evaluation/results/ollama-vs-fake-holdout-v2.txt `
  > evaluation/results/ollama-vs-fake-holdout-v2.json
```

La validación ciega de la rúbrica se regenera con:

```powershell
$env:OLLAMA_MODEL = "qwen2.5:14b"
python -m evaluation --backend fake --compare-with ollama `
  --dataset evaluation/data/incidents-holdout-v3.json --summary `
  2> evaluation/results/qwen2.5-14b-vs-fake-holdout-v3.txt `
  > evaluation/results/qwen2.5-14b-vs-fake-holdout-v3.json
```

La comparación de modelos pequeños se regenera con el benchmark, que precarga cada modelo antes de medir:

```powershell
python -m evaluation.benchmark `
  --dataset evaluation/data/incidents-holdout-v3.json `
  --models qwen2.5:3b qwen3:4b gemma3:4b qwen3.5:4b `
  --output evaluation/results/model-benchmark-holdout-v3.json `
  --summary evaluation/results/model-benchmark-holdout-v3.txt
```

Cada modelo se carga con una llamada descartada y el JSON guarda esa latencia en `cold_start_ms`; con `--no-warmup` la
carga entra en el primer caso. Además de las métricas del runner, el artefacto incluye tokens por segundo
(`eval_count` / `eval_duration` de Ollama) y el detalle por caso con latencia y tokens.

## Limitaciones de la evaluación

- **Calidad y cobertura del análisis:** la evaluación sigue basándose en conjuntos pequeños y etiquetados manualmente.
  El holdout v2 tiene 12 casos, por lo que un solo fallo cambia la accuracy aproximadamente ocho puntos; además, el
  conjunto de desarrollo se utilizó para ajustar las reglas. Hace falta ampliar los casos, medir el acuerdo entre
  etiquetadores, incorporar ejemplos reales anonimizados y validar los cambios en un holdout nuevo o mediante
  validación cruzada.
- **Límites del `FakeAnalyzer`:** es un baseline de reglas determinista y explicable, no un sistema de comprensión
  semántica. Puede fallar ante formulaciones nuevas, ambigüedad o señales de impacto implícitas, y su `confidence`
  todavía no está calibrada con suficiente volumen. Deben añadirse reglas solo cuando estén respaldadas por datos y
  regresiones, no por ajustar repetidamente el mismo holdout.
- **Backend de análisis por defecto y trade-offs de Ollama:** `FakeAnalyzer` se mantiene como backend por defecto para
  garantizar tests instantáneos y desarrollo reproducible sin dependencias externas. Ollama es un adaptador opcional y
  experimental. Con el prompt mínimo, ni `qwen3.5:4b` ni `qwen2.5:14b` superaban al baseline en el holdout v2. Con la
  rúbrica explícita, el 14b acierta la categoría en 12/12 y supera al fake en el holdout v3 (6/12 completos frente a
  1/12), pero sigue con 37 s de mediana por caso y falla `missing_information` y severidad en casos de pérdida de datos
  o impacto parcial. Los modelos pequeños no cambian esa decisión: `qwen3.5:4b` es el único que mantiene la severidad
  cerca del 14b con ~33 % menos latencia, pero queda por detrás en completos; `qwen2.5:3b` y `gemma3:4b` empeoran la
  severidad incluso respecto al fake. Promover un modelo exigiría más datos, medir latencia en el hardware de destino y
  cerrar esos matices sin volver a ajustar sobre el holdout v3.
- **Ruido de medición y sesgo de selección:** la inferencia cuantizada en CPU no es reproducible bit a bit aunque
  `temperature` sea 0; dos pasadas de los 4B sobre v3 difirieron en un caso de 12. Además, v3 validó la rúbrica del 14b
  y después se usó para elegir modelo, así que para esa comparación es un conjunto de selección. Las cifras sirven para
  descartar candidatos y estimar coste, no como validación final de un modelo promovido.
- **Utilidad de la revisión humana:** `missing_information` se evalúa como conjunto y con micro-F1, pero una
  coincidencia de métricas no garantiza que las preguntas sean accionables. Conviene medir la utilidad de las preguntas,
  registrar feedback de las personas revisoras y recalibrar las propuestas a partir de las correcciones acumuladas.
