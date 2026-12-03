"""Historial simulado para la demostración y la medición de paralelismo (datos ficticios).

Simula, para cada agencia y servicio, llegadas por hora (más en horas pico, quincenas y lunes),
15 % de turnos preferenciales y una fila con ventanillas y la regla K. El resultado son eventos
con la misma forma que guarda el backend principal en MongoDB.
"""

import math
import random
import uuid
from collections import deque
from datetime import date, datetime, time, timedelta, timezone

from app.config import ZONA_AGENCIAS
from app.services.calendario import tipo_dia

AGENCIAS = [f"a0000000-0000-4000-8000-00000000000{i}" for i in range(1, 9)]
# servicio_id: (código, ventanillas, minutos medios de atención, llegadas base por hora)
SERVICIOS = {
    "b0000000-0000-4000-8000-000000000001": ("CAJA", 3, 4.0, 18),
    "b0000000-0000-4000-8000-000000000002": ("CRED", 1, 15.0, 3),
    "b0000000-0000-4000-8000-000000000003": ("AHOR", 1, 8.0, 5),
    "b0000000-0000-4000-8000-000000000004": ("ATEN", 2, 10.0, 7),
}
FACTOR_HORA = {8: 0.7, 9: 1.3, 10: 1.4, 11: 1.1, 12: 0.8, 13: 0.7, 14: 1.0, 15: 0.9}
PROPORCION_PREFERENCIAL = 0.15
PROB_CANCELA = 0.05
PROB_AUSENTE = 0.03
K = 2

NOMBRES = {
    "SOLICITADO": "TurnoSolicitado", "EN_ESPERA": "TurnoEnEspera", "PROXIMO": "TurnoProximo",
    "LLAMADO": "TurnoLlamado", "EN_ATENCION": "TurnoEnAtencion", "ATENDIDO": "TurnoAtendido",
    "CANCELADO": "TurnoCancelado", "AUSENTE": "TurnoAusente",
}


def _poisson(rng: random.Random, media: float) -> int:
    limite, k, p = math.exp(-media), 0, 1.0
    while True:
        p *= rng.random()
        if p <= limite:
            return k
        k += 1


def simular_fila(agencia_id: str, servicio_id: str, inicio: date, dias: int, semilla: int) -> list[dict]:
    """Eventos de una fila durante varios días hábiles. Misma semilla, mismos eventos."""
    rng = random.Random(f"{semilla}:{agencia_id}:{servicio_id}")
    _, ventanillas, media_min, base = SERVICIOS[servicio_id]
    factor_agencia = 1.5 if agencia_id.endswith("1") or agencia_id.endswith("2") else 1.0  # Mocoa y Puerto Asís
    eventos: list[dict] = []

    for d in range(dias):
        dia = inicio + timedelta(days=d)
        if dia.isoweekday() > 5:
            continue
        apertura = datetime.combine(dia, time(8, 0), tzinfo=ZONA_AGENCIAS)
        llegadas = _llegadas(rng, base, _factor_dia(dia), factor_agencia)
        _Jornada(rng, eventos, (agencia_id, servicio_id), apertura, ventanillas, media_min).simular(llegadas)
    return eventos


def _factor_dia(dia: date) -> float:
    """Las quincenas y los lunes llega más gente."""
    return 1.6 if tipo_dia(dia) == "QUINCENA" else (1.3 if dia.isoweekday() == 1 else 1.0)


def _llegadas(rng: random.Random, base: float, factor_dia: float, factor_agencia: float) -> list[tuple]:
    """Llegadas del día ordenadas por minuto. El orden de las llamadas a rng fija los datos de cada semilla."""
    llegadas = []
    for hora, factor in FACTOR_HORA.items():
        for _ in range(_poisson(rng, base * factor * factor_dia * factor_agencia)):
            minuto = (hora - 8) * 60 + rng.uniform(0, 60)
            tipo = "PREFERENCIAL" if rng.random() < PROPORCION_PREFERENCIAL else "GENERAL"
            llegadas.append((minuto, tipo, str(uuid.UUID(int=rng.getrandbits(128), version=4)), rng.choice(("WEB", "MOVIL"))))
    llegadas.sort()
    return llegadas


class _Jornada:
    """Un día de una fila: ventanillas, una subfila preferencial y una general, y la regla K."""

    def __init__(self, rng: random.Random, eventos: list[dict], fila: tuple[str, str], apertura: datetime,
                 ventanillas: int, media_min: float) -> None:
        self.rng = rng
        self.eventos = eventos
        self.fila = fila
        self.apertura = apertura
        self.media_min = media_min
        self.libres = [0.0] * ventanillas
        self.preferenciales: deque = deque()
        self.generales: deque = deque()
        self.racha = 0

    def simular(self, llegadas: list[tuple]) -> None:
        """La ventanilla que se libera primero atiende al siguiente; si nadie espera, aguarda la próxima llegada."""
        i = 0
        while i < len(llegadas) or self.preferenciales or self.generales:
            ventanilla = min(range(len(self.libres)), key=self.libres.__getitem__)
            ahora = self.libres[ventanilla]
            i = self._admitir(llegadas, i, ahora)
            if not self.preferenciales and not self.generales:
                if i < len(llegadas):
                    self.libres[ventanilla] = llegadas[i][0]
                continue
            self.libres[ventanilla] = self._atender(self._siguiente(), ahora)

    def _admitir(self, llegadas: list[tuple], i: int, ahora: float) -> int:
        """Encola a quienes ya llegaron; algunos cancelan antes de que los llamen."""
        while i < len(llegadas) and llegadas[i][0] <= ahora:
            llegada = llegadas[i]
            i += 1
            if self.rng.random() < PROB_CANCELA:
                self._registrar(llegada, [("SOLICITADO", 0), ("EN_ESPERA", 0.02), ("CANCELADO", self.rng.uniform(2, 15))])
                continue
            (self.preferenciales if llegada[1] == "PREFERENCIAL" else self.generales).append(llegada)
        return i

    def _siguiente(self) -> tuple:
        """Regla K: tras K preferenciales seguidos pasa uno general si hay espera."""
        if self.preferenciales and (self.racha < K or not self.generales):
            self.racha += 1
            return self.preferenciales.popleft()
        self.racha = 0
        return self.generales.popleft()

    def _atender(self, llegada: tuple, ahora: float) -> float:
        """Registra la atención o la ausencia y devuelve el minuto en que la ventanilla queda libre."""
        espera = ahora - llegada[0]
        proximo = max(0.02, espera - 5)
        if self.rng.random() < PROB_AUSENTE:
            self._registrar(llegada, [("SOLICITADO", 0), ("EN_ESPERA", 0.02), ("PROXIMO", proximo), ("LLAMADO", espera),
                                      ("AUSENTE", espera + 3)])
            return ahora + 3
        duracion = self.rng.lognormvariate(math.log(self.media_min), 0.5)
        self._registrar(llegada, [("SOLICITADO", 0), ("EN_ESPERA", 0.02), ("PROXIMO", proximo), ("LLAMADO", espera),
                                  ("EN_ATENCION", espera + 0.5), ("ATENDIDO", espera + 0.5 + duracion)])
        return ahora + 0.5 + duracion

    def _registrar(self, llegada: tuple, pasos: list[tuple[str, float]]) -> None:
        agencia_id, servicio_id = self.fila
        _registrar(self.eventos, agencia_id, servicio_id, llegada, self.apertura, pasos)


def _registrar(eventos: list[dict], agencia_id: str, servicio_id: str, llegada: tuple, apertura: datetime,
               pasos: list[tuple[str, float]]) -> None:
    minuto, tipo, turno_id, canal = llegada
    anterior = None
    for estado, desfase in pasos:
        instante = (apertura + timedelta(minutes=minuto + desfase)).astimezone(timezone.utc)
        eventos.append({
            "eventoId": f"{turno_id}:{estado}",
            "tipo": NOMBRES[estado],
            "turnoId": turno_id,
            "agenciaId": agencia_id,
            "servicioId": servicio_id,
            "asociadoId": "simulado",
            "tipoAtencion": tipo,
            "estadoAnterior": anterior,
            "estadoNuevo": estado,
            "actorId": None,
            "canal": canal,
            "ocurridoEn": instante,
            "datos": {},
        })
        anterior = estado


def a_compacto(evento: dict) -> tuple[str, str, float, str, str]:
    return (evento["turnoId"], evento["estadoNuevo"], evento["ocurridoEn"].timestamp(), evento["tipoAtencion"], evento["canal"])
