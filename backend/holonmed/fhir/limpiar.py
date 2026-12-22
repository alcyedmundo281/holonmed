"""Vacía las fichas que rellenó el importador anterior. Se corre una vez.

Aquel importador escribía en `paciente.antecedentes` la lista de antecedentes
de la bitácora, y Bayes la contaba como si alguien la hubiera confirmado. Esa
copia sigue en las bases ya importadas.

Sólo se vacía una ficha IDÉNTICA a la lista que se habría armado. Si difiere en
algo, alguien la editó: se nombra su seudónimo y no se toca. Hay que correrlo
ANTES de reimportar: una reimportación cambia los infones (un `refuted` pasa a
ausente) y la lista ya no coincidiría.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass, field
from pathlib import Path

from .importar import (
    Database,
    ImportacionRechazada,
    _ahora,
    _encolar_en,
    validar_nombre,
)

OPERACION = "limpiar-fichas-importadas"


@dataclass
class InformeLimpieza:
    vaciadas: int = 0
    distintas: list[str] = field(default_factory=list)


def _lista_anterior(cx: sqlite3.Connection, paciente_id: str) -> str:
    """La misma consulta y el mismo separador que usaba el importador viejo."""
    filas = cx.execute(
        """SELECT termino FROM infon
            WHERE paciente_id = ? AND criterio = 'antecedente'
              AND estado != 'RUIDO' AND polaridad = 'presente'
            ORDER BY id""",
        (paciente_id,),
    )
    return "; ".join(str(fila["termino"]) for fila in filas)


def limpiar_fichas(
    db: Database, *, dry_run: bool = False, aprobado_por: str | None = None
) -> InformeLimpieza:
    """Una transacción: o se limpian todas las que coinciden, o ninguna."""
    if aprobado_por is not None:
        aprobado_por = validar_nombre(aprobado_por)
    elif not dry_run:
        raise ImportacionRechazada("La limpieza exige el nombre de quien aprueba.")
    if not db.disponible:
        raise ImportacionRechazada("La base local no está disponible.")
    informe = InformeLimpieza()
    with db._escritura:
        cx = db.conexion()
        if cx.in_transaction:
            raise ImportacionRechazada(
                "La base tiene una transacción abierta; no se limpia."
            )
        try:
            cx.execute("BEGIN IMMEDIATE")
            # Sólo pacientes creados por el importador: el resto no se mira.
            pacientes = cx.execute(
                """SELECT p.id, p.antecedentes FROM paciente p
                    WHERE p.antecedentes != ''
                      AND EXISTS (SELECT 1 FROM fhir_mapeo m
                                   WHERE m.tabla = 'paciente' AND m.fila_id = p.id)
                    ORDER BY p.id"""
            ).fetchall()
            for paciente in pacientes:
                if paciente["antecedentes"] != _lista_anterior(cx, paciente["id"]):
                    informe.distintas.append(str(paciente["id"]))
                    continue
                cx.execute(
                    "UPDATE paciente SET antecedentes = '' WHERE id = ?",
                    (paciente["id"],),
                )
                informe.vaciadas += 1
            if dry_run:
                cx.rollback()
            else:
                # Se entrega al almacén FHIR con la siguiente importación.
                _encolar_en(
                    cx,
                    exito=True,
                    conteos={
                        "fichas_vaciadas": informe.vaciadas,
                        "fichas_sin_tocar": len(informe.distintas),
                    },
                    motivo="Limpieza de fichas rellenadas por el importador anterior",
                    aprobado_por=aprobado_por,
                    ahora=_ahora(),
                    operacion=OPERACION,
                )
                cx.commit()
        except sqlite3.Error as exc:
            cx.rollback()
            raise ImportacionRechazada("No se pudo escribir la base local.") from exc
    return informe


def limpiar_archivo(
    db: str | Path | None = None,
    *,
    dry_run: bool = False,
    aprobado_por: str | None = None,
) -> InformeLimpieza:
    from ..config import get_settings

    ruta = Path(db) if db is not None else get_settings().db_path
    # `Database` crea la base si falta: una ruta mal escrita diría «0 fichas».
    if not ruta.is_file():
        raise ImportacionRechazada("No existe la base local indicada.")
    base = Database(ruta)
    try:
        return limpiar_fichas(base, dry_run=dry_run, aprobado_por=aprobado_por)
    finally:
        base.cerrar()
