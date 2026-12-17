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
- Misiones semanales: cada lunes, tres misiones distintas por persona activa
  (madrugar, responder a tres personas, mandar un sticker, hablar varios días
  sin monólogos...), guardadas antes de mostrarse en `quest_assignments`.
  Se calculan solo con los metadatos de actividad (tipo, hora y a quién
  respondes), nunca con el texto; cuentan días o personas distintas, así que ni
  el spam ni responderse a uno mismo suman. Cada misión se premia una sola vez
  por semana; la recompensa queda apuntada hasta que haya monedas. `/misiones`
  muestra el progreso y la edición del lunes avisa de las nuevas. Con
  `/progreso off` no hay misiones.
- Detector de monólogos: con `/bromas on`, cinco mensajes seguidos sin que
  nadie más escriba (cada uno a menos de 30 minutos del anterior) reciben un
  aviso cariñoso con el nombre visible, sin mención ni privado. Un aviso por
  monólogo, como mucho uno por persona al día y uno por chat cada tres horas,
  y ninguno si el chat ya estaba parado. Se calcula en memoria y nunca bloquea
  el guardado del mensaje.
- Roast semanal opcional: el informe del lunes incluye un párrafo con guasa
  sobre un miembro con `/bromas on`, escrito por la IA por la vía ZDR con un
  subtope mensual propio (`roast_budget_usd`, 0,05 $ por defecto) y solo con
  su nombre y sus números de la semana, nunca el texto. Sin IA o sin
  presupuesto usa una frase de reserva. Se guarda una vez por semana
  (`weekly_roasts`, esquema v11), caduca con los mensajes y `/forget` lo
  borra. `/estado` muestra lo gastado en roasts.
- Momento del día: la edición de las 21:00 cita el mensaje con más respuestas
  del chat (mínimo 2), sin mencionar a nadie; `/momento [hoy|ayer]` a demanda.
- Tal día como hoy: `/taldia` y la edición de las 21:00 rescatan un mensaje de
  la misma fecha hace un año (el 29 de febrero mira el 28). Gana el más
  respondido; si no lo hay, uno elegido con semilla de chat y fecha, estable
  todo el día. Solo mientras la retención lo conserve, nunca uno borrado,
  editado, olvidado o de alguien sin consentimiento. Sin tabla nueva; si no hay
  nada, la edición calla.
- La planta del grupo: `/planta` dibuja tu planta y `/jardin` el jardín del
  grupo (como mucho 12 plantas). Crece un punto por día activo y dos con racha
  de 3 días o más; nunca decrece mientras haya datos. Tras `plant_wilt_days`
  días sin escribir (4 por defecto) se ve mustia, sin perder lo crecido ni
  avisar a nadie, y revive con el siguiente mensaje. El informe semanal corona
  al mejor jardinero por lo que creció su planta esa semana, no por su edad.
  Se calcula desde `member_daily_activity`, sin tabla nueva.
- Statisbot Wrapped: `/wrapped [mes|año] [pasado]` resume el mes o el año con
  totales, podio con tope diario, horas punta, multimedia, pareja del chat (solo
  respuestas mutuas), palabras más usadas, hilo más largo y mensaje más
  respondido. Los recuentos salen del registro de actividad; lo que depende del
  texto solo cubre los mensajes que la retención conserva, y el resumen dice qué
  fechas abarca cada parte. Sin tabla nueva y sin LLM: nunca cita un mensaje
  borrado, editado u olvidado.
- Preguntas sin responder: la edición de las 21:00 rescata hasta 3 preguntas
  (terminan en `?` o llevan `¿`) que llevan 3 horas o más sin respuesta, con
  la cita, el nombre visible sin mención y, en supergrupos, el enlace al
  mensaje; `/preguntas` las muestra a demanda. Cuenta como respondida la que
  recibe una respuesta de otra persona o la que otro miembro contesta sin
  citar en los 5 minutos siguientes. Nunca cita mensajes borrados, editados,
  olvidados ni de quien se ha dado de baja. Sin tabla nueva y sin LLM.
- `/sorteo [@a @b ...] [sin mí] [cruel]`: sortea entre los mencionados (por
  @usuario o mención de texto) o, sin nombres, entre quienes escribieron en los
  últimos 14 días. Nunca entran bots ni quien hizo `/forget` o `/progreso off`;
  `sin mí` (o `-yo`) deja fuera a quien lo pide. Por defecto todos tienen la
  misma probabilidad; el modo `cruel`, indicado en el mensaje, da una papeleta
  más por cada día sin escribir. Un solo mensaje y nada se guarda.
- Quedadas: `/quedada sábado 21:00 en el bar de Pepe` monta un plan (acepta
  `hoy`, `mañana`, `pasado mañana`, días de la semana y `dd/mm`, en la zona
  horaria configurada; rechaza fechas pasadas y a más de 60 días). Una quedada
  abierta por chat, botones Voy / Quizá / No voy con el recuento al momento y
  cuenta atrás, recordatorio dos horas antes y recuento final al empezar. Quien
  la monta (o un admin) puede `/quedada cerrar` o `/quedada cancelar`. El
  trabajo `quedada_tick` corre cada minuto sin estado en memoria: reclama el
  recordatorio en la base de datos antes de enviarlo, así sale una sola vez
  aunque el bot se reinicie. Al cerrarse se guardan los totales y se borran
  todas las respuestas; `/forget` borra la tuya (esquema v12: `quedadas` y
  `quedada_rsvps`).
- Recordatorios: `/recordatorio 2h comprar hielo` (también `30m`, `1d`,
  `1h30m`, `18:30`, `mañana 10:00`, `24/12 18:00` o `24/12/2027 18:00`) avisa
  en el grupo mencionando solo a quien lo pidió. Se rechazan fechas pasadas y
  horizontes de más de un año; como mucho 5 pendientes por persona y 20 por
  grupo. `/recordatorios` los lista y deja cancelar los tuyos (los
  administradores, todos). Se guardan en `reminders` (esquema v13) y un
  trabajo cada minuto los reclama antes de enviarlos y los borra al
  entregarlos, así un reinicio no los pierde y un reintento no los duplica. Si
  el envío falla se reintenta hasta 3 veces y luego se descarta; con más de
  12 horas de retraso se descarta sin enviar. `/forget` borra los tuyos.
- Salón de la fama: `/hall` (o `/records`) muestra el mensaje más largo, más
  respuestas recibidas en un día, la hora más intempestiva, más stickers en un
  día y el monólogo más largo (solo con `/bromas on`, con la misma definición
  que el detector), cada uno con quién, cuánto y cuándo. Sin tabla nueva: se
  calcula al pedirlo. Los récords de actividad salen del registro de actividad
  y sobreviven a la retención del texto; el del mensaje más largo solo mira los
  mensajes guardados, enseña la longitud y nunca el texto, e ignora los
  borrados, editados, olvidados y los de quien hizo `/progreso off`. Tope de
  100 por día y ningún récord es un simple recuento de mensajes.
- Pequeños fijos recurrentes, cada uno se apaga por separado en `[bits]`:
  - Mapa de calor: `/mapa [semana|mes]` dibuja un PNG de día de la semana ×
    hora con los últimos 7 o 30 días del registro de actividad (`heatmap`).
  - Palabra de la semana: el informe del lunes incluye la palabra más repetida
    de la semana y `/palabra` la da en curso (`word_of_week`). Usa la misma
    tokenización que Wrapped, ahora en `domain/words.py`: sin palabras vacías,
    enlaces, menciones, comandos ni risas, y cada mensaje cuenta una vez.
  - Modo silencio: solo en los chats de `silence_chat_ids`, tras
    `silence_hours` horas de silencio en horario despierto (10:00–23:00 por
    defecto) el bot rescata una cita antigua o pregunta «¿estáis muertos?».
    Una vez por silencio: el periodo se identifica por el último mensaje y se
    reclama en `job_runs`, así que ni un reinicio lo repite y se rearma en
    cuanto alguien escribe. Nunca cita mensajes editados, borrados, olvidados
    ni de quien se dio de baja. Sin tabla nueva.
- `/resumen` se genera en segundo plano, con deadline, para no bloquear el bot.
- División de mensajes largos por UTF-16, así un emoji no se parte en dos.
- Healthcheck con heartbeat de 60 s y `getMe` de Telegram; el compose da 120 s
  de margen al apagado por el deadline de 90 s del resumen.
- Imagen Docker multi-stage, sin root, configurada solo por variables de entorno
  (no incluye `config.toml`), con healthcheck de solo lectura y compose sin
  Mongo ni puertos expuestos.

# 0.0.1
[pro] Despliegue de imagen con docker y docker-compose para desarrollo en local.
- `/juicio`: la IA lee la última bronca (o la del mensaje al que respondes) y
  dicta sentencia, con costas de 20 monedas, desacato para quien intente
  manipularla y una apelación que vota el grupo. `/juicios` lleva el historial.
- `/monedas`: saldo, paga diaria y ranking. Las misiones completadas, también las
  antiguas, y los duelos ganados se ingresan solos.
- `/porra`: apuestas con botones, en lenguaje natural o con hora y opciones
  exactas. El resultado lo vota el grupo y quien gana no puede decidirlo solo.
- Rol `game` para el LLM, con modelos preferidos y presupuesto propio
  (`games_budget_usd`).
- `/logs`: los últimos avisos y errores, por privado y solo para admins.
- Los resúmenes ya no dependen de un único modelo: el tope de precio de salida
  descartaba casi todos los candidatos del rol `fast`. Además, `/resumen` avisa si
  la IA falla y `/juicio` distingue entre falta de presupuesto, IA caída y
  respuesta inservible.
- Con un preset de OpenRouter configurado, los juicios y las porras usan antes sus
  modelos preferidos, y si el preset falla o responde vacío se prueba con los del
  catálogo en vez de rendirse.
- Las llamadas a la IA reservan 1.000 tokens de margen: los modelos que razonan
  agotaban el límite pensando y respondían vacío.
- `/logs` guarda los avisos y errores aparte de la actividad normal, y las tareas
  programadas ya no llenan el log.
- `/sobrevive [tema]`: la IA inventa un marrón a la medida del grupo y cada uno
  responde a su mensaje, en el propio grupo, con su plan. A los cinco minutos, o
  antes si lo cierra quien lo empezó o un admin, decide quién sale vivo. Entrar
  cuesta 10 monedas y los supervivientes se reparten el bote. Si faltan planes o la
  IA falla, se devuelve todo y se avisa. `/sobrevive ranking` lleva la cuenta.
- `/perfil` y `/perfiles`: a qué se dedica cada uno, para que los marrones vayan con
  nombre y oficio. Los admins pueden poner varios de golpe. Se borran con
  `/perfil borrar` y con `/forget`.
- Si el bot no puede escribir por privado, `/logs` responde con un botón que abre
  el chat y los manda; `/start` en privado ya contesta a los admins.
