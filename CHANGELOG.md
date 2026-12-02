# 0.1.0 (en curso)

Reescritura del bot sobre Python 3.13, con almacenamiento SQLite, estadísticas
puras y tests.

- Fechas locales calculadas una sola vez al guardar (`local_date`, `local_hour`),
  lo que elimina el parche de `+2` y arregla los informes en los cambios de hora.
- SQLite en modo WAL con escritor único y pool de lectores, migraciones
  versionadas, retención configurable y backups diarios con rotación.
- Informes en HTML con escape real: un nombre con `_` o `*` ya no rompe nada.
- `/stats`, `/semana`, `/resumen`, `/grafica`, `/top`, `/all`, `/privacidad`,
  `/forget` y `/estado` con confirmación.
- `/forget` borra también el historial de ediciones, no solo los mensajes.
- Los mensajes de servicio (altas, fijados, cambios de título) ya no cuentan
  como conversación ni como multimedia.
- Los teclados inline funcionan: `allowed_updates` incluye `callback_query`.
- El informe diario se envía a las 00:00:05 y cubre el día completo que acaba
  de terminar; el semanal se envía el lunes a las 00:00:05 y cubre la semana
  anterior completa (lunes a domingo).
- Resúmenes con OpenRouter en modo ZDR estricto, presupuesto mensual, catálogo
  de modelos descubierto en tiempo de ejecución y contabilidad exacta por
  `usage.cost`. Si falta el coste, se estima con un techo configurable en vez de
  registrarlo como gratis.
- Un resumen a la vez por chat, con enfriamiento, para que pulsar el teclado
  repetidamente no agote el presupuesto.
- Borrado físico de verdad: `secure_delete` y `VACUUM`, y los backups se limpian
  al usar `/forget`; base de datos, WAL, SHM y copias quedan en `0600` y el
  directorio en `0700`.
- ZDR estricto por endpoint: se exige que todos los endpoints activos del
  modelo sean safety-retention-free, no solo que el modelo lo sea.
- Migraciones a prueba de caídas: los pasos son idempotentes y, antes de
  actualizar una base existente, se escribe un snapshot
  `statisbot-pre-v<N>-<timestamp>.db`; si el backup falla, no se migra.
- Estado de entrega y recuperación: un informe se reclama antes de enviarlo y
  se libera si falla, así un reinicio no lo pierde ni lo duplica; al arrancar se
  recupera el último día o semana pendiente.
- Presupuesto por reserva: antes de cada llamada se reserva su coste máximo y
  se rechaza la que superaría el tope mensual.
- Privacidad: `/forget` solo borra lo del solicitante, `app_meta` guarda la zona
  horaria de ingesta (un cambio rellena las fechas locales) y la retención
  limpia mensajes, ediciones, uso de LLM y ejecuciones de trabajos, con un suelo
  de 90 días para los libros operativos. Los nombres se conservan para poder
  resolver el progreso duradero; `/forget` anonimiza la lápida.
- Registro de actividad duradero: `activity_events` guarda quién habló, cuándo,
  qué tipo de mensaje y el grafo de respuestas, sin texto. `member_daily_activity`
  es una caché reconstruible con mensajes, respuestas, multimedia, actividad
  nocturna y una distribución aditiva de tiempos de respuesta.
- `stats_retention_days` controla el progreso aparte de los mensajes; por
  defecto se conserva indefinidamente. Un cambio de zona horaria reconstruye el
  rollup desde `ts_utc` aunque los mensajes ya se hayan borrado.
- `/progreso [on|off]` (alias `/juego`) borra el progreso de ese chat y deja de
  registrarlo, sin tocar los mensajes; `/forget` sigue borrando todo.
- Las respuestas guardan el chat del mensaje citado, no solo su id, para no
  acreditar por error un mensaje con el mismo número en otro chat.
- Los backups diarios (`statisbot-YYYY-MM-DD.db`) y los snapshots previos a una
  migración (`statisbot-pre-v<N>-*.db`) se rotan y limpian por separado, pero
  `/forget` limpia ambos.
- Planificador genérico: reclamar, calcular y persistir antes de enviar, y
  marcar entrega solo cuando Telegram acepta. Cada tarea declara su política de
  recuperación; el semanal ya no confunde el lunes actual con la semana que
  terminó el domingo.
- Compositor de edición diaria: secciones ordenadas, vacías omitidas, un fallo
  aislado y bloques opcionales descartados antes de pasarse del límite.
- Reglas de puntuación puras y versionadas: respuestas contables, puntos por
  tiempo de respuesta, tope diario y desempates deterministas. El resultado
  guarda `rules_version` para no reescribir el pasado al cambiar pesos.
- Duelos 1v1 semanales: el lunes se cierra la semana anterior (corona hasta el
  lunes siguiente) y se sortean parejas entre quienes hablaron en los últimos
  14 días, con un descanso si son impares. Puntúan respuestas dadas y
  recibidas, su rapidez, días activos y racha, con tope por día; el volumen de
  mensajes no suma. Las parejas se guardan antes de anunciarse y un lunes
  perdido no corona a nadie tarde. `/duelo` muestra el marcador desglosado.
- Rachas: `/rachas` con racha actual 🔥, mejor racha y último día activo. La
  edición de las 21:00 (ya programada) muestra las rachas más largas y avisa
  como mucho a tres miembros de una racha en peligro o rota.
- Apodos semanales (El Búho, El Notario, El Relojero, El Pegamento y El
  Fantasma, este solo con `/bromas on`): uno por persona, desempates estables,
  guardados con `rules_version`. Salen en el informe semanal y en `/apodos`.
- Momento del día: la edición de las 21:00 cita el mensaje con más respuestas
  del chat (mínimo 2), sin mencionar a nadie; `/momento [hoy|ayer]` a demanda.
- `/resumen` se genera en segundo plano, con deadline, para no bloquear el bot.
- División de mensajes largos por UTF-16, así un emoji no se parte en dos.
- Healthcheck con heartbeat de 60 s y `getMe` de Telegram; el compose da 120 s
  de margen al apagado por el deadline de 90 s del resumen.
- Imagen Docker multi-stage, sin root, configurada solo por variables de entorno
  (no incluye `config.toml`), con healthcheck de solo lectura y compose sin
  Mongo ni puertos expuestos.

# 0.0.1
[pro] Despliegue de imagen con docker y docker-compose para desarrollo en local.
