from datetime import date, datetime, time, timedelta
from sqlalchemy.dialects.postgresql import insert
from models import Horario, HorarioBase, RolEnum, Usuario
from database import SesionLocal

DIAS = {
    "monday": "lunes",
    "tuesday": "martes",
    "wednesday": "miercoles",
    "thursday": "jueves",
    "friday": "viernes",
    "saturday": "sabado",
    "sunday": "domingo",
}

FRANJAS = {
    "martes":   [(time(11,0), time(14,0)), (time(15,0), time(20,0))],
    "miercoles":[(time(11,0), time(14,0)), (time(15,0), time(20,0))],
    "jueves":   [(time(11,0), time(14,0)), (time(15,0), time(20,0))],
    "viernes":  [(time(10,0), time(14,0)), (time(15,0), time(20,0))],
    "sabado":   [(time(10,0), time(14,0)), (time(15,0), time(20,0))],
}

INTERVALO = 40
INTERVALO_EXCEPCION = 30
FECHA_EXCEPCION_30 = date(2026, 11, 4)
NOMBRE_DAMIAN = "Damian Pereyra"
HORA_EXTRA_DAMIAN = time(20, 0)
# Excepciones temporales de diciembre para la agenda de Damián.
FRANJAS_ESPECIALES_DAMIAN = {
    # Lunes laborales con la grilla habitual de martes.
    date(2026, 12, 21): FRANJAS["martes"],
    date(2026, 12, 28): FRANJAS["martes"],
    # Días con apertura excepcional a las 09:00.
    date(2026, 12, 23): [(time(9, 0), time(14, 0)), (time(15, 0), time(20, 0))],
    date(2026, 12, 24): [(time(9, 0), time(14, 0)), (time(15, 0), time(20, 0))],
    date(2026, 12, 30): [(time(9, 0), time(14, 0)), (time(15, 0), time(20, 0))],
    date(2026, 12, 31): [(time(9, 0), time(14, 0)), (time(15, 0), time(20, 0))],
}
# Intervalos temporales de 30 minutos para Damián:
# del lunes 21 al sábado 26/12 y del lunes 28/12 al sábado 02/01.
FECHAS_INTERVALO_30_DAMIAN = (
    {date(2026, 12, dia) for dia in range(21, 27)}
    | {date(2026, 12, dia) for dia in range(28, 32)}
    | {date(2027, 1, dia) for dia in range(1, 3)}
)
# Incluye también los días antes configurados con 30 minutos para reconstruir
# los horarios libres con la regla correcta al aplicar este cambio.
FECHAS_A_RECONCILIAR_DAMIAN = (
    {date(2026, 12, dia) for dia in range(21, 32)}
    | {date(2027, 1, dia) for dia in range(1, 6)}
)

def dia_espanol(fecha: date):
    return DIAS[fecha.strftime("%A").lower()]


def horarios_base_esperados():
    horarios = []
    for dia, franjas in FRANJAS.items():
        for inicio, fin in franjas:
            hora_actual = inicio
            while hora_actual < fin:
                horarios.append((dia, hora_actual))
                hora_actual = (
                    datetime.combine(date.today(), hora_actual)
                    + timedelta(minutes=INTERVALO)
                ).time()
    return horarios


def horarios_de_franjas(fecha: date, franjas, intervalo: int | None = None):
    if intervalo is None:
        intervalo = (
            INTERVALO_EXCEPCION
            if fecha == FECHA_EXCEPCION_30
            else INTERVALO
        )
    horarios = []
    for inicio, fin in franjas:
        hora_actual = inicio
        while hora_actual < fin:
            horarios.append(hora_actual)
            hora_actual = (
                datetime.combine(fecha, hora_actual)
                + timedelta(minutes=intervalo)
            ).time()
    return horarios


def horarios_para_fecha(fecha: date):
    return horarios_de_franjas(fecha, FRANJAS.get(dia_espanol(fecha), []))


def horarios_para_barbero(fecha: date, barbero: Usuario):
    franjas_especiales = FRANJAS_ESPECIALES_DAMIAN.get(fecha)
    intervalo = (
        INTERVALO_EXCEPCION
        if barbero.nombre == NOMBRE_DAMIAN and fecha in FECHAS_INTERVALO_30_DAMIAN
        else None
    )
    if barbero.nombre == NOMBRE_DAMIAN and franjas_especiales:
        horarios = horarios_de_franjas(fecha, franjas_especiales, intervalo)
    else:
        horarios = horarios_de_franjas(
            fecha,
            FRANJAS.get(dia_espanol(fecha), []),
            intervalo,
        )

    if barbero.nombre == NOMBRE_DAMIAN and horarios:
        return [*horarios, HORA_EXTRA_DAMIAN]
    return horarios


def asegurar_horario_extra_damian():
    """Completa la agenda especial y el turno de las 20:00 de Damián."""
    db = SesionLocal()
    try:
        damian = db.query(Usuario).filter(
            Usuario.nombre == NOMBRE_DAMIAN,
            # Damián administra la barbería, por lo que su rol puede ser
            # ``admin`` además de atender como profesional.
            Usuario.rol.in_([RolEnum.barbero, RolEnum.admin]),
        ).first()
        if not damian:
            return

        hoy = date.today()
        fechas_a_recrear = [
            fecha for fecha in FECHAS_A_RECONCILIAR_DAMIAN if fecha >= hoy
        ]
        if fechas_a_recrear:
            # Solo se reemplazan franjas aún libres: las reservas existentes
            # se conservan aunque pertenezcan a la grilla anterior.
            db.query(Horario).filter(
                Horario.barbero_id == damian.id,
                Horario.fecha.in_(fechas_a_recrear),
                Horario.disponible.is_(True),
            ).delete(synchronize_session=False)
            db.flush()

        existentes = {
            (fecha, hora)
            for fecha, hora in db.query(Horario.fecha, Horario.hora)
            .filter(
                Horario.barbero_id == damian.id,
                Horario.fecha >= hoy,
            )
            .all()
        }
        nuevos = []
        for i in range(365):
            fecha = hoy + timedelta(days=i)
            for hora in horarios_para_barbero(fecha, damian):
                if (fecha, hora) in existentes:
                    continue
                nuevos.append({
                    "fecha": fecha,
                    "hora": hora,
                    "disponible": True,
                    "barbero_id": damian.id,
                })

        if nuevos:
            stmt = insert(Horario).values(nuevos)
            stmt = stmt.on_conflict_do_nothing(
                index_elements=["fecha", "hora", "barbero_id"]
            )
            db.execute(stmt)
        if fechas_a_recrear or nuevos:
            db.commit()
    finally:
        db.close()


def normalizar_agenda_a_40_minutos():
    """Migra una agenda previa de 30 minutos sin tocar turnos ni bloqueos."""
    db = SesionLocal()
    try:
        hoy = date.today()
        esperados = set(horarios_base_esperados())
        actuales = {
            (base.dia_semana, base.hora)
            for base in db.query(HorarioBase).all()
        }

        debe_aplicar_excepcion = hoy <= FECHA_EXCEPCION_30
        bases_desactualizadas = actuales != esperados

        if not bases_desactualizadas and not debe_aplicar_excepcion:
            return

        if bases_desactualizadas:
            # Solo se reemplazan slots futuros disponibles. Los ocupados y
            # bloqueados manualmente permanecen intactos.
            db.query(Horario).filter(
                Horario.fecha >= hoy,
                Horario.disponible.is_(True),
            ).delete(synchronize_session=False)

            db.query(HorarioBase).delete(synchronize_session=False)
            db.add_all(
                HorarioBase(dia_semana=dia, hora=hora)
                for dia, hora in horarios_base_esperados()
            )
            db.commit()
        elif debe_aplicar_excepcion:
            # Si la grilla de 40 ya estaba creada, mañana se reemplazan solo
            # los slots libres por una grilla temporal de 30 minutos.
            db.query(Horario).filter(
                Horario.fecha == FECHA_EXCEPCION_30,
                Horario.disponible.is_(True),
            ).delete(synchronize_session=False)
            db.commit()

        barberos = db.query(Usuario).filter(
            Usuario.rol.in_([RolEnum.barbero, RolEnum.admin])
        ).all()
        nuevos = []
        for barbero in barberos:
            for i in range(365):
                fecha = hoy + timedelta(days=i)
                for hora in horarios_para_barbero(fecha, barbero):
                    nuevos.append({
                        "fecha": fecha,
                        "hora": hora,
                        "disponible": True,
                        "barbero_id": barbero.id,
                    })

        if nuevos:
            stmt = insert(Horario).values(nuevos)
            stmt = stmt.on_conflict_do_nothing(
                index_elements=["fecha", "hora", "barbero_id"]
            )
            db.execute(stmt)
            db.commit()
    finally:
        db.close()


def generar_agenda_si_vacia():
    db = SesionLocal()

    # 🔎 Si ya hay horarios, no hacemos nada
    if db.query(Horario).first():
        print("⏭️ Agenda ya existente, no se genera nada")
        db.close()
        return

    print("🚀 Generando agenda automática...")

    # 1️⃣ Horarios base
    for dia, hora in horarios_base_esperados():
        exists = db.query(HorarioBase).filter_by(
            dia_semana=dia,
            hora=hora,
        ).first()
        if not exists:
            db.add(HorarioBase(dia_semana=dia, hora=hora))

    db.commit()

    # 2️⃣ Horarios reales
    hoy = date.today()

    barberos = db.query(Usuario).filter(
        Usuario.rol.in_([RolEnum.barbero, RolEnum.admin])
    ).all()

    bases = db.query(HorarioBase).all()

    bases_por_dia = {}
    for base in bases:
        bases_por_dia.setdefault(base.dia_semana, []).append(base)

    nuevos = []

    for barbero in barberos:
        for i in range(365):
            fecha = hoy + timedelta(days=i)
            for hora in horarios_para_barbero(fecha, barbero):
                nuevos.append({
                    "fecha": fecha,
                    "hora": hora,
                    "disponible": True,
                    "barbero_id": barbero.id
                })

    stmt = insert(Horario).values(nuevos)
    stmt = stmt.on_conflict_do_nothing(
        index_elements=["fecha", "hora", "barbero_id"]
    )

    db.execute(stmt)
    db.commit()
    db.close()

    print("✅ Agenda generada automáticamente")
