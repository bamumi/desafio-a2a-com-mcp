"""Small in-memory room domain; no transport or AI dependencies."""
from datetime import datetime, time, timedelta, timezone
from itertools import count
from json import loads
from pathlib import Path
from threading import RLock

TZ = timezone(timedelta(hours=-3))
DATA = Path(__file__).resolve().parents[1] / "dados"


class RegraDaSala(ValueError):
    pass


class Salas:
    def __init__(self):
        self.salas = loads((DATA / "salas.json").read_text(encoding="utf-8"))
        self.politica = (DATA / "politica-de-uso.md").read_text(encoding="utf-8")
        self.versao = self.politica.splitlines()[0].split(":", 1)[1].strip()
        self._reservas = loads((DATA / "reservas.json").read_text(encoding="utf-8"))
        self._ids = count(1 + max(int(r["id"].split("-")[-1]) for r in self._reservas))
        self.lock = RLock()

    def intervalo(self, sala, inicio, fim):
        if not any(s["id"] == sala for s in self.salas):
            raise RegraDaSala(f"Sala inexistente: {sala}")
        ini, end = (datetime.fromisoformat(x) for x in (inicio, fim))
        if ini.tzinfo is None or end.tzinfo is None or end <= ini:
            raise RegraDaSala("Intervalo invalido: fim deve ser posterior a inicio")
        local = ini.astimezone(TZ), end.astimezone(TZ)
        if any(not time(8) <= x.time() <= time(20) for x in local):
            raise RegraDaSala("Fora da janela de uso: a politica permite reservas entre 08:00 e 20:00")
        if end - ini > timedelta(hours=2):
            raise RegraDaSala("Duracao acima do limite: a politica permite no maximo 2 horas")
        return ini, end

    def conflitos(self, sala, ini, end):
        with self.lock:
            return [
                dict(r) for r in self._reservas
                if r["sala"] == sala and datetime.fromisoformat(r["inicio"]) < end
                and ini < datetime.fromisoformat(r["fim"])
            ]

    def alternativas(self, sala, ini, end):
        capacidade = next(s["capacidade"] for s in self.salas if s["id"] == sala)
        with self.lock:
            elegiveis = [
                (s["capacidade"], s["id"]) for s in self.salas
                if s["id"] != sala and s["capacidade"] >= capacidade
                and not self.conflitos(s["id"], ini, end)
            ]
        return [sid for _, sid in sorted(elegiveis)[:3]]

    def gravar(self, sala, inicio, fim, responsavel):
        ini, end = self.intervalo(sala, inicio, fim)
        with self.lock:
            if self.conflitos(sala, ini, end):
                return None
            id_ = f"res-{next(self._ids):04d}"
            self._reservas.append(dict(id=id_, sala=sala, inicio=inicio, fim=fim, responsavel=responsavel))
            return dict(reserva=id_, reservado=True, sala=sala, inicio=inicio, fim=fim,
                        responsavel=responsavel, politica=self.versao)
