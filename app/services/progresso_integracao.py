"""Serviço de acompanhamento de progresso da integração (em memória).

Usado pelo painel /integracao para exibir o andamento em tempo real
(polling) enquanto o backend processa de forma síncrona.
"""
import threading
import time

_lock = threading.Lock()

_ESTADO = {
    'executando': False,
    'origem': None,
    'etapa': None,
    'etapa_descricao': '',
    'item_atual': 0,
    'total_itens': 0,
    'item_descricao': '',
    'inicio': None,
    'fim': None,
    'erro': None,
    'resultado': None,
}


def iniciar(origem: str, descricao: str = '') -> None:
    with _lock:
        _ESTADO.clear()
        _ESTADO.update({
            'executando': True,
            'origem': origem,
            'etapa': 'iniciando',
            'etapa_descricao': descricao or 'Iniciando processamento...',
            'item_atual': 0,
            'total_itens': 0,
            'item_descricao': '',
            'inicio': time.time(),
            'fim': None,
            'erro': None,
            'resultado': None,
        })


def finalizar(erro: str = None, resultado: dict = None) -> None:
    with _lock:
        _ESTADO['executando'] = False
        _ESTADO['fim'] = time.time()
        _ESTADO['resultado'] = resultado
        if erro:
            _ESTADO['etapa'] = 'erro'
            _ESTADO['etapa_descricao'] = 'Erro no processamento'
            _ESTADO['erro'] = erro
        else:
            _ESTADO['etapa'] = 'concluido'
            _ESTADO['etapa_descricao'] = 'Processamento concluído'


def set_etapa(etapa: str, descricao: str = '') -> None:
    with _lock:
        _ESTADO['etapa'] = etapa
        if descricao:
            _ESTADO['etapa_descricao'] = descricao


def set_item(item_atual: int, total: int = None, descricao: str = '') -> None:
    with _lock:
        _ESTADO['item_atual'] = item_atual
        if total is not None:
            _ESTADO['total_itens'] = total
        if descricao:
            _ESTADO['item_descricao'] = descricao


def get_progresso() -> dict:
    with _lock:
        estado = dict(_ESTADO)
        estado['tempo_decorrido'] = _fmt(
            time.time() - estado['inicio']
        ) if estado['inicio'] else None

        if estado['inicio'] and estado['fim']:
            estado['tempo_total'] = _fmt(estado['fim'] - estado['inicio'])
        else:
            estado['tempo_total'] = None

        if estado['total_itens'] and estado['item_atual'] and estado['etapa'] in ('emitindo', 'lancando'):
            estado['percentual'] = min(100, round(estado['item_atual'] / estado['total_itens'] * 100))
        elif estado['etapa'] in ('concluido', 'erro'):
            estado['percentual'] = 100
        else:
            estado['percentual'] = None

        return estado


def _fmt(segundos: float) -> str:
    segundos = int(segundos or 0)
    if segundos < 60:
        return f"{segundos}s"
    minutos, resto = divmod(segundos, 60)
    if minutos < 60:
        return f"{minutos}min {resto}s"
    horas, min_resto = divmod(minutos, 60)
    return f"{horas}h {min_resto}min {resto}s"