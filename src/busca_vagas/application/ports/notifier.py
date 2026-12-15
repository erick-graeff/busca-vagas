from typing import Protocol

from busca_vagas.application.ports.inbound import SearchReport


class NotifierError(Exception):
    """Falha ao entregar a notificação (rede, credencial inválida...)."""


class Notifier(Protocol):
    """Destino do relatório de uma busca (console, arquivo, Telegram, e-mail...)."""

    def notify(self, report: SearchReport) -> None: ...


# Atributos opcionais de um notificador (padrão True quando ausentes):
#   critical      se falhar, as vagas não são marcadas como vistas e voltam no próximo cron.
#                 False para destinos que se recuperam sozinhos (ex.: Notion, que sincroniza
#                 todas as selecionadas), para não fazer os outros reenviarem as mesmas vagas.
#   sends_alerts  recebe os avisos de falha grave (False para quem não mostra avisos).


def is_critical(notifier: Notifier) -> bool:
    return getattr(notifier, "critical", True)


def sends_alerts(notifier: Notifier) -> bool:
    return getattr(notifier, "sends_alerts", True)
