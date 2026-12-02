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
- Imagen Docker multi-stage, sin root, con healthcheck de solo lectura y compose
  sin Mongo ni puertos expuestos.

# 0.0.1
[pro] Despliegue de imagen con docker y docker-compose para desarrollo en local.
