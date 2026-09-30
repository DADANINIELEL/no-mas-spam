# Diseño: umbrales por categoría y prompt de estafas

**Fecha:** 2026-09-30
**Estado:** Aprobado
**Base:** categorías de Jev y exención de anuncios de academias
(`2026-09-30-jev-spam-categories-design.md`)

## Objetivo

Bajar el umbral de spam para las categorías de spam (`spam_estafa`,
`spam_publicidad`) y afinar la pregunta `noul` `is_spam` con un `criteria`
`true`/`false` centrado en estafas, para que mensajes como un testimonio de
trading con cifras y referido se expulsen. `anuncio_academia` sigue exento.

## Decisiones aprobadas

- Umbrales por categoría: `spam_estafa` 0.50, `spam_publicidad` 0.70, y el
  resto (`no_spam`, `otro`) el `SPAM_THRESHOLD` actual (0.90 por defecto).
- `anuncio_academia` sigue siendo la única categoría exenta.
- La categoría **no dispara** por sí sola: se sigue exigiendo superar el umbral
  efectivo de la categoría, con comparación estricta `>`.
- Afinar la `noul` añadiendo `criteria` `true`/`false`; **no** se reescribe el
  texto de `SPAM_QUESTION`.
- Enfoque A: la configuración resuelve el umbral por categoría
  (`Settings.threshold_for`); `is_actionable_spam` no cambia de firma ni de
  semántica.
- Sin persistencia y sin cambios de esquema SQLite.

## Configuración

`Settings` gana dos campos con valores por defecto en la dataclass:

| Campo | Variable | Por defecto | Aplica a |
| --- | --- | --- | --- |
| `spam_threshold` (existente) | `SPAM_THRESHOLD` | `0.90` | `no_spam`, `otro` (y `anuncio_academia`, aunque exento) |
| `spam_threshold_estafa` (nuevo) | `SPAM_THRESHOLD_ESTAFA` | `0.50` | `spam_estafa` |
| `spam_threshold_publicidad` (nuevo) | `SPAM_THRESHOLD_PUBLICIDAD` | `0.70` | `spam_publicidad` |

- Cada umbral se valida en `[0, 1]` sin exponer el valor en el error.
- `Settings.threshold_for(category) -> float`:

  ```python
  def threshold_for(self, category: str) -> float:
      if category == "spam_estafa":
          return self.spam_threshold_estafa
      if category == "spam_publicidad":
          return self.spam_threshold_publicidad
      return self.spam_threshold
  ```

- Los dos nombres de categoría se escriben como literales en `config.py`; el
  conjunto de categorías es fijo y un test fija el mapeo.

## Decisión

`is_actionable_spam(classification, threshold)` **no cambia** (estricto `>` y
`category != "anuncio_academia"`). El cambio es el umbral que se le pasa.

**Moderador de grupos** (`MessageProcessor._process_locked`):

```python
threshold = self._settings.threshold_for(classification.category)

if is_actionable_spam(classification, threshold):
    await self._moderation.ban_everywhere(user_id, probability)
    return ProcessResult(
        "spam_detected", probability, True, classification.category
    )

await self._users.record_analysis(user_id, probability)
if probability > threshold:
    return ProcessResult("exempt_ad", probability, True, classification.category)
return ProcessResult("not_spam", probability, True, classification.category)
```

- `exempt_ad` sigue significando "superó el umbral efectivo pero la categoría es
  `anuncio_academia`" (para academia el umbral efectivo es el por defecto).
- `not_spam` y `exempt_ad` siguen consumiendo un análisis válido.
- `ProcessResult` y el esquema no cambian.

**Inspector privado** (`MessageInspector.inspect`): calcula el mismo umbral
efectivo y lo devuelve en `InspectionResult.threshold`, de modo que la respuesta
privada muestre el listón realmente aplicado:

```
Spam: sí
Categoría: spam_estafa
Probabilidad: 0.6800
Umbral: 0.50
```

## Prompt

`services/prompts.py` añade:

```python
SPAM_CRITERIA = {
    "true": (
        "Promete o sugiere ganancias fáciles o garantizadas, o muestra un "
        "testimonio de éxito con cifras concretas (p. ej. «invertí 3000 y "
        "retiré 29000»); refiere a un usuario o canal de trading o inversión; "
        "presiona para invertir; o es publicidad no solicitada, reclutamiento "
        "masivo o un enlace/contacto engañoso."
    ),
    "false": (
        "Conversación normal, preguntas o peticiones de ayuda; mención de un "
        "enlace sin promesa de dinero ni captación; o un anuncio legítimo e "
        "identificable de una academia o curso."
    ),
}
```

`services/jev.py` envía la pregunta como:

```python
"is_spam": {
    "type": "noul",
    "instructions": SPAM_QUESTION,
    "criteria": SPAM_CRITERIA,
},
```

## Privacidad

Sin cambios: no se registran cuerpos de mensajes, captions ni texto devuelto por
el modelo; la categoría sigue normalizándose antes de usarse.

## Pruebas de aceptación

- `Settings`: defaults (estafa 0.50, publicidad 0.70); parseo desde entorno;
  rechazo fuera de `[0, 1]`; `threshold_for` mapea `spam_estafa` → 0.50,
  `spam_publicidad` → 0.70, y el resto (incluidas desconocidas) → `SPAM_THRESHOLD`.
- `JevClient`: la petición incluye `criteria` en la pregunta `is_spam`.
- `MessageProcessor`: estafa 0.68 con umbral 0.50 → `spam_detected`; publicidad
  0.68 con 0.70 → `not_spam`; estafa 0.50 exacto → `not_spam`; `no_spam` 0.68 →
  `not_spam`; academia 0.95 → `exempt_ad`; academia 0.60 → `not_spam`.
- `MessageInspector`: `threshold` es el efectivo de la categoría (estafa → 0.50)
  y el veredicto es coherente.
- Handler privado: la respuesta muestra `Umbral: 0.50` para una estafa.
- La cobertura existente sigue pasando (los fakes de `settings()` de
  `test_message_processor.py` y `test_inspector.py` implementan `threshold_for`).

## Fuera de alcance

- Que la categoría dispare la expulsión sin superar el umbral.
- Umbrales por sub-patrón dentro de una categoría.
- Persistir categorías o umbrales.
- Reescribir el texto de `SPAM_QUESTION`.

## Referencias

- [OpenCode Zen — Jev](https://opencode.ai/docs/zen/)
- [TypeSafe AI — Noul](https://docs.typesafe.ai/primitives/noul)
