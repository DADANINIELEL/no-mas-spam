# Diseño: categorías de Jev y exención de anuncios de academias

**Fecha:** 2026-09-30
**Estado:** Aprobado
**Base:** bot de detección de spam para Telegram (ver `2026-09-29-telegram-spam-bot-design.md`)

## Objetivo

Añadir una segunda clasificación estructurada (categoría) a la petición de Jev y
usarla, junto con `is_spam`, en la decisión de expulsión: solo se expulsa cuando
`is_spam` supera el umbral **y** la categoría no es un anuncio válido de academia.
La categoría se registra en los logs y se muestra en la inspección privada. No se
persiste en SQLite.

## Decisiones aprobadas

- Añadir una pregunta `choice` llamada `category` con las categorías: `no_spam`,
  `anuncio_academia`, `spam_estafa`, `spam_publicidad`, `otro`.
- `anuncio_academia` es la **única** categoría que exime de expulsión. Ejemplos:
  formación en informática, oposiciones, idiomas, cursos.
- La decisión combina ambas señales:
  `is_spam > SPAM_THRESHOLD AND category != "anuncio_academia"`.
- `SPAM_QUESTION` se ajusta para no marcar como spam el anuncio legítimo e
  identificable de una academia o curso. La categoría actúa además como segunda
  red de seguridad.
- Nuevo estado `exempt_ad` cuando `is_spam` supera el umbral pero la categoría lo
  exime, para no etiquetar ese caso como `not_spam`.
- Una categoría desconocida devuelta por el modelo se normaliza a `otro` (no
  exenta). Nunca se registra texto arbitrario del modelo en logs o respuestas.
- No se persiste la categoría. El esquema SQLite no cambia.
- El umbral no cambia (`SPAM_THRESHOLD`, comparación estricta `>`).

## Contrato con Jev

### Petición

Se envían dos preguntas en un único POST a `/v1/systemone`:

```jsonc
{
  "model": "jev-1.14",
  "state": "<texto o caption>",
  "questions": {
    "is_spam": {
      "type": "noul",
      "instructions": "<SPAM_QUESTION>"
    },
    "category": {
      "type": "choice",
      "instructions": "¿Qué tipo de mensaje es?",
      "criteria": {
        "no_spam": "Conversación normal, preguntas o mensajes que no son publicidad ni estafa",
        "anuncio_academia": "Anuncio legítimo de academia o formación (informática, oposiciones, idiomas, cursos…)",
        "spam_estafa": "Fraude financiero o cripto, phishing, señuelos para obtener datos",
        "spam_publicidad": "Publicidad no solicitada, promociones irrelevantes o reclutamiento masivo",
        "otro": "No encaja en ninguna de las anteriores"
      }
    }
  }
}
```

`SPAM_QUESTION` mantiene su criterio conservador y añade una frase indicando que el
anuncio legítimo e identificable de una academia o curso no debe considerarse spam.

### Respuesta

```jsonc
{
  "answers": {
    "is_spam": { "type": "noul", "noul": 0.97 },
    "category": {
      "type": "choice",
      "choice": "spam_estafa",
      "confidence": 0.8,
      "probabilities": { "spam_estafa": 0.8, "spam_publicidad": 0.2 }
    }
  }
}
```

### Validación

- `answers.is_spam.noul`: `float` finito en `[0, 1]`. Sin cambios respecto a la
  validación actual.
- `answers.category.choice`: cadena no vacía. Ausente o de tipo distinto de
  `str` → `JevError` (fail-open, no se expulsa).
- Una cadena fuera del conjunto conocido de categorías → `otro`.

## Política de decisión

Módulo nuevo `services/classification.py`, fuente única de la política:

```python
@dataclass(frozen=True)
class Classification:
    probability: float
    category: str

CATEGORIES = ("no_spam", "anuncio_academia", "spam_estafa", "spam_publicidad", "otro")
VALID_AD_CATEGORY = "anuncio_academia"

def normalize_category(value: str) -> str:
    return value if value in CATEGORIES else "otro"

def is_actionable_spam(classification: Classification, threshold: float) -> bool:
    return (
        classification.probability > threshold
        and classification.category != VALID_AD_CATEGORY
    )
```

`JevClient.classify` cambia su contrato de `-> float` a `-> Classification`. El
moderador de grupos y el inspector privado reutilizan `is_actionable_spam`.

## Flujo de moderación

En `MessageProcessor`:

- `spam_detected`: `is_actionable_spam` es verdadero. Se intenta `ban_everywhere`.
- `exempt_ad`: `probability > SPAM_THRESHOLD` y
  `category == "anuncio_academia"`. No se expulsa.
- `not_spam`: `probability <= SPAM_THRESHOLD`. No se expulsa.
- `ignored_limit` y `jevs_error`: sin cambios.
- Tanto `exempt_ad` como `not_spam` cuentan como análisis válido y llaman a
  `record_analysis(probability)` (recibieron respuesta válida de Jev y no hay
  expulsión).
- `ProcessResult` gana `category: str | None = None`.
- No se persiste la categoría.

## Observabilidad

- Log de análisis (grupos):
  `message analyzed user_id=… chat_id=… status=… category=… probability=…`.
- Log de inspección privada:
  `private message inspected user_id=… chat_id=… is_spam=… category=… probability=…`.
- Respuesta del camino privado, con el veredicto de la decisión final:

  ```
  Spam: no
  Categoría: anuncio_academia
  Probabilidad: 0.95
  Umbral: 0.90
  ```

- Los logs por llamada a Jev no cambian (status HTTP, reintentos, errores).

## Privacidad

- No se registran cuerpos de mensajes, captions ni texto devuelto por el modelo.
- La categoría se normaliza a un conjunto fijo antes de usarse en logs o
  respuestas, de modo que nunca se propaga texto arbitrario del modelo.

## Pruebas de aceptación

- `is_actionable_spam`: por encima del umbral con categoría no-academia → verdadero;
  por encima con `anuncio_academia` → falso; en o por debajo del umbral → falso.
- `normalize_category`: valores conocidos se conservan; desconocidos → `otro`.
- `JevClient`: la petición incluye las dos preguntas con `instructions` y `criteria`;
  parsea `noul` y `choice`; `choice` ausente o no-string → `JevError`; categoría
  desconocida → `otro`.
- `MessageProcessor`: academia con `is_spam` alto → `exempt_ad`, sin expulsión y
  con `record_analysis`; categoría spam con `is_spam` alto → `spam_detected` y
  expulsión; `is_spam` bajo → `not_spam`; el log incluye `category`.
- `MessageInspector`: el resultado incluye `category` e `is_spam` refleja la
  decisión.
- Handler privado: la respuesta y el log incluyen la categoría.
- La cobertura existente sigue pasando (los *fakes* se adaptan al nuevo contrato).

## Fuera de alcance

- Persistir categorías o modificar el esquema SQLite.
- Cambiar `SPAM_THRESHOLD`, `CLASSIFY_FIRST_N` o la política de contadores.
- Categorías separadas por tipo de academia (informática, oposiciones, etc.).

## Referencias

- [OpenCode Zen — Jev](https://opencode.ai/docs/zen/)
- [TypeSafe AI — Noul](https://docs.typesafe.ai/primitives/noul)
- [TypeSafe AI — Quick start](https://docs.typesafe.ai/introduction/quickstart)
