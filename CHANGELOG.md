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
  limpia usuarios, uso de LLM y ejecuciones de trabajos, con un suelo de 90 días
  para los libros operativos.
- `/resumen` se genera en segundo plano, con deadline, para no bloquear el bot.
- División de mensajes largos por UTF-16, así un emoji no se parte en dos.
- Healthcheck con heartbeat de 60 s y `getMe` de Telegram; el compose da 120 s
  de margen al apagado por el deadline de 90 s del resumen.
- Imagen Docker multi-stage, sin root, configurada solo por variables de entorno
  (no incluye `config.toml`), con healthcheck de solo lectura y compose sin
  Mongo ni puertos expuestos.

# 0.0.1
[pro] Despliegue de imagen con docker y docker-compose para desarrollo en local.
