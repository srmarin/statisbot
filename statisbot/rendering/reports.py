"""Report rendering. Pure functions: statistics in, HTML out."""

from __future__ import annotations

from collections.abc import Sequence

from statisbot.domain.models import DayStats, RangeStats, UserCount
from statisbot.domain.stats import rank_icon
from statisbot.rendering.format import (
    bar,
    escape,
    format_date,
    format_date_range,
    format_weekday,
    plural,
)


def _hour_lines(stats: DayStats | RangeStats) -> list[str]:
    peak = max(stats.per_hour, default=0)
    lines = [
        f"<code>{hour:02d}:00</code> {bar(count, peak)} {count}"
        for hour, count in enumerate(stats.per_hour)
        if count
    ]
    return lines or ["<i>Sin actividad.</i>"]


def _ranking_lines(users: Sequence[UserCount]) -> list[str]:
    if not users:
        return ["<i>Nadie ha dicho nada.</i>"]
    return [
        f"{rank_icon(rank)} <b>{escape(user.username)}</b> — {user.count}"
        for rank, user in enumerate(users, start=1)
    ]


def _messages(count: int) -> str:
    return f"{count} {plural(count, 'mensaje')}"


def day_report(stats: DayStats) -> str:
    if stats.total == 0:
        return (
            f"💬 <b>Resumen del chat diario</b> 💬\n"
            f"📊 <b>{format_date(stats.day)}</b>\n\n"
            "No hubo ni un mensaje ese día. 🤐\n\n"
            "¡Que el ritmo no pare!"
        )

    lines = [
        "💬 <b>Resumen del chat diario</b> 💬",
        f"📊 <b>{format_date(stats.day)}</b>",
        "",
        f"<b>Total:</b> {_messages(stats.total)} 📱",
        f"<b>Personas activas:</b> {stats.unique_users} 👥",
    ]
    if stats.media:
        lines.append(f"<b>Multimedia:</b> {stats.media} 🖼️")
    if stats.busiest_hour is not None:
        lines.append(
            f"<b>Hora punta:</b> {stats.busiest_hour:02d}:00 ({stats.busiest_hour_count}) 🕰️"
        )

    lines += ["", "<b>Por hora</b>", *_hour_lines(stats)]
    lines += ["", "<b>Top del día</b>", *_ranking_lines(stats.per_user)]
    lines += ["", "¡Que el ritmo no pare!"]
    return "\n".join(lines)


def week_report(stats: RangeStats, *, sections: Sequence[str] = ()) -> str:
    """Weekly report. ``sections`` are extra blocks placed before the sign-off."""
    extras = [line for section in sections for line in ("", section)]
    if stats.total == 0:
        return "\n".join(
            [
                "💬 <b>Resumen del chat semanal</b> 💬",
                f"📅 <b>{format_date_range(stats.start, stats.end)}</b>",
                "",
                "Semana de silencio absoluto. 🤐",
                *extras,
                "",
                "¡Que el ritmo no pare!",
            ]
        )

    days = len(stats.per_day)
    average = stats.total / days if days else 0.0
    peak = max((count for _, count in stats.per_day), default=0)

    day_lines = [
        f"<code>{format_weekday(day):<9}</code> {bar(count, peak)} {count}"
        for day, count in stats.per_day
    ]

    lines = [
        "💬 <b>Resumen del chat semanal</b> 💬",
        f"📅 <b>{format_date_range(stats.start, stats.end)}</b>",
        "",
        f"<b>Total:</b> {_messages(stats.total)} 📱",
        f"<b>Media diaria:</b> {average:.1f}",
        f"<b>Personas activas:</b> {stats.unique_users} 👥",
    ]

    busiest = stats.busiest_day
    if busiest is not None and busiest[1] > 0:
        lines.append(f"<b>Día más movido:</b> {format_weekday(busiest[0])} ({busiest[1]}) 🔥")
    if stats.media:
        lines.append(f"<b>Multimedia:</b> {stats.media} 🖼️")

    lines += ["", "<b>Por día</b>", *day_lines]
    lines += ["", "<b>Por hora</b>", *_hour_lines(stats)]
    lines += ["", "<b>Top de la semana</b>", *_ranking_lines(stats.per_user)]
    lines += [*extras, "", "¡Que el ritmo no pare!"]
    return "\n".join(lines)


def top_report(users: Sequence[UserCount], *, title: str) -> str:
    if not users:
        return f"🏆 <b>{escape(title)}</b>\n\nTodavía no hay nada que rankear."

    lines = [f"🏆 <b>{escape(title)}</b>", ""]
    for rank, user in enumerate(users, start=1):
        # The username is already whatever Telegram shows, handles included.
        lines.append(f"{rank_icon(rank)} {escape(user.username)} — {user.count}")

    total = sum(user.count for user in users)
    if total:
        leader = users[0]
        share = leader.count / total * 100
        lines += ["", f"<b>{escape(leader.username)}</b> firma el {share:.0f}% del chat."]
    return "\n".join(lines)


def window_report(
    stats: RangeStats,
    *,
    label: str,
    summary: str | None = None,
    summary_failed: bool = False,
) -> str:
    header = f"💬 <b>Resumen de {escape(label)}</b>"
    if stats.total == 0:
        return f"{header}\n\nNo hay mensajes en ese tramo. 🤐"

    lines = [
        header,
        "",
        f"<b>Mensajes:</b> {stats.total} 📱",
        f"<b>Personas:</b> {stats.unique_users} 👥",
    ]
    if stats.media:
        lines.append(f"<b>Multimedia:</b> {stats.media} 🖼️")

    if summary:
        lines += ["", f"<i>{escape(summary)}</i>"]
    elif summary_failed:
        lines += ["", "⚠️ La IA no ha podido escribir el resumen. Te dejo los números."]

    lines += ["", "<b>Por hora</b>", *_hour_lines(stats)]
    lines += ["", "<b>Quién habló</b>", *_ranking_lines(stats.per_user)]
    return "\n".join(lines)


def privacy_text(
    retention_days: int,
    policy: str,
    stats_retention_days: int | None = None,
) -> str:
    if retention_days == 0:
        retention = "Los mensajes se borran automáticamente al terminar el día."
    else:
        retention = (
            f"Los mensajes se borran automáticamente a los {retention_days} días de antigüedad."
        )
    if stats_retention_days is None:
        stats_retention = (
            "Los metadatos de actividad (quién habla, cuándo y a quién responde, "
            "sin el texto) se conservan indefinidamente para el progreso."
        )
    elif stats_retention_days == 0:
        stats_retention = (
            "Los metadatos de actividad (quién habla, cuándo y a quién responde, "
            "sin el texto) se borran al terminar el día."
        )
    else:
        stats_retention = (
            "Los metadatos de actividad (quién habla, cuándo y a quién responde, "
            f"sin el texto) se conservan {stats_retention_days} días, aparte de "
            "los mensajes."
        )
    if policy == "non_zdr_fallback":
        provider = (
            "Los resúmenes con IA se generan con OpenRouter, que recibe el texto de "
            "los mensajes de ese tramo. Intento usar solo endpoints con retención cero "
            "(Zero Data Retention) y sin retención de seguridad, pero si no hay "
            "ninguno disponible puedo usar un modelo sin esa garantía."
        )
    else:
        provider = (
            "Los resúmenes con IA se generan con OpenRouter, que recibe el texto de "
            "los mensajes de ese tramo. Uso solo endpoints con retención cero (Zero "
            "Data Retention) y sin retención de seguridad: no se almacenan ni se "
            "entrenan con ellos."
        )
    return (
        "🔒 <b>Qué guardo y qué no</b>\n\n"
        "Guardo tus mensajes del grupo para poder hacer las estadísticas: "
        "quién habla, a qué hora y de qué, más el texto para los resúmenes.\n\n"
        f"{retention}\n"
        f"{stats_retention}\n"
        "Los apodos semanales (quién ganó cada uno, sin texto) se guardan con "
        "los metadatos de actividad y caducan con ellos.\n"
        "No guardo tu número de teléfono ni tu foto de perfil.\n\n"
        f"{provider}\n\n"
        "Los duelos semanales guardan con quién te ha tocado cada semana y el "
        "desglose de tu puntuación (solo identificadores y números, nunca texto). "
        "Siguen la misma retención que los metadatos de actividad.\n\n"
        "Tu planta (/planta) no guarda nada aparte: se calcula con tus días "
        "activos de los metadatos de actividad, así que caduca con ellos y "
        "desaparece con /progreso off o /forget.\n\n"
        "Las misiones semanales guardan qué tres misiones te han tocado, cuándo "
        "completaste cada una y su recompensa. El progreso se calcula con los "
        "metadatos de actividad (tipo de mensaje, hora y a quién respondes), nunca "
        "con el texto, y caduca con ellos. /progreso off también las borra.\n\n"
        "Tu perfil (/perfil) lo escribes tú o un admin, lo ve el grupo con "
        "/perfiles y se guarda hasta que lo borres con /perfil borrar o /forget. "
        "En /sobrevive, la IA recibe los nombres y perfiles del grupo y los planes "
        "de quien juega. Al acabar borro mi copia de los planes y la historia, y "
        "guardo el título, quién sobrevivió y las monedas; tu mensaje sigue en el "
        "archivo como cualquier otro.\n\n"
        "El salón de la fama (/hall) no guarda nada aparte: cada récord se "
        "calcula al pedirlo con los metadatos de actividad, y el del mensaje más "
        "largo con los mensajes que aún guardo (solo su longitud, nunca el texto). "
        "Un mensaje borrado u olvidado no vuelve por ahí, y /progreso off o "
        "/forget te sacan de los récords.\n\n"
        "Si te apuntas con /bromas on, cuento en memoria tus mensajes seguidos "
        "para avisar con cariño de un monólogo (nada de eso se guarda en disco), "
        "y puedes salir en el roast semanal. El roast guarda el párrafo, a quién "
        "va dirigido y la semana, y caduca con los mensajes. Para escribirlo, la "
        "IA recibe solo tu nombre visible y tus números de la semana, nunca el "
        "texto de tus mensajes.\n\n"
        "Las quedadas (/quedada) guardan la fecha, el sitio que se escribe, quién "
        "la montó y la respuesta de cada uno (voy, quizá o no voy). Al cerrarse o "
        "cancelarse se borran todas las respuestas y solo quedan los totales, sin "
        "nombres; la quedada caduca con los mensajes. /forget borra tu respuesta y "
        "te quita como creador.\n\n"
        "Los recordatorios (/recordatorio) guardan quién lo pidió, el texto y la "
        "hora. Se borran al enviarse o al cancelarlos con /recordatorios, y "
        "/forget borra los tuyos.\n\n"
        "Los juicios (/juicio) mandan a la IA los mensajes de esa discusión, con los "
        "nombres, por el mismo camino que los resúmenes. Guardo la sentencia, quién la "
        "pidió, quién ganó y quién perdió, no los mensajes; caduca con ellos y /forget "
        "borra las tuyas. Con /bromas off, tus mensajes no entran en ningún juicio.\n\n"
        "Las porras (/porra) guardan la pregunta, quién la montó y quién apostó cuánto "
        "a qué. Si no llevan hora exacta, la IA recibe el texto de la apuesta para "
        "entenderla. Los votos de porras y apelaciones se borran al cerrarse. Las "
        "monedas guardan tu saldo y tus movimientos. /progreso off borra tus monedas y "
        "apuestas.\n\n"
        "Puedes desactivar el progreso con /progreso off: borra tus metadatos de "
        "progreso y tus duelos, te saca de los próximos emparejamientos y deja de "
        "registrarlos; tus mensajes siguen guardados.\n\n"
        "Si quieres que borre todo lo tuyo, incluidos mensajes, metadatos, "
        "preferencias y copias de seguridad, usa /forget."
    )


def forget_text(deleted: int, scrubbed: int = 0, failed: int = 0) -> str:
    if failed:
        # Never claim the backups are clean when one could not even be opened.
        backups = (
            f"⚠️ No he podido abrir {failed} {plural(failed, 'copia')} de seguridad, "
            "así que puede que tus datos sigan ahí. Avisa a un administrador para "
            "que lo revise."
        )
    else:
        backups = (
            f"También los he borrado de {scrubbed} {plural(scrubbed, 'copia')} de seguridad."
            if scrubbed
            else "También los he borrado de las copias de seguridad."
        )
    return (
        f"🧹 He borrado {_messages(deleted)} tuyos de todos los chats donde estoy.\n\n"
        f"{backups}\n\n"
        "A partir de ahora no guardaré nada de lo que escribas."
    )


def progression_text(enabled: bool) -> str:
    state = "activado" if enabled else "desactivado"
    action = (
        "Usa /progreso off para borrar tus datos de progreso y dejar de registrarlos."
        if enabled
        else "Usa /progreso on para volver a activarlo. Empezarás de cero."
    )
    return (
        "🎮 <b>Progreso</b>\n\n"
        f"Ahora mismo está {state}.\n\n"
        "Guardo metadatos de actividad (quién habla, cuándo y a quién responde) "
        "sin el texto de los mensajes, para calcular rachas, duelos, monedas y demás. "
        "Se conservan aparte de los mensajes.\n\n"
        f"{action}\n"
        "Tus mensajes no se tocan; para borrarlo todo, usa /forget."
    )


def confirm_progression_off_text() -> str:
    return (
        "¿Borro tus datos de progreso de este chat y dejo de registrar los nuevos?\n\n"
        "Tus mensajes seguirán guardados. Esto no se puede deshacer."
    )


def progression_off_text(deleted: int, scrubbed: int = 0, failed: int = 0) -> str:
    if failed:
        backups = (
            f"⚠️ No he podido abrir {failed} {plural(failed, 'copia')} de seguridad, "
            "así que puede que tus datos de progreso sigan ahí. Avisa a un administrador."
        )
    else:
        backups = (
            f"También los he borrado de {scrubbed} {plural(scrubbed, 'copia')} de seguridad."
            if scrubbed
            else "También los he borrado de las copias de seguridad."
        )
    return (
        f"🧹 He borrado tus datos de progreso de este chat "
        f"({deleted} {plural(deleted, 'registro')}).\n\n"
        f"{backups}\n\n"
        "Tus mensajes siguen guardados. A partir de ahora no registraré tu progreso "
        "en este chat."
    )


def progression_on_text() -> str:
    return "🎮 Progreso activado. Empiezo de cero: no relleno el histórico que borraste."


def progression_forgotten_text() -> str:
    return "Has pedido que no guarde nada tuyo con /forget. El progreso también está desactivado."


def help_text() -> str:
    return (
        "🤖 <b>Esto es lo que sé hacer</b>\n\n"
        "/stats — resumen de hoy\n"
        "/semana — resumen de la semana\n"
        "/resumen — resumen de un tramo del día\n"
        "/grafica [@quien] — gráfica de mensajes por hora\n"
        "/top [hoy|semana|todo] — ranking\n"
        "/rachas — días seguidos escribiendo\n"
        "/momento [hoy|ayer] — el mensaje más respondido del día\n"
        "/taldia — un mensaje de hoy hace un año\n"
        "/wrapped [mes|año] [pasado] — el resumen del mes o del año\n"
        "/duelo — tu duelo 1v1 de la semana y su marcador\n"
        "/planta — tu planta, que crece con cada día activo\n"
        "/jardin — las plantas del grupo\n"
        "/misiones — tus tres misiones de la semana\n"
        "/preguntas — preguntas que nadie ha respondido\n"
        "/sorteo [@quien...] [sin mí] [cruel] — a quién le toca\n"
        "/quedada [cuándo] [dónde] — montar un plan con respuestas y recordatorio\n"
        "/recordatorio 2h comprar hielo — te lo recuerdo en el grupo\n"
        "/recordatorios — recordatorios pendientes, para cancelarlos\n"
        "/hall — el salón de la fama: los récords del grupo\n"
        "/mapa [semana|mes] — mapa de calor por día y hora\n"
        "/palabra — la palabra más repetida de la semana\n"
        "/juicio [@a @b] [motivo] — la IA dicta sentencia sobre la última bronca; "
        "también respondiendo a un mensaje\n"
        "/juicios — quién gana y quién pierde los juicios\n"
        "/porra [apuesta] — apostar monedas; sin nada, las que hay en marcha\n"
        "/sobrevive [tema] — un marrón mortal y cinco minutos para responder con tu plan; "
        "<code>/sobrevive ranking</code>, quién sale vivo\n"
        "/perfil [a qué te dedicas|borrar] — tu perfil, para que los marrones vayan contigo\n"
        "/perfiles — los perfiles del grupo\n"
        "/monedas — tu saldo, la paga del día y los ricos del grupo\n"
        "/all — mencionar a todo el grupo\n"
        "/privacidad — qué datos guardo\n"
        "/progreso [on|off] — activar o borrar tu progreso\n"
        "/apodos — los apodos de la última semana\n"
        "/bromas [on|off] — apodos de broma, avisos de monólogo y roast semanal\n"
        "/forget — borrar mis datos\n"
    )


def unknown_date_text() -> str:
    return "No entiendo esa fecha. Prueba con <code>02/12</code> o <code>2026-12-02</code>."


def unknown_user_text() -> str:
    return "No sé quién es ese. Prueba con su @usuario."


def nobody_known_text() -> str:
    return "Todavía no conozco a nadie en este chat."


def no_messages_for_text(who: str) -> str:
    return f"Hoy no hay mensajes de {escape(who)}. 📉"


def confirm_forget_text() -> str:
    return (
        "¿Borro todos tus mensajes de este chat y dejo de guardar los nuevos?\n\n"
        "Esto no se puede deshacer."
    )
